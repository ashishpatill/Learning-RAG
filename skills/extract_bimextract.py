import asyncio
import logging
import os
from typing import Any

import httpx
from pydantic import BaseModel, Field

from skills.base import BaseSkill, SkillInput, SkillOutput

logger = logging.getLogger(__name__)

BIMEXTRACT_URL = os.getenv("BIMEXTRACT_URL", "http://localhost:8200")
BIMINDEX_URL = os.getenv("BIMINDEX_URL", "http://localhost:8001")

_PIPELINE_ENDPOINTS: dict[str, str] = {
    "ingest": "/pipeline/ingest",
    "page-index": "/pipeline/page-index",
    "enrich": "/pipeline/enrich",
}

_TERMINAL_STATUSES = frozenset({"completed", "success", "done", "ready", "failed", "error"})


class BIMExtractPipelineInput(BaseModel):
    pipeline: str = Field(..., description="Pipeline to trigger: ingest, page-index, enrich")
    payload: dict[str, Any] = Field(default_factory=dict)
    poll_interval: float = Field(default=2.0, ge=0.5)
    poll_timeout: float = Field(default=120.0, ge=10.0)
    index_after_ingest: bool = Field(
        default=True,
        description="POST extracted chunks to BIMIndex /ingest after successful ingest pipeline",
    )


class BIMExtractPipelineOutput(BaseModel):
    pipeline: str
    status: str
    result: dict[str, Any] | None = None
    error: str | None = None
    indexed: int | None = None
    index_status: str | None = None


def _chunks_from_status(status_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract chunk list from BIMExtract pipeline status payload."""
    for key in ("chunks", "documents", "result"):
        value = status_data.get(key)
        if isinstance(value, list) and value:
            return value
        if isinstance(value, dict):
            nested = value.get("chunks") or value.get("documents")
            if isinstance(nested, list) and nested:
                return nested
    return []


def _chunks_to_documents(
    chunks: list[dict[str, Any]],
    *,
    title_prefix: str = "chunk",
    source: str | None = None,
) -> list[dict[str, str]]:
    documents: list[dict[str, str]] = []
    for index, chunk in enumerate(chunks):
        body = chunk.get("content") or chunk.get("original_content") or chunk.get("text") or ""
        if not str(body).strip():
            continue
        doc_id = str(chunk.get("id") or f"{title_prefix}_{index}")
        title = str(chunk.get("title") or doc_id)
        doc: dict[str, str] = {"title": title, "body": str(body)}
        if source:
            doc["metadata"] = source
        documents.append(doc)
    return documents


async def _index_chunks_to_bimindex(
    chunks: list[dict[str, Any]],
    *,
    base_url: str,
    source: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    documents = _chunks_to_documents(chunks, source=source)
    if not documents:
        return {"status": "skipped", "indexed": 0, "reason": "no non-empty chunks"}

    endpoint = f"{base_url.rstrip('/')}/ingest"
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(endpoint, json={"documents": documents})
        resp.raise_for_status()
        return resp.json()


class BIMExtractSkill(BaseSkill):
    def __init__(
        self,
        base_url: str | None = None,
        index_url: str | None = None,
        timeout: float = 30.0,
    ):
        self._base_url = (base_url or BIMEXTRACT_URL).rstrip("/")
        self._index_url = (index_url or BIMINDEX_URL).rstrip("/")
        self._timeout = timeout

    @property
    def name(self) -> str:
        return "bimextract"

    @property
    def description(self) -> str:
        return "Trigger and monitor BIMExtract pipelines (ingest, page-index, enrich)"

    async def execute(self, input: SkillInput) -> SkillOutput:
        if input.context and "pipeline" in input.context:
            params = BIMExtractPipelineInput(**input.context)
        else:
            try:
                params = BIMExtractPipelineInput.model_validate_json(input.query)
            except Exception:
                return SkillOutput(
                    result={},
                    error="Invalid input. Expected JSON with 'pipeline' field",
                )

        endpoint = _PIPELINE_ENDPOINTS.get(params.pipeline)
        if endpoint is None:
            return SkillOutput(
                result={},
                error=f"Unknown pipeline '{params.pipeline}'. Must be one of: ingest, page-index, enrich",
            )

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                trigger_resp = await client.post(
                    f"{self._base_url}{endpoint}",
                    json=params.payload,
                )
                trigger_resp.raise_for_status()
                trigger_data = trigger_resp.json()
        except httpx.HTTPStatusError as e:
            return SkillOutput(
                result={},
                error=f"Pipeline trigger failed with HTTP {e.response.status_code}: {e.response.text}",
            )
        except httpx.TimeoutException:
            return SkillOutput(
                result={},
                error="Pipeline trigger timed out",
            )
        except httpx.RequestError as e:
            return SkillOutput(
                result={},
                error=f"Pipeline trigger request failed: {e}",
            )

        job_id = trigger_data.get("job_id") or trigger_data.get("id")
        status_url = trigger_data.get("status_url")
        if not status_url and job_id:
            status_url = f"{endpoint}/{job_id}/status"

        if not status_url:
            return SkillOutput(
                result=BIMExtractPipelineOutput(
                    pipeline=params.pipeline,
                    status="triggered",
                    result=trigger_data,
                ).model_dump(),
            )

        deadline = asyncio.get_event_loop().time() + params.poll_timeout
        while asyncio.get_event_loop().time() < deadline:
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    status_resp = await client.get(f"{self._base_url}{status_url}")
                    status_resp.raise_for_status()
                    status_data = status_resp.json()
            except httpx.TimeoutException:
                await asyncio.sleep(params.poll_interval)
                continue
            except (httpx.HTTPStatusError, httpx.RequestError) as e:
                logger.warning("BIMExtract status poll failed: %s", e)
                await asyncio.sleep(params.poll_interval)
                continue

            job_status = status_data.get("status", "running")
            if job_status in _TERMINAL_STATUSES:
                is_error = job_status in ("failed", "error")
                indexed: int | None = None
                index_status: str | None = None

                if (
                    not is_error
                    and params.index_after_ingest
                    and params.pipeline == "ingest"
                ):
                    chunks = _chunks_from_status(status_data)
                    source = params.payload.get("source") or params.payload.get("filename")
                    try:
                        index_result = await _index_chunks_to_bimindex(
                            chunks,
                            base_url=self._index_url,
                            source=str(source) if source else None,
                            timeout=self._timeout,
                        )
                        indexed = int(index_result.get("indexed", 0))
                        index_status = str(index_result.get("status", "ok"))
                        logger.info(
                            "Indexed %s chunk(s) to BIMIndex after ingest pipeline",
                            indexed,
                        )
                    except Exception as e:
                        logger.warning("BIMIndex ingest handoff failed: %s", e)
                        index_status = f"failed: {e}"

                return SkillOutput(
                    result=BIMExtractPipelineOutput(
                        pipeline=params.pipeline,
                        status=job_status,
                        result=None if is_error else status_data,
                        error=status_data.get("error", str(status_data)) if is_error else None,
                        indexed=indexed,
                        index_status=index_status,
                    ).model_dump(),
                )

            await asyncio.sleep(params.poll_interval)

        return SkillOutput(
            result=BIMExtractPipelineOutput(
                pipeline=params.pipeline,
                status="timeout",
                error=f"Polling timed out after {params.poll_timeout}s",
            ).model_dump(),
        )
