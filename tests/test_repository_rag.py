import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from repo_rag import (
    IndexNotBuiltError,
    RepositoryIndex,
    RepositoryIndexConfig,
    RepositoryScanner,
    RepositorySearchTool,
    RetrievalBusyError,
    RetrievalPathError,
    ScannedFile,
    chunk_file,
)
from repo_rag.cli import main


def make_index(tmp_path, **overrides):
    values = {"index_dir": ".repo-rag/index", "embedding_provider": "lexical"}
    values.update(overrides)
    return RepositoryIndex(tmp_path, RepositoryIndexConfig(**values))


def test_scanner_includes_text_and_applies_ignore_rules(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "ignored.js").write_text("ignored", encoding="utf-8")
    (tmp_path / "secret.generated.py").write_text("ignored = True", encoding="utf-8")

    files = RepositoryScanner(tmp_path, ignore_patterns=("*.generated.py",)).scan()

    assert [item.path for item in files] == ["README.md", "src/app.py"]


def test_python_ast_chunking_records_class_function_and_method_symbols(tmp_path):
    content = "def top():\n    return 1\n\nclass Worker:\n    def run(self):\n        return top()\n"
    scanned = ScannedFile("app.py", tmp_path / "app.py", content, "python", "sha256:file", len(content))

    chunks = chunk_file(scanned, max_lines=20, overlap=2)
    symbols = {chunk.symbol_name for chunk in chunks}

    assert {"top", "Worker", "Worker.run"}.issubset(symbols)
    assert all(chunk.start_line <= chunk.end_line for chunk in chunks)


def test_invalid_python_falls_back_to_overlapping_line_chunks(tmp_path):
    content = "def broken(:\n" + "\n".join(f"line_{index}" for index in range(12))
    scanned = ScannedFile("broken.py", tmp_path / "broken.py", content, "python", "sha256:file", len(content))

    chunks = chunk_file(scanned, max_lines=5, overlap=1)

    assert len(chunks) >= 3
    assert all(chunk.symbol_name == "" for chunk in chunks)
    assert chunks[1].start_line <= chunks[0].end_line


def test_build_and_unchanged_refresh_reuse_chunks(tmp_path):
    (tmp_path / "app.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    index = make_index(tmp_path)

    built = index.build_index()
    refreshed = index.refresh_index()

    assert built["added_files"] == 1
    assert refreshed["updated_files"] == 0
    assert refreshed["unchanged_files"] == 1
    assert refreshed["chunk_count"] == built["chunk_count"]


def test_modified_and_deleted_files_are_incrementally_updated(tmp_path):
    changed = tmp_path / "changed.py"
    removed = tmp_path / "removed.py"
    changed.write_text("def alpha():\n    return 1\n", encoding="utf-8")
    removed.write_text("def obsolete():\n    pass\n", encoding="utf-8")
    index = make_index(tmp_path)
    index.build_index()

    changed.write_text("def beta():\n    return 2\n", encoding="utf-8")
    removed.unlink()
    refreshed = index.refresh_index()

    assert refreshed["updated_files"] == 1
    assert refreshed["removed_files"] == 1
    assert index.search("beta", top_k=1)[0]["path"] == "changed.py"
    assert index.search("obsolete", top_k=5) == []


def test_index_rejects_workspace_escape(tmp_path):
    index = make_index(tmp_path)

    with pytest.raises(RetrievalPathError, match="escapes workspace"):
        index.index_file(tmp_path.parent / "outside.py")


def test_search_rejects_parent_traversing_glob(tmp_path):
    (tmp_path / "app.py").write_text("def alpha():\n    pass\n", encoding="utf-8")
    index = make_index(tmp_path)
    index.build_index()

    with pytest.raises(RetrievalPathError, match="stay inside"):
        index.search("alpha", path_glob="../*.py")


@pytest.mark.parametrize("top_k", [0, 21])
def test_search_validates_top_k(tmp_path, top_k):
    (tmp_path / "app.py").write_text("def alpha():\n    pass\n", encoding="utf-8")
    index = make_index(tmp_path)
    index.build_index()

    with pytest.raises(ValueError, match="top_k"):
        index.search("alpha", top_k=top_k)


def test_missing_index_has_actionable_error(tmp_path):
    with pytest.raises(IndexNotBuiltError, match="repo-rag build"):
        make_index(tmp_path).search("runtime")


def test_lexical_fallback_returns_structured_locations(tmp_path):
    (tmp_path / "service.py").write_text(
        "class PaymentService:\n    def authorize_payment(self):\n        return 'approved'\n",
        encoding="utf-8",
    )
    index = make_index(tmp_path)
    stats = index.build_index()

    result = index.search("authorize payment", top_k=1)[0]

    assert stats["retrieval_mode"] == "lexical"
    assert result["path"] == "service.py"
    assert result["start_line"] >= 1
    assert result["freshness"].startswith("sha256:")
    assert "semantic_score" not in result


class FakeEmbeddingProvider:
    identity = "fake:test"

    def embed(self, texts):
        return [[float("payment" in text.lower()), 1.0] for text in texts]


def test_hybrid_search_includes_semantic_score(tmp_path):
    (tmp_path / "service.py").write_text("def payment_gateway():\n    return True\n", encoding="utf-8")
    config = RepositoryIndexConfig(index_dir=".repo-rag/index", embedding_provider="fake")
    index = RepositoryIndex(tmp_path, config, embedding_provider=FakeEmbeddingProvider())
    index.build_index()

    result = index.search("payment", top_k=1)[0]

    assert result["path"] == "service.py"
    assert "semantic_score" in result


def test_agent_tool_returns_stable_errors_and_invalidates_files(tmp_path):
    path = tmp_path / "app.py"
    path.write_text("def original():\n    return True\n", encoding="utf-8")
    index = make_index(tmp_path)
    index.build_index()
    tool = RepositorySearchTool(index)

    assert tool.execute({"query": "original"})["ok"] is True
    assert tool.execute({"query": "x", "unknown": True})["error"]["code"] == "invalid_arguments"
    assert tool.mark_changed(path) is True
    assert index.get_index_stats()["stale_file_count"] == 1


def test_agent_tool_reports_missing_index_code(tmp_path):
    result = RepositorySearchTool(make_index(tmp_path)).execute({"query": "runtime"})

    assert result["ok"] is False
    assert result["error"]["code"] == "repository_index_not_built"


def test_cli_build_and_search_emit_json(tmp_path, capsys):
    (tmp_path / "worker.py").write_text("def background_worker():\n    return 'ready'\n", encoding="utf-8")

    assert main(["build", "--cwd", str(tmp_path)]) == 0
    build_output = json.loads(capsys.readouterr().out)
    assert build_output["file_count"] == 1

    assert main(["search", "background worker", "--cwd", str(tmp_path), "--top-k", "1"]) == 0
    search_output = json.loads(capsys.readouterr().out)
    assert search_output[0]["path"] == "worker.py"


def test_search_rejects_oversized_query_and_busy_capacity(tmp_path):
    (tmp_path / "app.py").write_text("def alpha():\n    return True\n", encoding="utf-8")
    index = make_index(tmp_path, max_query_chars=8, max_concurrent_searches=1, concurrency_wait_ms=0)
    index.build_index()

    with pytest.raises(ValueError, match="must not exceed"):
        index.search("query that is too long")

    assert index._search_slots.acquire(timeout=0)
    try:
        with pytest.raises(RetrievalBusyError):
            index.search("alpha")
    finally:
        index._search_slots.release()

    snapshot = index.get_observability_snapshot()
    assert snapshot["telemetry"]["busy_rejections"] == 1


class FailingEmbeddingProvider:
    identity = "fake:timeout"

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        raise TimeoutError("embedding timeout")


def test_embedding_failure_degrades_to_lexical_and_opens_circuit(tmp_path):
    (tmp_path / "service.py").write_text("def payment_gateway():\n    return True\n", encoding="utf-8")
    provider = FailingEmbeddingProvider()
    config = RepositoryIndexConfig(
        index_dir=".repo-rag/index",
        embedding_provider="fake",
        embedding_failure_threshold=2,
        embedding_cooldown_seconds=60,
    )
    index = RepositoryIndex(tmp_path, config, embedding_provider=provider)

    built = index.build_index()
    first = index.search("payment", top_k=1)
    second = index.search("payment", top_k=1)

    assert built["embedding_fallback_files"] == 1
    assert first[0]["path"] == "service.py"
    assert second[0]["path"] == "service.py"
    assert provider.calls == 2
    snapshot = index.get_observability_snapshot()
    assert snapshot["embedding_circuit"]["state"] == "open"
    assert snapshot["telemetry"]["fallback_count"] == 2


def test_concurrent_searches_share_wal_index_and_emit_telemetry(tmp_path):
    for number in range(4):
        (tmp_path / f"worker_{number}.py").write_text(
            f"def worker_{number}():\n    return 'ready'\n",
            encoding="utf-8",
        )
    index = make_index(
        tmp_path,
        max_concurrent_searches=4,
        concurrency_wait_ms=2000,
        refresh_min_interval_ms=1000,
    )
    index.build_index()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: index.search("worker ready", top_k=2), range(12)))

    assert all(result for result in results)
    with index._connect(create=False) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    snapshot = index.get_observability_snapshot()
    assert snapshot["telemetry"]["total_searches"] == 12
    assert snapshot["telemetry"]["successful_searches"] == 12
    assert snapshot["telemetry"]["failed_searches"] == 0


def test_tool_response_exposes_traceable_search_metadata(tmp_path):
    (tmp_path / "app.py").write_text("def searchable_symbol():\n    return True\n", encoding="utf-8")
    index = make_index(tmp_path)
    index.build_index()

    payload = RepositorySearchTool(index).execute({"query": "searchable symbol", "top_k": 1})

    assert payload["ok"] is True
    assert payload["metadata"]["operation"] == "search"
    assert payload["metadata"]["query_hash"].startswith("sha256:")
    assert "searchable symbol" not in json.dumps(payload["metadata"])
