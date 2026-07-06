"""Tests for skills/search_bimindex.py with mocked HTTP."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from skills.base import SkillInput
from skills.search_bimindex import BIMIndexSearchSkill, BIMINDEX_URL


def _mock_client(*, post_response: httpx.Response | None = None):
    client = AsyncMock()
    if post_response is not None:
        client.post = AsyncMock(return_value=post_response)
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    return client


@pytest.fixture
def skill():
    return BIMIndexSearchSkill(base_url="http://mock-index:8001", max_retries=1)


@pytest.mark.asyncio
async def test_default_base_url_uses_ecosystem_port(monkeypatch):
    monkeypatch.delenv("BIMINDEX_URL", raising=False)
    import importlib

    import skills.search_bimindex as mod

    importlib.reload(mod)
    assert mod.BIMINDEX_URL == "http://localhost:8001"


@pytest.mark.asyncio
async def test_vectorless_search_success(skill):
    mock_response = httpx.Response(
        200,
        json={"results": [{"id": "1", "title": "Doc", "snippet": "fire rating"}], "total": 1},
        request=httpx.Request("POST", "http://mock-index:8001/search/vectorless"),
    )
    client = _mock_client(post_response=mock_response)

    with patch("httpx.AsyncClient", return_value=client):
        output = await skill.execute(
            SkillInput(query="fire rating", context={"search_type": "vectorless", "top_k": 5})
        )

    assert output.error is None
    assert output.result["total"] == 1
    assert output.result["results"][0]["snippet"] == "fire rating"


@pytest.mark.asyncio
async def test_unknown_search_type_returns_error(skill):
    output = await skill.execute(
        SkillInput(query="test", context={"search_type": "invalid"})
    )
    assert output.error is not None
    assert "Unknown search_type" in output.error


@pytest.mark.asyncio
async def test_http_500_retries_then_fails(skill):
    skill._max_retries = 2
    mock_response = httpx.Response(
        503,
        text="unavailable",
        request=httpx.Request("POST", "http://mock-index:8001/search/dense"),
    )
    client = _mock_client(post_response=mock_response)

    with patch("httpx.AsyncClient", return_value=client):
        with patch("asyncio.sleep", new_callable=AsyncMock):
            output = await skill.execute(
                SkillInput(query="semantic query", context={"search_type": "dense"})
            )

    assert output.error is not None
    assert client.post.call_count == 2


def test_rrf_merge_deduplicates_and_ranks():
    set_a = [{"id": "a", "score": 0.9}, {"id": "b", "score": 0.5}]
    set_b = [{"id": "b", "score": 0.8}, {"id": "c", "score": 0.3}]
    merged = BIMIndexSearchSkill.rrf_merge([set_a, set_b])
    ids = [d["id"] for d in merged]
    assert "a" in ids and "b" in ids and "c" in ids
    assert merged[0]["id"] == "b"
