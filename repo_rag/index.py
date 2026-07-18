"""Persistent incremental repository index and hybrid retrieval."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from fnmatch import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from .chunking import chunk_file
from .embeddings import OpenAICompatibleEmbeddingProvider
from .errors import IndexNotBuiltError, RetrievalBusyError, RetrievalDisabledError, RetrievalPathError
from .resilience import EmbeddingCircuitBreaker, RetrievalTelemetry
from .scanner import RepositoryScanner


TOKEN_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]*|\d+|[\u4e00-\u9fff]+")


def _env_bool(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class RepositoryIndexConfig:
    enabled: bool = True
    index_dir: str = ".repo-rag/index"
    embedding_provider: str = "lexical"
    embedding_model: str = ""
    embedding_api_base: str = ""
    embedding_api_key: str = ""
    top_k: int = 5
    hybrid_alpha: float = 0.65
    max_index_file_size: int = 1_000_000
    max_chunk_lines: int = 80
    chunk_overlap: int = 12
    max_snippet_chars: int = 1200
    max_query_chars: int = 2000
    max_concurrent_searches: int = 4
    concurrency_wait_ms: int = 2000
    sqlite_busy_timeout_ms: int = 3000
    refresh_min_interval_ms: int = 250
    embedding_failure_threshold: int = 2
    embedding_cooldown_seconds: int = 30
    ignore_patterns: tuple = ()

    @classmethod
    def from_env(cls):
        patterns = tuple(item.strip() for item in os.environ.get("REPO_RAG_IGNORE", "").split(",") if item.strip())
        return cls(
            enabled=_env_bool("REPO_RAG_ENABLED", True),
            index_dir=os.environ.get("REPO_RAG_INDEX_DIR", ".repo-rag/index"),
            embedding_provider=os.environ.get("REPO_RAG_EMBEDDING_PROVIDER", "lexical").strip().lower(),
            embedding_model=os.environ.get("REPO_RAG_EMBEDDING_MODEL", "").strip(),
            embedding_api_base=os.environ.get("REPO_RAG_EMBEDDING_API_BASE", "").strip(),
            embedding_api_key=os.environ.get("REPO_RAG_EMBEDDING_API_KEY", "").strip(),
            top_k=int(os.environ.get("REPO_RAG_TOP_K", "5")),
            hybrid_alpha=float(os.environ.get("REPO_RAG_HYBRID_ALPHA", "0.65")),
            max_index_file_size=int(os.environ.get("REPO_RAG_MAX_FILE_SIZE", "1000000")),
            max_chunk_lines=int(os.environ.get("REPO_RAG_MAX_CHUNK_LINES", "80")),
            chunk_overlap=int(os.environ.get("REPO_RAG_CHUNK_OVERLAP", "12")),
            max_snippet_chars=int(os.environ.get("REPO_RAG_MAX_SNIPPET_CHARS", "1200")),
            max_query_chars=int(os.environ.get("REPO_RAG_MAX_QUERY_CHARS", "2000")),
            max_concurrent_searches=int(os.environ.get("REPO_RAG_MAX_CONCURRENT_SEARCHES", "4")),
            concurrency_wait_ms=int(os.environ.get("REPO_RAG_CONCURRENCY_WAIT_MS", "2000")),
            sqlite_busy_timeout_ms=int(os.environ.get("REPO_RAG_SQLITE_BUSY_TIMEOUT_MS", "3000")),
            refresh_min_interval_ms=int(os.environ.get("REPO_RAG_REFRESH_MIN_INTERVAL_MS", "250")),
            embedding_failure_threshold=int(os.environ.get("REPO_RAG_EMBEDDING_FAILURE_THRESHOLD", "2")),
            embedding_cooldown_seconds=int(os.environ.get("REPO_RAG_EMBEDDING_COOLDOWN_SECONDS", "30")),
            ignore_patterns=patterns,
        )


class RepositoryIndex:
    SCHEMA_VERSION = 1

    def __init__(self, root, config=None, embedding_provider=None):
        self.root = Path(root).resolve()
        self.config = config or RepositoryIndexConfig.from_env()
        index_dir = Path(self.config.index_dir)
        index_dir = index_dir if index_dir.is_absolute() else self.root / index_dir
        self.index_dir = index_dir.resolve()
        try:
            self.index_dir.relative_to(self.root)
        except ValueError as exc:
            raise RetrievalPathError("REPO_RAG_INDEX_DIR must stay inside the workspace") from exc
        self.db_path = self.index_dir / "repository.db"
        self.scanner = RepositoryScanner(
            self.root,
            max_file_size=self.config.max_index_file_size,
            ignore_patterns=self.config.ignore_patterns,
        )
        self.embedding_provider = embedding_provider if embedding_provider is not None else self._provider_from_config()
        self.embedding_fallback = self.config.embedding_provider not in {"", "lexical", "none"} and self.embedding_provider is None
        self._sync_lock = threading.RLock()
        self._last_refresh_completed = 0.0
        self._search_slots = threading.BoundedSemaphore(max(1, int(self.config.max_concurrent_searches)))
        self._operation_state = threading.local()
        self.embedding_circuit = EmbeddingCircuitBreaker(
            failure_threshold=self.config.embedding_failure_threshold,
            cooldown_seconds=self.config.embedding_cooldown_seconds,
        )
        self.telemetry = RetrievalTelemetry(self.index_dir)

    @classmethod
    def from_env(cls, root):
        return cls(root, RepositoryIndexConfig.from_env())

    def _provider_from_config(self):
        if self.config.embedding_provider not in {"openai", "openai-compatible"}:
            return None
        if not (self.config.embedding_api_base and self.config.embedding_api_key and self.config.embedding_model):
            return None
        return OpenAICompatibleEmbeddingProvider(
            self.config.embedding_api_base,
            self.config.embedding_api_key,
            self.config.embedding_model,
        )

    def _check_enabled(self):
        if not self.config.enabled:
            raise RetrievalDisabledError("repository retrieval is disabled by REPO_RAG_ENABLED")

    @contextmanager
    def _connect(self, create=True):
        if not create and not self.db_path.exists():
            raise IndexNotBuiltError("repository index not found; run `repo-rag build --cwd .`")
        self.index_dir.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.db_path,
            timeout=max(0.001, self.config.sqlite_busy_timeout_ms / 1000),
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {max(1, int(self.config.sqlite_busy_timeout_ms))}")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA foreign_keys = ON")
        self._create_schema(connection)
        try:
            yield connection
        finally:
            connection.close()

    def _create_schema(self, connection):
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY,
                content_hash TEXT NOT NULL,
                language TEXT NOT NULL,
                size INTEGER NOT NULL,
                indexed_at TEXT NOT NULL,
                stale INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS chunks (
                chunk_id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                content TEXT NOT NULL,
                language TEXT NOT NULL,
                symbol_name TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                file_freshness TEXT NOT NULL,
                indexed_at TEXT NOT NULL,
                embedding_json TEXT,
                FOREIGN KEY(path) REFERENCES files(path) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path);
            """
        )
        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES('schema_version', ?)",
            (str(self.SCHEMA_VERSION),),
        )
        connection.commit()

    def build_index(self):
        self._check_enabled()
        return self._sync(force=True)

    def refresh_index(self):
        self._check_enabled()
        if not self.db_path.exists():
            raise IndexNotBuiltError("repository index not found; run `repo-rag build --cwd .`")
        return self._sync(force=False)

    def _refresh_for_search(self):
        self._check_enabled()
        if not self.db_path.exists():
            raise IndexNotBuiltError("repository index not found; run `repo-rag build --cwd .`")
        with self._sync_lock:
            minimum_interval = max(0.0, self.config.refresh_min_interval_ms / 1000)
            elapsed = time.monotonic() - self._last_refresh_completed
            if self._last_refresh_completed and elapsed < minimum_interval:
                started = time.perf_counter()
                stats = self.get_index_stats()
                stats.update(
                    {
                        "added_files": 0,
                        "updated_files": 0,
                        "unchanged_files": stats["file_count"],
                        "removed_files": 0,
                        "embedding_fallback_files": 0,
                        "refresh_skipped": True,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    }
                )
                return stats
            return self._sync(force=False)

    def _sync(self, force):
        started = time.perf_counter()
        fallback_files = 0
        with self._sync_lock:
            scanned = {item.path: item for item in self.scanner.scan()}
            with self._connect(create=True) as connection:
                existing = {row["path"]: dict(row) for row in connection.execute("SELECT * FROM files")}
                removed = sorted(set(existing) - set(scanned))
                for path in removed:
                    connection.execute("DELETE FROM files WHERE path = ?", (path,))

                added = 0
                updated = 0
                unchanged = 0
                for path, scanned_file in scanned.items():
                    old = existing.get(path)
                    if not force and old and old["content_hash"] == scanned_file.content_hash and not old["stale"]:
                        unchanged += 1
                        continue
                    fallback_reason = self._replace_file(connection, scanned_file)
                    fallback_files += bool(fallback_reason)
                    if old:
                        updated += 1
                    else:
                        added += 1
                connection.commit()

            stats = self.get_index_stats()
            stats.update(
                {
                    "added_files": added,
                    "updated_files": updated,
                    "unchanged_files": unchanged,
                    "removed_files": len(removed),
                    "embedding_fallback_files": fallback_files,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                }
            )
            self._last_refresh_completed = time.monotonic()
        self.telemetry.record(
            {
                "operation": "index_sync",
                "status": "degraded" if fallback_files else "ok",
                "force": bool(force),
                "duration_ms": stats["duration_ms"],
                "added_files": added,
                "updated_files": updated,
                "unchanged_files": unchanged,
                "removed_files": len(removed),
                "embedding_fallback_files": fallback_files,
            }
        )
        return stats

    def _replace_file(self, connection, scanned_file):
        chunks = chunk_file(
            scanned_file,
            max_lines=self.config.max_chunk_lines,
            overlap=self.config.chunk_overlap,
        )
        embeddings = None
        fallback_reason = ""
        if chunks:
            embeddings, fallback_reason = self._embedding_vectors([chunk.content for chunk in chunks])
        connection.execute("DELETE FROM files WHERE path = ?", (scanned_file.path,))
        indexed_at = chunks[0].indexed_at if chunks else ""
        connection.execute(
            "INSERT INTO files(path, content_hash, language, size, indexed_at, stale) VALUES(?, ?, ?, ?, ?, 0)",
            (scanned_file.path, scanned_file.content_hash, scanned_file.language, scanned_file.size, indexed_at),
        )
        for index, chunk in enumerate(chunks):
            embedding_json = json.dumps(embeddings[index]) if embeddings is not None else None
            connection.execute(
                """INSERT INTO chunks(
                    chunk_id, path, start_line, end_line, content, language, symbol_name,
                    content_hash, file_freshness, indexed_at, embedding_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    chunk.chunk_id,
                    chunk.path,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.content,
                    chunk.language,
                    chunk.symbol_name,
                    chunk.content_hash,
                    chunk.file_freshness,
                    chunk.indexed_at,
                    embedding_json,
                ),
            )
        return fallback_reason

    def index_file(self, path):
        self._check_enabled()
        scanned_file = self.scanner.scan_path(path)
        if scanned_file is None:
            raise ValueError("file is missing, ignored, binary, unsupported, or too large")
        with self._connect(create=True) as connection:
            self._replace_file(connection, scanned_file)
            connection.commit()
        return {"path": scanned_file.path, **self.get_index_stats()}

    def invalidate_file(self, path):
        relative = self._relative_path(path)
        if not self.db_path.exists():
            return False
        with self._connect(create=False) as connection:
            cursor = connection.execute("UPDATE files SET stale = 1 WHERE path = ?", (relative,))
            connection.commit()
            invalidated = cursor.rowcount > 0
        if invalidated:
            self._last_refresh_completed = 0.0
            self.telemetry.record({"operation": "index_invalidate", "status": "ok", "path": relative})
        return invalidated

    def remove_file(self, path):
        relative = self._relative_path(path)
        if not self.db_path.exists():
            return False
        with self._connect(create=False) as connection:
            cursor = connection.execute("DELETE FROM files WHERE path = ?", (relative,))
            connection.commit()
            return cursor.rowcount > 0

    def _relative_path(self, path):
        resolved = self.scanner.resolve(path)
        return resolved.relative_to(self.root).as_posix()

    def search(self, query, top_k=None, path_glob=None):
        self._check_enabled()
        query = str(query).strip()
        if not query:
            raise ValueError("query must not be empty")
        if len(query) > self.config.max_query_chars:
            raise ValueError(f"query must not exceed {self.config.max_query_chars} characters")
        top_k = self.config.top_k if top_k is None else int(top_k)
        if top_k < 1 or top_k > 20:
            raise ValueError("top_k must be in [1, 20]")
        path_glob = self._validate_glob(path_glob)
        query_hash = "sha256:" + hashlib.sha256(query.encode("utf-8")).hexdigest()
        wait_seconds = max(0.0, self.config.concurrency_wait_ms / 1000)
        if not self._search_slots.acquire(timeout=wait_seconds):
            metadata = self._record_search(
                status="rejected",
                query_hash=query_hash,
                top_k=top_k,
                path_glob=path_glob,
                duration_ms=round(wait_seconds * 1000, 3),
                error_code=RetrievalBusyError.code,
            )
            self._operation_state.last_search_metadata = metadata
            raise RetrievalBusyError("repository retrieval is busy; retry after the current searches finish")

        started = time.perf_counter()
        fallback_reason = ""
        try:
            refresh_stats = self._refresh_for_search()
            if refresh_stats.get("embedding_fallback_files"):
                fallback_reason = "embedding_index_fallback"

            with self._connect(create=False) as connection:
                rows = [
                    dict(row)
                    for row in connection.execute("SELECT * FROM chunks ORDER BY path, start_line, symbol_name")
                ]
            if path_glob:
                rows = [row for row in rows if fnmatch(row["path"], path_glob)]
            if not rows:
                metadata = self._record_search(
                    status="degraded" if fallback_reason else "ok",
                    query_hash=query_hash,
                    top_k=top_k,
                    path_glob=path_glob,
                    duration_ms=round((time.perf_counter() - started) * 1000, 3),
                    result_count=0,
                    fallback_reason=fallback_reason,
                )
                self._operation_state.last_search_metadata = metadata
                return []

            lexical_scores = self._lexical_scores(query, rows)
            semantic_scores, semantic_fallback = self._semantic_scores(query, rows)
            fallback_reason = fallback_reason or semantic_fallback
            lexical_max = max(lexical_scores) if lexical_scores else 0.0
            semantic_max = max(semantic_scores) if semantic_scores else 0.0
            ranked = []
            for index, row in enumerate(rows):
                lexical = lexical_scores[index]
                semantic = semantic_scores[index] if semantic_scores else None
                lexical_normalized = lexical / lexical_max if lexical_max else 0.0
                semantic_normalized = semantic / semantic_max if semantic is not None and semantic_max else 0.0
                if semantic is None:
                    score = lexical_normalized
                else:
                    score = (
                        self.config.hybrid_alpha * semantic_normalized
                        + (1 - self.config.hybrid_alpha) * lexical_normalized
                    )
                if score <= 0:
                    continue
                ranked.append((score, lexical, semantic, row))
            ranked.sort(
                key=lambda item: (-item[0], item[3]["path"], item[3]["start_line"], item[3]["symbol_name"])
            )
            results = [
                self._result(row, score, lexical, semantic)
                for score, lexical, semantic, row in ranked[:top_k]
            ]
            metadata = self._record_search(
                status="degraded" if fallback_reason else "ok",
                query_hash=query_hash,
                top_k=top_k,
                path_glob=path_glob,
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                result_count=len(results),
                fallback_reason=fallback_reason,
            )
            self._operation_state.last_search_metadata = metadata
            return results
        except Exception as exc:
            metadata = self._record_search(
                status="error",
                query_hash=query_hash,
                top_k=top_k,
                path_glob=path_glob,
                duration_ms=round((time.perf_counter() - started) * 1000, 3),
                fallback_reason=fallback_reason,
                error_code=getattr(exc, "code", "repository_retrieval_failed"),
            )
            self._operation_state.last_search_metadata = metadata
            raise
        finally:
            self._search_slots.release()

    def _result(self, row, score, lexical, semantic):
        content = row["content"]
        if len(content) > self.config.max_snippet_chars:
            content = content[: self.config.max_snippet_chars] + "\n...[truncated]"
        result = {
            "path": row["path"],
            "start_line": row["start_line"],
            "end_line": row["end_line"],
            "snippet": content,
            "score": round(float(score), 6),
            "lexical_score": round(float(lexical), 6),
            "symbol_name": row["symbol_name"] or None,
            "source_type": row["language"],
            "freshness": row["file_freshness"],
        }
        if semantic is not None:
            result["semantic_score"] = round(float(semantic), 6)
        return result

    @staticmethod
    def _validate_glob(path_glob):
        if path_glob is None:
            return None
        value = str(path_glob).strip().replace("\\", "/")
        if not value:
            return None
        if Path(value).is_absolute() or ".." in Path(value).parts:
            raise RetrievalPathError("path_glob must stay inside the workspace")
        return value

    @classmethod
    def _tokens(cls, text):
        tokens = []
        for match in TOKEN_PATTERN.findall(str(text)):
            lowered = match.lower()
            tokens.append(lowered)
            if "_" in lowered:
                tokens.extend(part for part in lowered.split("_") if part)
            camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", match).lower().split()
            if len(camel) > 1:
                tokens.extend(camel)
            if re.fullmatch(r"[\u4e00-\u9fff]+", match) and len(match) > 1:
                tokens.extend(match[index:index + 2] for index in range(len(match) - 1))
        return tokens

    @classmethod
    def _lexical_scores(cls, query, rows):
        documents = [cls._tokens(f"{row['path']} {row['symbol_name']} {row['content']}") for row in rows]
        query_tokens = cls._tokens(query)
        query_set = set(query_tokens)
        document_frequency = Counter()
        for tokens in documents:
            document_frequency.update(set(tokens))
        count = len(documents)
        idf = {token: math.log((count + 1) / (frequency + 1)) + 1 for token, frequency in document_frequency.items()}
        query_vector = cls._tfidf(query_tokens, idf)
        scores = []
        for row, tokens in zip(rows, documents):
            score = cls._cosine(query_vector, cls._tfidf(tokens, idf))
            symbol_tokens = set(cls._tokens(row["symbol_name"]))
            path_tokens = set(cls._tokens(row["path"]))
            if query_set:
                score += 0.35 * len(query_set & symbol_tokens) / len(query_set)
                score += 0.08 * len(query_set & path_tokens) / len(query_set)
            path = row["path"]
            if path.startswith(("src/", "lib/", "app/", "repo_rag/")):
                score += 0.04
            elif path.startswith("examples/"):
                score *= 0.88
            elif path.startswith("tests/") or path.startswith("benchmarks/"):
                score *= 0.92
            scores.append(score)
        return scores

    @staticmethod
    def _tfidf(tokens, idf):
        counts = Counter(tokens)
        total = sum(counts.values()) or 1
        return {token: (frequency / total) * idf.get(token, 0.0) for token, frequency in counts.items() if token in idf}

    @staticmethod
    def _cosine(left, right):
        if not left or not right:
            return 0.0
        numerator = sum(value * right.get(token, 0.0) for token, value in left.items())
        left_norm = math.sqrt(sum(value * value for value in left.values()))
        right_norm = math.sqrt(sum(value * value for value in right.values()))
        return numerator / (left_norm * right_norm) if left_norm and right_norm else 0.0

    def _embedding_vectors(self, texts):
        if not self.embedding_provider:
            reason = "embedding_provider_unavailable" if self.embedding_fallback else ""
            return None, reason
        if not self.embedding_circuit.before_call():
            return None, "embedding_circuit_open"
        try:
            vectors = self.embedding_provider.embed(texts)
        except Exception as exc:
            self.embedding_circuit.record_failure(exc)
            return None, f"embedding_error:{type(exc).__name__}"
        self.embedding_circuit.record_success()
        return vectors, ""

    def _semantic_scores(self, query, rows):
        vectors, fallback_reason = self._embedding_vectors([query])
        if vectors is None:
            return [], fallback_reason
        query_vector = vectors[0]
        scores = []
        for row in rows:
            if not row["embedding_json"]:
                scores.append(0.0)
                continue
            scores.append(self._cosine_dense(query_vector, json.loads(row["embedding_json"])))
        return scores, fallback_reason

    def _record_search(
        self,
        *,
        status,
        query_hash,
        top_k,
        path_glob,
        duration_ms,
        result_count=0,
        fallback_reason="",
        error_code="",
    ):
        return self.telemetry.record(
            {
                "operation": "search",
                "status": status,
                "query_hash": query_hash,
                "top_k": top_k,
                "path_glob": path_glob or "",
                "duration_ms": duration_ms,
                "result_count": result_count,
                "fallback_used": bool(fallback_reason),
                "fallback_reason": fallback_reason,
                "error_code": error_code,
            }
        )

    def get_last_search_metadata(self):
        return getattr(self._operation_state, "last_search_metadata", None)

    def get_observability_snapshot(self):
        return {
            "telemetry": self.telemetry.snapshot(),
            "embedding_circuit": self.embedding_circuit.snapshot(),
        }

    @staticmethod
    def _cosine_dense(left, right):
        if not left or not right or len(left) != len(right):
            return 0.0
        numerator = sum(a * b for a, b in zip(left, right))
        left_norm = math.sqrt(sum(value * value for value in left))
        right_norm = math.sqrt(sum(value * value for value in right))
        return numerator / (left_norm * right_norm) if left_norm and right_norm else 0.0

    def get_index_stats(self):
        if not self.db_path.exists():
            return {
                "status": "not_built",
                "index_path": str(self.db_path.relative_to(self.root)),
                "file_count": 0,
                "chunk_count": 0,
                "stale_file_count": 0,
                "retrieval_mode": "lexical",
                "embedding_fallback": self.embedding_fallback,
                "repository_fingerprint": "",
            }
        with self._connect(create=False) as connection:
            file_count = connection.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            chunk_count = connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            stale_count = connection.execute("SELECT COUNT(*) FROM files WHERE stale = 1").fetchone()[0]
            hashes = list(connection.execute("SELECT path, content_hash FROM files ORDER BY path"))
        fingerprint = hashlib.sha256(
            "\n".join(f"{row['path']}:{row['content_hash']}" for row in hashes).encode("utf-8")
        ).hexdigest()
        return {
            "status": "ready" if not stale_count else "stale",
            "index_path": str(self.db_path.relative_to(self.root)),
            "file_count": file_count,
            "chunk_count": chunk_count,
            "stale_file_count": stale_count,
            "retrieval_mode": "hybrid" if self.embedding_provider else "lexical",
            "embedding_provider": getattr(self.embedding_provider, "identity", "none"),
            "embedding_fallback": self.embedding_fallback,
            "repository_fingerprint": "sha256:" + fingerprint,
        }
