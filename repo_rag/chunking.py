"""Stable, line-addressable chunking for repository files."""

import ast
from dataclasses import asdict, dataclass
import hashlib
from datetime import datetime, timezone

@dataclass(frozen=True)
class RepositoryChunk:
    chunk_id: str
    path: str
    start_line: int
    end_line: int
    content: str
    language: str
    symbol_name: str
    content_hash: str
    file_freshness: str
    indexed_at: str

    def to_dict(self):
        return asdict(self)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _chunk_id(path, start, end, symbol_name, content_hash):
    payload = f"{path}\0{start}\0{end}\0{symbol_name}\0{content_hash}"
    return "chunk:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _line_chunks(scanned_file, start_line, end_line, symbol_name, max_lines, overlap, indexed_at):
    lines = scanned_file.content.splitlines()
    if not lines:
        lines = [""]
    start_line = max(1, start_line)
    end_line = min(max(start_line, end_line), len(lines))
    chunks = []
    cursor = start_line
    while cursor <= end_line:
        chunk_end = min(end_line, cursor + max_lines - 1)
        content = "\n".join(lines[cursor - 1:chunk_end])
        content_hash = "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
        chunks.append(
            RepositoryChunk(
                chunk_id=_chunk_id(scanned_file.path, cursor, chunk_end, symbol_name, content_hash),
                path=scanned_file.path,
                start_line=cursor,
                end_line=chunk_end,
                content=content,
                language=scanned_file.language,
                symbol_name=symbol_name,
                content_hash=content_hash,
                file_freshness=scanned_file.content_hash,
                indexed_at=indexed_at,
            )
        )
        if chunk_end >= end_line:
            break
        cursor = max(cursor + 1, chunk_end - overlap + 1)
    return chunks


def _python_spans(content):
    tree = ast.parse(content)
    spans = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            spans.append((node.lineno, node.end_lineno or node.lineno, node.name))
        elif isinstance(node, ast.ClassDef):
            spans.append((node.lineno, node.end_lineno or node.lineno, node.name))
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    spans.append((child.lineno, child.end_lineno or child.lineno, f"{node.name}.{child.name}"))
    return sorted(spans, key=lambda item: (item[0], item[1], item[2]))


def _markdown_spans(content):
    lines = content.splitlines()
    starts = [index for index, line in enumerate(lines, start=1) if line.lstrip().startswith("#")]
    if not starts:
        return []
    spans = []
    if starts[0] > 1:
        spans.append((1, starts[0] - 1, "document"))
    for index, start in enumerate(starts):
        end = starts[index + 1] - 1 if index + 1 < len(starts) else len(lines)
        symbol = lines[start - 1].lstrip("# ").strip() or "section"
        spans.append((start, end, symbol))
    return spans


def chunk_file(scanned_file, max_lines=80, overlap=12):
    max_lines = int(max_lines)
    overlap = int(overlap)
    if max_lines < 1:
        raise ValueError("max_lines must be positive")
    if overlap < 0 or overlap >= max_lines:
        raise ValueError("overlap must be in [0, max_lines)")

    indexed_at = _now()
    total_lines = max(1, len(scanned_file.content.splitlines()))
    spans = []
    if scanned_file.language == "python":
        try:
            spans = _python_spans(scanned_file.content)
        except (SyntaxError, ValueError):
            spans = []
    elif scanned_file.language == "markdown":
        spans = _markdown_spans(scanned_file.content)

    if not spans:
        return _line_chunks(scanned_file, 1, total_lines, "", max_lines, overlap, indexed_at)

    chunks = _line_chunks(scanned_file, 1, total_lines, "module", max_lines, overlap, indexed_at)
    for start, end, symbol_name in spans:
        chunks.extend(_line_chunks(scanned_file, start, end, symbol_name, max_lines, overlap, indexed_at))
    unique = {chunk.chunk_id: chunk for chunk in chunks}
    return sorted(unique.values(), key=lambda chunk: (chunk.start_line, chunk.end_line, chunk.symbol_name))
