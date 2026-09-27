#!/usr/bin/env python3
"""Apply evidenced editorial decisions to a book; no model calls or book rewrites."""
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core_v2.book_context import BookContext, atomic_json, digest, read_json


def update_decisions(context_root, decision_file, *, check_only=False):
    root = Path(context_root).resolve()
    source = read_json(root / "source-map.json")
    if not isinstance(source, dict) or not isinstance(source.get("chunks"), list):
        raise ValueError("Book source map unavailable")
    if not all(isinstance(s, str) and s.strip() for s in source["chunks"]):
        raise ValueError("Invalid book source map")
    if source.get("source_hash") != digest(source["chunks"]) or root.name != source["source_hash"]:
        raise ValueError("Source map does not match this book")
    book = BookContext([SimpleNamespace(content=s) for s in source["chunks"]], root.parent.parent)
    data = read_json(decision_file)
    book.validate_decisions(data)
    old = read_json(root / "decisions.json")
    before = BookContext([SimpleNamespace(content=s) for s in source["chunks"]], root.parent.parent)
    if old is not None:
        before.validate_decisions(old)
    affected = [i for i in range(len(book.sources)) if before.render_for(i) != book.render_for(i)]
    if not check_only:
        if old is not None:
            atomic_json(root / "decision-history" / (digest(old) + ".json"), old)
        atomic_json(root / "decisions.json", data)
    return {"approved_decisions": len(book.decisions), "affected_chunks": affected,
            "applied": not check_only,
            "note": "Existing books unchanged; affected prompts invalidate caches on the next job."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("context_root", type=Path)
    parser.add_argument("decisions", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(update_decisions(args.context_root, args.decisions, check_only=args.check), ensure_ascii=False))
    except ValueError as error:
        parser.exit(2, str(error) + "\n")


if __name__ == "__main__":
    main()
