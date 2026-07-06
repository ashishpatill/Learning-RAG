"""Tests for skills/extract_bimextract.py with mocked HTTP."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from skills.base import SkillInput
from skills.extract_bimextract import BIMExtractSkill


def _mock_client(*, post_responses=None, get_response=None):
    client = AsyncMock()
    if post_responses is not None:
        client.post = AsyncMock(side_effect=post_responses)
    if get_response is not None:
        client.get = AsyncMock(return_value=get_response)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    return client


@pytest.fixture
def skill():
    return BIMExtractSkill(
        base_url="http://mock-extract:8200",
        index_url="http://mock-index:8001",
        timeout=5.0,
    )


@pytest.mark.asyncio
async def test_ingest_pipeline_triggers_and_polls(skill):
    trigger = httpx.Response(
        200,
        json={"job_id": "job-1", "status_url": "/pipeline/ingest/job-1/status"},
        request=httpx.Request("POST", "http://mock-extract:8200/pipeline/ingest"),
    )
    status = httpx.Response(
        200,
        json={
            "status": "completed",
            "chunks": [{"id": "c1", "content": "chunk text", "title": "Page 1"}],
        },
        request=httpx.Request("GET", "http://mock-extract:8200/pipeline/ingest/job-1/status"),
    )
    index_resp = httpx.Response(
        200,
        json={"status": "ok", "indexed": 1},
        request=httpx.Request("POST", "http://mock-index:8001/ingest"),
    )

    client = AsyncMock()
    client.post = AsyncMock(side_effect=[trigger, index_resp])
    client.get = AsyncMock(return_value=status)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)

    with patch("httpx.AsyncClient", return_value=client):
        output = await skill.execute(
            SkillInput(
                query="",
                context={
                    "pipeline": "ingest",
                    "payload": {"filename": "test.pdf"},
                    "poll_interval": 0.5,
                },
            )
        )

    assert output.error is None
    assert output.result["status"] == "completed"
    assert output.result["indexed"] == 1
    assert output.result["index_status"] == "ok"


@pytest.mark.asyncio
async def test_unknown_pipeline_returns_error(skill):
    output = await skill.execute(
        SkillInput(query="", context={"pipeline": "unknown"})
    )
    assert output.error is not None
    assert "Unknown pipeline" in output.error


@pytest.mark.asyncio
async def test_trigger_http_error(skill):
    mock_response = httpx.Response(
        400,
        text="bad request",
        request=httpx.Request("POST", "http://mock-extract:8200/pipeline/ingest"),
    )
    client = _mock_client(post_responses=[mock_response])

    with patch("httpx.AsyncClient", return_value=client):
        output = await skill.execute(
            SkillInput(query="", context={"pipeline": "ingest", "payload": {}})
        )

    assert output.error is not None
    assert "400" in output.error


@pytest.mark.asyncio
async def test_poll_timeout(skill):
    trigger = httpx.Response(
        200,
        json={"job_id": "job-2", "status_url": "/pipeline/ingest/job-2/status"},
        request=httpx.Request("POST", "http://mock-extract:8200/pipeline/ingest"),
    )
    running = httpx.Response(
        200,
        json={"status": "running"},
        request=httpx.Request("GET", "http://mock-extract:8200/pipeline/ingest/job-2/status"),
    )
    client = _mock_client(post_responses=[trigger], get_response=running)

    times = iter([0.0, 0.0, 11.0])

    with patch("httpx.AsyncClient", return_value=client):
        with patch(
            "skills.extract_bimextract.asyncio.get_event_loop"
        ) as mock_loop:
            loop = mock_loop.return_value
            loop.time = lambda: next(times, 11.0)
            with patch("asyncio.sleep", new_callable=AsyncMock):
                output = await skill.execute(
                    SkillInput(
                        query="",
                        context={
                            "pipeline": "ingest",
                            "payload": {},
                            "poll_interval": 0.5,
                            "poll_timeout": 10.0,
                        },
                    )
                )

    assert output.result["status"] == "timeout"
