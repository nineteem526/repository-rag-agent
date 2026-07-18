"""Public API for the standalone repository RAG package."""

from .chunking import RepositoryChunk, chunk_file
from .errors import (
    IndexNotBuiltError,
    RepositoryRetrievalError,
    RetrievalBusyError,
    RetrievalDisabledError,
    RetrievalPathError,
)
from .index import RepositoryIndex, RepositoryIndexConfig
from .scanner import RepositoryScanner, ScannedFile
from .tool import RepositorySearchTool, SEMANTIC_SEARCH_TOOL_SCHEMA

__all__ = [
    "IndexNotBuiltError",
    "RepositoryChunk",
    "RepositoryIndex",
    "RepositoryIndexConfig",
    "RepositoryRetrievalError",
    "RepositoryScanner",
    "RepositorySearchTool",
    "RetrievalBusyError",
    "RetrievalDisabledError",
    "RetrievalPathError",
    "SEMANTIC_SEARCH_TOOL_SCHEMA",
    "ScannedFile",
    "chunk_file",
]
