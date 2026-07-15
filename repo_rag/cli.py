"""Command-line interface for building and querying a local repository index."""

import argparse
import json
from pathlib import Path

from .index import RepositoryIndex


def build_parser():
    parser = argparse.ArgumentParser(prog="repo-rag", description="Local, incremental repository retrieval.")
    parser.add_argument("command", choices=("build", "refresh", "status", "search"))
    parser.add_argument("query", nargs="?", default="")
    parser.add_argument("--cwd", default=".", help="Repository root to index")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--path-glob", default=None)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    index = RepositoryIndex.from_env(Path(args.cwd).resolve())
    if args.command == "build":
        result = index.build_index()
    elif args.command == "refresh":
        result = index.refresh_index()
    elif args.command == "status":
        result = index.get_index_stats()
    else:
        if not args.query.strip():
            raise SystemExit("search requires a query")
        result = index.search(args.query, top_k=args.top_k, path_glob=args.path_glob)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0
