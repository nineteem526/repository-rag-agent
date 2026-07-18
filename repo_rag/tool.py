"""Small adapter for exposing repository retrieval as an agent tool."""

from .errors import RepositoryRetrievalError


SEMANTIC_SEARCH_TOOL_SCHEMA = {
    "name": "semantic_search_repo",
    "description": "Locate relevant files, symbols, and line ranges before reading or editing code.",
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            "path_glob": {"type": "string"},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}


class RepositorySearchTool:
    """Framework-neutral wrapper with stable success and error payloads."""

    def __init__(self, index):
        self.index = index

    def execute(self, arguments):
        arguments = dict(arguments or {})
        unknown = set(arguments) - {"query", "top_k", "path_glob"}
        if unknown:
            return self._error("invalid_arguments", f"unknown arguments: {sorted(unknown)}")
        try:
            results = self.index.search(
                arguments.get("query", ""),
                top_k=arguments.get("top_k"),
                path_glob=arguments.get("path_glob"),
            )
        except RepositoryRetrievalError as exc:
            return self._error(exc.code, str(exc), self.index.get_last_search_metadata())
        except (TypeError, ValueError) as exc:
            return self._error("invalid_arguments", str(exc))
        return {
            "ok": True,
            "results": results,
            "metadata": self.index.get_last_search_metadata(),
        }

    def mark_changed(self, path):
        """Mark a file stale after a successful write tool call."""
        return self.index.invalidate_file(path)

    @staticmethod
    def _error(code, message, metadata=None):
        payload = {"ok": False, "error": {"code": code, "message": message}}
        if metadata:
            payload["metadata"] = metadata
        return payload
