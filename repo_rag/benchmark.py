"""Deterministic repository retrieval benchmark and reports."""

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time

from .index import RepositoryIndex, RepositoryIndexConfig


DEFAULT_TASKS = Path("benchmarks/repository_retrieval.json")
DEFAULT_JSON_REPORT = Path("benchmarks/results/repository-retrieval.json")
DEFAULT_MARKDOWN_REPORT = Path("benchmarks/results/repository-retrieval.md")


def _git(root, *args):
    try:
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True, timeout=5)
        return result.stdout.strip()
    except Exception:
        return ""


def _load_tasks(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if int(data.get("schema_version", 0)) != 1 or not data.get("tasks"):
        raise ValueError("repository retrieval benchmark must contain schema_version=1 and tasks")
    required = {"id", "query", "expected_file", "category"}
    for task in data["tasks"]:
        missing = required - set(task)
        if missing:
            raise ValueError(f"benchmark task {task.get('id', '<unknown>')} is missing: {sorted(missing)}")
    return data


def _rank(results, expected_file):
    for index, result in enumerate(results, start=1):
        if result["path"] == expected_file:
            return index
    return None


def _mean(values):
    return sum(values) / len(values) if values else 0.0


def _relative_if_within(path, root):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return ""


def run_repository_retrieval_benchmark(
    root=".",
    tasks_path=DEFAULT_TASKS,
    json_report=DEFAULT_JSON_REPORT,
    markdown_report=DEFAULT_MARKDOWN_REPORT,
):
    root = Path(root).resolve()
    tasks_path = Path(tasks_path)
    tasks_path = tasks_path if tasks_path.is_absolute() else root / tasks_path
    json_report = Path(json_report)
    json_report = json_report if json_report.is_absolute() else root / json_report
    markdown_report = Path(markdown_report)
    markdown_report = markdown_report if markdown_report.is_absolute() else root / markdown_report
    benchmark = _load_tasks(tasks_path)
    config = RepositoryIndexConfig.from_env()
    benchmark_ignores = tuple(
        value
        for value in (
            _relative_if_within(tasks_path, root),
            _relative_if_within(json_report, root),
            _relative_if_within(markdown_report, root),
            "benchmarks/results/*",
            "README.md",
            "docs/design.md",
        )
        if value
    )
    index = RepositoryIndex(root, replace(config, ignore_patterns=tuple(config.ignore_patterns) + benchmark_ignores))

    build_stats = index.build_index()
    incremental_started = time.perf_counter()
    incremental_stats = index.refresh_index()
    incremental_ms = (time.perf_counter() - incremental_started) * 1000

    rows = []
    for task in benchmark["tasks"]:
        started = time.perf_counter()
        results = index.search(task["query"], top_k=5)
        latency_ms = (time.perf_counter() - started) * 1000
        rank = _rank(results, task["expected_file"])
        symbol = task.get("expected_symbol")
        symbol_hit = None
        if symbol:
            symbol_hit = any(
                result["path"] == task["expected_file"] and result.get("symbol_name") == symbol
                for result in results
            )
        rows.append(
            {
                **task,
                "rank": rank,
                "hit_at_1": bool(rank and rank <= 1),
                "hit_at_3": bool(rank and rank <= 3),
                "hit_at_5": bool(rank and rank <= 5),
                "reciprocal_rank": 1.0 / rank if rank else 0.0,
                "symbol_hit_at_5": symbol_hit,
                "latency_ms": round(latency_ms, 3),
                "failure_reason": "" if rank else "expected_file_not_in_top_5",
                "results": [
                    {
                        "path": result["path"],
                        "start_line": result["start_line"],
                        "end_line": result["end_line"],
                        "symbol_name": result.get("symbol_name"),
                        "score": result["score"],
                    }
                    for result in results
                ],
            }
        )

    task_count = len(rows)
    summary = {
        "task_count": task_count,
        "hit_at_1": round(sum(row["hit_at_1"] for row in rows) / task_count, 6),
        "hit_at_3": round(sum(row["hit_at_3"] for row in rows) / task_count, 6),
        "hit_at_5": round(sum(row["hit_at_5"] for row in rows) / task_count, 6),
        "mrr": round(_mean([row["reciprocal_rank"] for row in rows]), 6),
        "average_latency_ms": round(_mean([row["latency_ms"] for row in rows]), 3),
        "index_build_ms": build_stats["duration_ms"],
        "incremental_refresh_ms": round(incremental_ms, 3),
        "indexed_files": build_stats["file_count"],
        "chunks": build_stats["chunk_count"],
    }
    report = {
        "schema_version": 1,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "runtime": {
            "commit": _git(root, "rev-parse", "HEAD"),
            "branch": _git(root, "branch", "--show-current"),
        },
        "retrieval": {
            "mode": build_stats["retrieval_mode"],
            "embedding_provider": build_stats.get("embedding_provider", "none"),
            "embedding_fallback": build_stats.get("embedding_fallback", False),
        },
        "fixture": {
            "repository_root": ".",
            "tasks": str(tasks_path.relative_to(root)),
            "repository_fingerprint": build_stats["repository_fingerprint"],
        },
        "summary": summary,
        "incremental_stats": incremental_stats,
        "rows": rows,
    }
    json_report.parent.mkdir(parents=True, exist_ok=True)
    json_report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_report.parent.mkdir(parents=True, exist_ok=True)
    markdown_report.write_text(render_markdown(report), encoding="utf-8")
    return report


def render_markdown(report):
    summary = report["summary"]
    lines = [
        "# Repository Retrieval Benchmark",
        "",
        f"- Captured at: `{report['captured_at']}`",
        f"- Commit: `{report['runtime']['commit']}`",
        f"- Branch: `{report['runtime']['branch']}`",
        f"- Retrieval mode: `{report['retrieval']['mode']}`",
        f"- Repository fingerprint: `{report['fixture']['repository_fingerprint']}`",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Tasks | {summary['task_count']} |",
        f"| Hit@1 | {summary['hit_at_1']:.2%} |",
        f"| Hit@3 | {summary['hit_at_3']:.2%} |",
        f"| Hit@5 | {summary['hit_at_5']:.2%} |",
        f"| MRR | {summary['mrr']:.4f} |",
        f"| Average latency | {summary['average_latency_ms']:.3f} ms |",
        f"| Index build | {summary['index_build_ms']:.3f} ms |",
        f"| Incremental refresh | {summary['incremental_refresh_ms']:.3f} ms |",
        f"| Indexed files | {summary['indexed_files']} |",
        f"| Chunks | {summary['chunks']} |",
        "",
        "## Task Results",
        "",
        "| Task | Category | Expected | Rank | Latency | Failure |",
        "| --- | --- | --- | ---: | ---: | --- |",
    ]
    for row in report["rows"]:
        lines.append(
            f"| {row['id']} | {row['category']} | `{row['expected_file']}` | "
            f"{row['rank'] or '-'} | {row['latency_ms']:.3f} ms | {row['failure_reason'] or '-'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the repository retrieval benchmark.")
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--tasks", default=str(DEFAULT_TASKS))
    parser.add_argument("--json-report", default=str(DEFAULT_JSON_REPORT))
    parser.add_argument("--markdown-report", default=str(DEFAULT_MARKDOWN_REPORT))
    args = parser.parse_args(argv)
    report = run_repository_retrieval_benchmark(
        root=args.cwd,
        tasks_path=args.tasks,
        json_report=args.json_report,
        markdown_report=args.markdown_report,
    )
    print(json.dumps(report["summary"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
