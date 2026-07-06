"""Tests for skills/skillgraph.py — DAG validation, cycle detection, levels."""

import pytest

from skills.skillgraph import SkillGraph, SkillNode


def test_topological_sort_linear():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a"))
    graph.add_node(SkillNode(name="b", skill_ref="b", dependencies=["a"]))
    graph.add_node(SkillNode(name="c", skill_ref="c", dependencies=["b"]))
    assert graph.topological_sort() == ["a", "b", "c"]


def test_topological_sort_parallel_branches():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="root", skill_ref="root"))
    graph.add_node(SkillNode(name="left", skill_ref="left", dependencies=["root"]))
    graph.add_node(SkillNode(name="right", skill_ref="right", dependencies=["root"]))
    graph.add_node(SkillNode(name="merge", skill_ref="merge", dependencies=["left", "right"]))
    order = graph.topological_sort()
    assert order.index("root") < order.index("left")
    assert order.index("root") < order.index("right")
    assert order.index("left") < order.index("merge")
    assert order.index("right") < order.index("merge")


def test_cycle_detection_raises():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a", dependencies=["b"]))
    graph.add_node(SkillNode(name="b", skill_ref="b", dependencies=["a"]))
    with pytest.raises(ValueError, match="Cycle detected"):
        graph.topological_sort()


def test_missing_dependency_raises():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a", dependencies=["missing"]))
    with pytest.raises(ValueError, match="Missing dependency"):
        graph.topological_sort()


def test_get_levels():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a"))
    graph.add_node(SkillNode(name="b", skill_ref="b", dependencies=["a"]))
    graph.add_node(SkillNode(name="c", skill_ref="c", dependencies=["a"]))
    graph.add_node(SkillNode(name="d", skill_ref="d", dependencies=["b", "c"]))
    levels = graph.get_levels()
    assert levels[0] == ["a"]
    assert set(levels[1]) == {"b", "c"}
    assert levels[2] == ["d"]


def test_validate_reports_errors():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a", dependencies=["b"]))
    graph.add_node(SkillNode(name="b", skill_ref="b", dependencies=["a"]))
    errors = graph.validate()
    assert any("Cycle" in e for e in errors)


def test_duplicate_node_raises():
    graph = SkillGraph()
    graph.add_node(SkillNode(name="a", skill_ref="a"))
    with pytest.raises(ValueError, match="already exists"):
        graph.add_node(SkillNode(name="a", skill_ref="a"))
