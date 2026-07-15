# Repository Retrieval Benchmark

- Captured at: `2026-07-15T08:34:07.513503+00:00`
- Commit: `017d19e62f4b36232f37b19ece55b7ac18e5c08f`
- Branch: `main`
- Retrieval mode: `lexical`
- Repository fingerprint: `sha256:db4ec8230ae1a0b5749afb5d57241a64a4e370d9b350f4a8511be76bf5084758`

## Summary

| Metric | Value |
| --- | ---: |
| Tasks | 8 |
| Hit@1 | 50.00% |
| Hit@3 | 100.00% |
| Hit@5 | 100.00% |
| MRR | 0.7500 |
| Average latency | 67.210 ms |
| Index build | 47.820 ms |
| Incremental refresh | 26.399 ms |
| Indexed files | 12 |
| Chunks | 115 |

## Task Results

| Task | Category | Expected | Rank | Latency | Failure |
| --- | --- | --- | ---: | ---: | --- |
| safe-scan | safety | `repo_rag/scanner.py` | 2 | 62.304 ms | - |
| ast-chunking | chunking | `repo_rag/chunking.py` | 2 | 65.569 ms | - |
| incremental-refresh | freshness | `repo_rag/index.py` | 1 | 63.441 ms | - |
| lexical-ranking | retrieval | `repo_rag/index.py` | 1 | 65.262 ms | - |
| embedding-adapter | embeddings | `repo_rag/embeddings.py` | 1 | 71.108 ms | - |
| agent-tool | agent-integration | `repo_rag/tool.py` | 2 | 70.408 ms | - |
| command-line | cli | `repo_rag/cli.py` | 2 | 71.295 ms | - |
| benchmark-report | evaluation | `repo_rag/benchmark.py` | 1 | 68.296 ms | - |
