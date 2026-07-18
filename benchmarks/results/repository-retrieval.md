# Repository Retrieval Benchmark

- Captured at: `2026-07-18T08:12:50.562319+00:00`
- Commit: `0363502c716d1ce767d8783162c912cdd2cf3328`
- Branch: `main`
- Retrieval mode: `lexical`
- Repository fingerprint: `sha256:e062b27eeb82a0033d0c1883b76875e313744e125d41f1ef6fa4f561d218921e`

## Summary

| Metric | Value |
| --- | ---: |
| Tasks | 8 |
| Hit@1 | 62.50% |
| Hit@3 | 100.00% |
| Hit@5 | 100.00% |
| MRR | 0.8125 |
| Average latency | 97.470 ms |
| Index build | 187.307 ms |
| Incremental refresh | 41.055 ms |
| Indexed files | 13 |
| Chunks | 155 |

## Task Results

| Task | Category | Expected | Rank | Latency | Failure |
| --- | --- | --- | ---: | ---: | --- |
| safe-scan | safety | `repo_rag/scanner.py` | 2 | 92.763 ms | - |
| ast-chunking | chunking | `repo_rag/chunking.py` | 2 | 104.848 ms | - |
| incremental-refresh | freshness | `repo_rag/index.py` | 1 | 112.686 ms | - |
| lexical-ranking | retrieval | `repo_rag/index.py` | 1 | 108.909 ms | - |
| embedding-adapter | embeddings | `repo_rag/embeddings.py` | 1 | 115.779 ms | - |
| agent-tool | agent-integration | `repo_rag/tool.py` | 1 | 73.681 ms | - |
| command-line | cli | `repo_rag/cli.py` | 2 | 94.205 ms | - |
| benchmark-report | evaluation | `repo_rag/benchmark.py` | 1 | 76.886 ms | - |
