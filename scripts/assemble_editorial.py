#!/usr/bin/env python3
"""Join an editorial bundle into a new Markdown file; never call a provider."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core_v2.editorial import assemble_editorial_bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path, help="New .md file, must not already exist")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".md":
        parser.error("Output must be a .md file")
    try:
        content = assemble_editorial_bundle(args.bundle)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(content)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Editorial assembly failed: {exc}\n")
    print("PASS: segment alignment and reference hashes. Literary quality requires human review.")


if __name__ == "__main__":
    main()
