"""Fail if the tree contains private markers.

Patterns come from built-in checks (mail addresses, home paths) plus an optional deny list given by the environment
variable AGENTMEM_DENY_FILE (one regex per line; keep that file outside the repository).
Usage: python3 scripts/privacy_scan.py <dir>
"""
import os
import re
import sys
from pathlib import Path

BUILTIN = [r"[\w.+-]+@(?!example\.)[\w-]+\.[a-z]{2,}", r"/Users/[a-z]", r"/home/[a-z]+/"]
SKIP_DIRS = {".git", "__pycache__"}
SKIP_FILES = {"LICENSE"}


def main(root: str) -> int:
    pats = list(BUILTIN)
    deny = os.environ.get("AGENTMEM_DENY_FILE")
    if deny and Path(deny).is_file():
        pats += [l.strip() for l in Path(deny).read_text().splitlines() if l.strip() and not l.startswith("#")]
    rx = [re.compile(p, re.I) for p in pats]
    bad = 0
    for p in Path(root).rglob("*"):
        if p.is_dir() or SKIP_DIRS & set(p.parts) or p.name in SKIP_FILES or p.suffix in (".png", ".jpg", ".sqlite"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for r in rx:
                if r.search(line):
                    print(f"{p}:{n}: matches {r.pattern!r}")
                    bad += 1
    print("privacy scan:", "clean" if not bad else f"{bad} findings")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
