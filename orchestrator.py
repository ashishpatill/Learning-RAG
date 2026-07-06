import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from skills import SkillRegistry
from skills.base import SkillInput, SkillOutput
from skills.skillgraph import SkillGraph, SkillNode

logger = logging.getLogger(__name__)

EventCallback = Callable[[str], Awaitable[None] | None]

# ==========================================
# BIMAgent: Central Deep Research Orchestrator
# HTTP /query uses this module (Antigravity-free).
# CLI agent loop lives in agent_loop.py.
# ==========================================


async def _emit(on_event: EventCallback | None, message: str) -> None:
    if on_event is None:
        return
    result = on_event(message)
    if asyncio.iscoroutine(result):
        await result


async def execute_skillgraph(
    graph: SkillGraph,
    global_context: dict[str, Any] | None = None,
    global_timeout: float = 60.0,
    global_retries: int = 3,
    on_event: EventCallback | None = None,
) -> dict[str, SkillOutput]:
    levels = graph.get_levels()
    results: dict[str, SkillOutput] = {}

    for level in levels:
        async with asyncio.TaskGroup() as tg:
            tasks: dict[str, asyncio.Task[SkillOutput]] = {}

            for node_name in level:
                node = graph.get_node(node_name)
                timeout = node.timeout or global_timeout
                retries = node.max_retries or global_retries

                upstream_context: dict[str, Any] = {}
                if node.input_mapping:
                    for dep_name, result_key in node.input_mapping.items():
                        if dep_name in results and results[dep_name].result:
                            upstream_context[result_key] = results[dep_name].result
                else:
                    for dep_name in node.dependencies:
                        if dep_name in results and results[dep_name].result:
                            upstream_context[dep_name] = results[dep_name].result

                merged_context = {**(global_context or {}), **upstream_context}
                query = merged_context.pop("query", "")

                async def run_with_retry(
                    skill_name: str = node.skill_ref,
                    node_label: str = node_name,
                    inp: SkillInput = SkillInput(query=query, context=merged_context or None),
                    retries_left: int = retries,
                    timeout_s: float = timeout,
                ) -> SkillOutput:
                    await _emit(on_event, f"Running skill '{node_label}' ({skill_name})")
                    last_exc: Exception | None = None
                    for attempt in range(retries_left):
                        try:
                            skill = SkillRegistry.get(skill_name)
                            output = await asyncio.wait_for(
                                skill.execute(inp),
                                timeout=timeout_s,
                            )
                            if output.error:
                                await _emit(
                                    on_event,
                                    f"Skill '{node_label}' error: {output.error}",
                                )
                            else:
                                await _emit(on_event, f"Skill '{node_label}' succeeded")
                            return output
                        except asyncio.TimeoutError as e:
                            last_exc = e
                            logger.warning(
                                "Skill '%s' timed out (attempt %d/%d)",
                                skill_name,
                                attempt + 1,
                                retries_left,
                            )
                        except KeyError:
                            msg = f"Skill '{skill_name}' not found in registry"
                            await _emit(on_event, f"Skill '{node_label}' error: {msg}")
                            return SkillOutput(result={}, error=msg)
                        except Exception as e:
                            last_exc = e
                            logger.warning(
                                "Skill '%s' failed (attempt %d/%d): %s",
                                skill_name,
                                attempt + 1,
                                retries_left,
                                e,
                            )
                        if attempt < retries_left - 1:
                            await asyncio.sleep(min(1.0 * (2**attempt), 10.0))
                    err = str(last_exc or "Unknown error")
                    await _emit(on_event, f"Skill '{node_label}' error: {err}")
                    return SkillOutput(result={}, error=err)

                tasks[node_name] = tg.create_task(run_with_retry())

        for node_name, task in tasks.items():
            try:
                output = task.result()
                results[node_name] = output
            except Exception as e:
                results[node_name] = SkillOutput(result={}, error=str(e))
                await _emit(on_event, f"Skill '{node_name}' error: {e}")

    return results


def _build_query_graph(registered: list[dict]) -> SkillGraph:
    """Build a search-oriented DAG: bimindex_search runs; others are optional leaf skills."""
    graph = SkillGraph()
    search_skills = {"bimindex_search"}
    other_skills = [e for e in registered if e["name"] not in search_skills]

    if any(e["name"] == "bimindex_search" for e in registered):
        graph.add_node(
            SkillNode(
                name="bimindex_search",
                skill_ref="bimindex_search",
                dependencies=[],
                timeout=30.0,
                max_retries=3,
            )
        )

    for entry in other_skills:
        if entry["name"] == "bimextract":
            continue
        graph.add_node(
            SkillNode(
                name=entry["name"],
                skill_ref=entry["name"],
                dependencies=[],
                timeout=30.0,
                max_retries=3,
            )
        )

    return graph


def _synthesize_generation(query: str, results: dict[str, SkillOutput]) -> tuple[str, list[str]]:
    generation = ""
    retrieved_snippets: list[str] = []
    trace: list[str] = []

    for name, output in results.items():
        if output.error:
            trace.append(f"Skill '{name}' error: {output.error}")
            continue
        trace.append(f"Skill '{name}' succeeded")
        if not isinstance(output.result, dict):
            continue
        candidate = (
            output.result.get("generation")
            or output.result.get("response")
            or output.result.get("result")
        )
        if candidate and isinstance(candidate, str):
            generation = candidate
        for doc in output.result.get("results", []) or []:
            snippet = doc.get("snippet") or doc.get("text") or doc.get("body") or ""
            title = doc.get("title") or doc.get("id") or ""
            if snippet:
                retrieved_snippets.append(f"{title}: {snippet}" if title else snippet)

    if not generation and retrieved_snippets:
        bullets = "\n".join(f"• {s}" for s in retrieved_snippets[:8])
        generation = (
            f"Based on tri-modal retrieval across the BIMIndex, here are the most "
            f"relevant findings for '{query}':\n{bullets}"
        )
    elif not generation:
        generation = "No retrieval results were returned for this query."

    return generation, trace


async def run_workflow(
    query: str,
    on_event: EventCallback | None = None,
) -> dict:
    registered = SkillRegistry.list_skills()
    if not registered:
        return {
            "query": query,
            "generation": "No skills registered. Cannot execute workflow.",
            "trace": ["No skills available in registry"],
        }

    await _emit(on_event, "Starting workflow")
    graph = _build_query_graph(registered)

    try:
        results = await execute_skillgraph(
            graph,
            global_context={"query": query, "search_type": "vectorless"},
            on_event=on_event,
        )
    except Exception as e:
        logger.exception("Workflow execution failed")
        return {"query": query, "generation": "", "trace": [f"Workflow execution failed: {e}"]}

    generation, trace = _synthesize_generation(query, results)
    await _emit(on_event, "Workflow complete")

    return {
        "query": query,
        "generation": generation,
        "trace": trace,
        "retrieved_count": len(
            [
                s
                for out in results.values()
                if isinstance(out.result, dict)
                for s in (out.result.get("results") or [])
            ]
        ),
    }


async def run_workflow_stream(query: str) -> AsyncIterator[dict[str, Any]]:
    """Yield trace events during execution, then a final result payload."""
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def on_event(message: str) -> None:
        await queue.put({"type": "trace", "message": message})

    async def run() -> None:
        result = await run_workflow(query, on_event=on_event)
        await queue.put({"type": "result", "data": result})

    task = asyncio.create_task(run())
    try:
        while True:
            item = await queue.get()
            yield item
            if item.get("type") == "result":
                break
    finally:
        await task
