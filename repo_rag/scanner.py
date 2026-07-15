"""Workspace-confined repository scanner."""

from dataclasses import dataclass
from fnmatch import fnmatch
import hashlib
import os
from pathlib import Path

from .errors import RetrievalPathError


LANGUAGES = {
    ".py": "python",
    ".java": "java",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "config",
    ".txt": "text",
    ".sh": "shell",
    ".ps1": "powershell",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".sql": "sql",
}

DEFAULT_IGNORED_NAMES = {
    ".git",
    ".repo-rag",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "target",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}


@dataclass(frozen=True)
class ScannedFile:
    path: str
    absolute_path: Path
    content: str
    language: str
    content_hash: str
    size: int


class RepositoryScanner:
    def __init__(self, root, max_file_size=1_000_000, ignore_patterns=()):
        self.root = Path(root).resolve()
        self.max_file_size = int(max_file_size)
        self.ignore_patterns = tuple(str(pattern).strip() for pattern in ignore_patterns if str(pattern).strip())

    def resolve(self, raw_path):
        path = Path(raw_path)
        candidate = path if path.is_absolute() else self.root / path
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise RetrievalPathError(f"path escapes workspace: {raw_path}") from exc
        return resolved

    def scan(self):
        files = []
        for current, directories, names in os.walk(self.root, topdown=True, followlinks=False):
            current_path = Path(current)
            directories[:] = sorted(
                directory
                for directory in directories
                if not self._ignored((current_path / directory).relative_to(self.root).as_posix())
            )
            for name in sorted(names):
                item = self.scan_path(current_path / name)
                if item is not None:
                    files.append(item)
        return files

    def scan_path(self, raw_path):
        path = self.resolve(raw_path)
        if not path.is_file():
            return None
        relative = path.relative_to(self.root).as_posix()
        if self._ignored(relative):
            return None
        if not self._supported(path):
            return None
        size = path.stat().st_size
        if size > self.max_file_size:
            return None
        data = path.read_bytes()
        if b"\0" in data:
            return None
        content = data.decode("utf-8", errors="replace")
        return ScannedFile(
            path=relative,
            absolute_path=path,
            content=content,
            language=LANGUAGES.get(path.suffix.lower(), "text"),
            content_hash="sha256:" + hashlib.sha256(data).hexdigest(),
            size=size,
        )

    def _ignored(self, relative):
        parts = Path(relative).parts
        if any(part in DEFAULT_IGNORED_NAMES for part in parts):
            return True
        return any(fnmatch(relative, pattern) or any(fnmatch(part, pattern) for part in parts) for pattern in self.ignore_patterns)

    @staticmethod
    def _supported(path):
        if path.name.lower().startswith("readme"):
            return True
        return path.suffix.lower() in LANGUAGES
