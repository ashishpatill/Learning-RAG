"""Tests for skills/session.py — in-memory round-trip."""

import pytest

from skills.session import InMemorySessionStore, Session


@pytest.mark.asyncio
async def test_in_memory_create_and_get():
    store = InMemorySessionStore()
    session = await store.create_session()
    assert session.session_id

    fetched = await store.get_session(session.session_id)
    assert fetched is not None
    assert fetched.session_id == session.session_id


@pytest.mark.asyncio
async def test_in_memory_update_persists_messages():
    store = InMemorySessionStore()
    session = await store.create_session()
    session.messages.append({"role": "user", "content": "hello"})
    await store.update_session(session)

    fetched = await store.get_session(session.session_id)
    assert fetched is not None
    assert len(fetched.messages) == 1
    assert fetched.messages[0]["content"] == "hello"


@pytest.mark.asyncio
async def test_in_memory_delete():
    store = InMemorySessionStore()
    session = await store.create_session()
    deleted = await store.delete_session(session.session_id)
    assert deleted is True
    assert await store.get_session(session.session_id) is None


@pytest.mark.asyncio
async def test_in_memory_list_sessions():
    store = InMemorySessionStore()
    await store.create_session(Session(session_id="s1"))
    await store.create_session(Session(session_id="s2"))
    sessions = await store.list_sessions()
    assert len(sessions) == 2


@pytest.mark.asyncio
async def test_redis_session_store_round_trip(monkeypatch):
    """Mock Redis backend without requiring a live server."""
    storage: dict[str, str] = {}

    class FakeRedis:
        async def ping(self):
            return True

        async def set(self, key, value, ex=None):
            storage[key] = value

        async def get(self, key):
            return storage.get(key)

        async def expire(self, key, seconds):
            return True

        async def delete(self, key):
            return 1 if storage.pop(key, None) is not None else 0

        async def scan(self, cursor=0, match=None, count=100):
            prefix = (match or "").replace("*", "")
            keys = [k for k in storage if k.startswith(prefix)]
            return 0, keys

    import redis.asyncio as aioredis

    monkeypatch.setattr(aioredis, "from_url", lambda *a, **k: FakeRedis())

    from skills.session import RedisSessionStore

    store = RedisSessionStore(redis_url="redis://fake:6379/0", ttl=3600)
    created = await store.create_session()
    created.messages.append({"role": "user", "content": "test"})
    await store.update_session(created)

    fetched = await store.get_session(created.session_id)
    assert fetched is not None
    assert fetched.messages[0]["content"] == "test"

    listed = await store.list_sessions()
    assert len(listed) >= 1

    assert await store.delete_session(created.session_id) is True
