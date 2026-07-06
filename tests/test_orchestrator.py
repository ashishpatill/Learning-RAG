"""Tests for orchestrator.py — execute_skillgraph and run_workflow."""

from unittest.mock import AsyncMock

import pytest

from orchestrator import execute_skillgraph, run_workflow, run_workflow_stream
from skills.base import BaseSkill, SkillInput, SkillOutput
from skills import SkillRegistry
from skills.skillgraph import SkillGraph, SkillNode


class SlowSkill(BaseSkill):
    @property
    def name(self):
        return "slow_skill"

    @property
    def description(self):
        return "slow"

    async def execute(self, input: SkillInput) -> SkillOutput:
        return SkillOutput(result={"message": input.query})


class FailingSkill(BaseSkill):
    @property
    def name(self):
        return "failing_skill"

    @property
    def description(self):
        return "fails"

    async def execute(self, input: SkillInput) -> SkillOutput:
        return SkillOutput(result={}, error="boom")


@pytest.fixture
def temp_skills(monkeypatch):
    registry: dict[str, BaseSkill] = {}

    class TempRegistry:
        @staticmethod
        def get(name: str) -> BaseSkill:
            return registry[name]

        @staticmethod
        def list_skills():
            return [{"name": s.name, "description": s.description} for s in registry.values()]

    monkeypatch.setattr("orchestrator.SkillRegistry", TempRegistry)
    return registry


@pytest.mark.asyncio
async def test_execute_skillgraph_parallel_levels(temp_skills):
    temp_skills["a"] = SlowSkill()
    temp_skills["b"] = SlowSkill()

    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a"))
    graph.add_node(SkillNode(name="b", skill_ref="b"))

    results = await execute_skillgraph(graph, global_context={"query": "hello"})
    assert "a" in results and "b" in results
    assert results["a"].error is None


@pytest.mark.asyncio
async def test_execute_skillgraph_emits_trace_events(temp_skills):
    temp_skills["a"] = SlowSkill()
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a"))

    events: list[str] = []

    async def on_event(msg: str):
        events.append(msg)

    await execute_skillgraph(graph, global_context={"query": "q"}, on_event=on_event)
    assert any("Running skill" in e for e in events)
    assert any("succeeded" in e for e in events)


@pytest.mark.asyncio
async def test_execute_skillgraph_propagates_skill_errors(temp_skills):
    temp_skills["fail"] = FailingSkill()
    graph = SkillGraph()
    graph.add_node(SkillNode(name="fail", skill_ref="fail"))

    results = await execute_skillgraph(graph, global_context={"query": "q"})
    assert results["fail"].error == "boom"


@pytest.mark.asyncio
async def test_run_workflow_synthesizes_from_bimindex(monkeypatch):
    class MockIndexSkill(BaseSkill):
        @property
        def name(self):
            return "bimindex_search"

        @property
        def description(self):
            return "mock index"

        async def execute(self, input: SkillInput) -> SkillOutput:
            return SkillOutput(
                result={
                    "results": [{"title": "Spec", "snippet": "fire rating on floor 3"}],
                    "search_type": "vectorless",
                    "total": 1,
                }
            )

    class TempRegistry:
        @staticmethod
        def get(name: str):
            return MockIndexSkill()

        @staticmethod
        def list_skills():
            return [{"name": "bimindex_search", "description": "mock"}]

    monkeypatch.setattr("orchestrator.SkillRegistry", TempRegistry)

    result = await run_workflow("fire rating floor 3")
    assert "fire rating on floor 3" in result["generation"]
    assert result["retrieved_count"] == 1


@pytest.mark.asyncio
async def test_run_workflow_stream_yields_trace_then_result(monkeypatch):
    class MockIndexSkill(BaseSkill):
        @property
        def name(self):
            return "bimindex_search"

        @property
        def description(self):
            return "mock"

        async def execute(self, input: SkillInput) -> SkillOutput:
            return SkillOutput(result={"results": [], "total": 0})

    class TempRegistry:
        @staticmethod
        def get(name: str):
            return MockIndexSkill()

        @staticmethod
        def list_skills():
            return [{"name": "bimindex_search", "description": "mock"}]

    monkeypatch.setattr("orchestrator.SkillRegistry", TempRegistry)

    events = []
    async for item in run_workflow_stream("test query"):
        events.append(item)

    assert events[0]["type"] == "trace"
    assert events[-1]["type"] == "result"
    assert events[-1]["data"]["query"] == "test query"
