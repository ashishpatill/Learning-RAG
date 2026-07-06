import pytest


def test_imports():
    """Optional ingestion deps — skip when not installed in the venv."""
    llama_parse = pytest.importorskip("llama_parse")
    docling = pytest.importorskip("docling")
    assert llama_parse is not None
    assert docling is not None
