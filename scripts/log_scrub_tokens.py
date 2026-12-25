#!/usr/bin/env python3
"""D1: scrub leaked bot/GitHub tokens out of log files, in place (inode kept).

Rewrites the file through the SAME inode so a process that still holds the
log open with O_APPEND keeps writing to the sanitized file instead of an
unlinked one. Prints how many matches were removed per file.
"""
from __future__ import annotations

import re
import sys

PATTERNS = [
    re.compile(r"bot\d{8,12}:[A-Za-z0-9_-]{30,}"),
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
]


def scrub(path: str) -> int:
    with open(path, "r+", encoding="utf-8", errors="replace") as fh:
        data = fh.read()
        out = data
        hits = 0
        for pat in PATTERNS:
            out, n = pat.subn("[REDACTED]", out)
            hits += n
        if hits:
            fh.seek(0)
            fh.write(out)
            fh.truncate()
    return hits


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(f"{p}: {scrub(p)} redacted")
