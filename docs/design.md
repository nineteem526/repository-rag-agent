# Design Notes

## Objective

Repository RAG should help a coding agent identify likely implementation sites before it reads or changes files. Search results are bounded evidence candidates, not permission to edit without reading the current file.

## Index Pipeline

The scanner walks from a resolved workspace root and refuses paths outside that root. It prunes version-control metadata, virtual environments, dependency trees, build outputs, caches, configured globs, binary files, unsupported extensions, and oversized files.

Every accepted file receives a SHA-256 content hash. Python files are parsed with the standard-library AST and produce function, class, method, and bounded module chunks. Invalid Python and non-Python text fall back to overlapping line windows. Markdown files also produce heading-based sections.

SQLite stores the file manifest and chunks. A full build replaces the index. An incremental refresh compares content hashes, reuses unchanged chunks, replaces changed files, and removes deleted files. Agent write tools can mark a path stale immediately through `RepositorySearchTool.mark_changed`.

## Retrieval

The zero-configuration ranker uses in-process TF-IDF cosine similarity. Symbol and path token overlap receive bounded boosts, while test and benchmark paths receive a small penalty. Tokenization expands snake_case, camelCase, and Chinese bigrams.

When an OpenAI-compatible embedding provider is configured, chunk vectors are stored in SQLite. Query-time dense cosine similarity is normalized and combined with lexical scoring through `REPO_RAG_HYBRID_ALPHA`. Incomplete provider configuration falls back to lexical retrieval.

## Resilience and Observability

Search concurrency is bounded with a process-local semaphore. Callers wait for a configured interval and receive the stable `repository_retrieval_busy` error when capacity remains unavailable. Incremental refreshes are serialized in-process, while SQLite uses WAL mode and a configured busy timeout for concurrent readers.

Embedding calls are protected by a closed/open/half-open circuit breaker. Indexing or query embedding failures do not abort lexical retrieval: the request is marked degraded, the fallback reason is returned as tool metadata, and repeated failures open the circuit until the cooldown expires.

Each index writes append-only JSONL events and an atomically replaced metrics snapshot beneath its index directory. Events contain a SHA-256 query hash, latency, result count, status, and fallback/error codes, but never the raw query or API key. `RepositoryIndex.get_observability_snapshot()` exposes counters and circuit state for health checks or external log collection.

## Safety

- All file paths resolve beneath the configured workspace.
- Search `top_k` is limited to 1-20.
- Query length and concurrent search capacity are bounded.
- Absolute and parent-traversing path globs are rejected.
- Snippets are capped before they cross the tool boundary.
- API keys are never written to the database or reports.
- Benchmark reports use relative paths and exclude their task definitions and outputs from indexing.

## Scaling Path

The current implementation targets one local repository. Larger installations should add a file watcher, background batching, approximate nearest-neighbor storage, per-language parsers, and a reranker. The public API keeps these changes behind `RepositoryIndex` and the tool adapter.
