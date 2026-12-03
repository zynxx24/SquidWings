"""The checkout stays under 15 GB: the owner's limit for the move to a Rust harness (2026-12-03).

Counts what the folder really takes on disk, like ``du``: allocated blocks, each hard-linked file once
(a virtualenv made by uv shares files with its cache), symlinks not followed (runtime data lives in
~/.local/share/squidwings, outside the checkout). Fails at the limit and warns from WARN_GB, naming the
biggest folders and how to empty the build folders.

    python scripts/disk_budget.py            # used by scripts/check_all.sh
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GB = 1024 ** 3
LIMIT_GB = 15.0
WARN_GB = 12.0
CLEANUP = ("cd rust && cargo clean", "cd addons/wifi/rust && cargo clean")


def _used(st: os.stat_result) -> int:
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def folder_size(path: Path, seen: set[tuple[int, int]] | None = None) -> int:
    """Bytes the folder takes on disk; files already in `seen` (dev, inode) are not counted again."""
    seen = set() if seen is None else seen
    total = 0
    for folder, dirs, files in os.walk(path, followlinks=False):
        for name in (*files, *dirs):
            try:
                st = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += _used(st)
    return total


def verdict(size: int) -> tuple[bool, str]:
    """(within the limit, a line saying so)."""
    gb = size / GB
    if gb >= LIMIT_GB:
        return False, f"Proyek memakai {gb:.1f} GB, melewati batas {LIMIT_GB:.0f} GB."
    if gb >= WARN_GB:
        return True, f"Proyek memakai {gb:.1f} GB, mendekati batas {LIMIT_GB:.0f} GB."
    return True, f"Proyek memakai {gb:.1f} GB dari batas {LIMIT_GB:.0f} GB."


def main() -> int:
    seen: set[tuple[int, int]] = set()
    parts = sorted(((folder_size(child, seen) if child.is_dir() and not child.is_symlink() else _used(child.lstat()), child.name)
                    for child in ROOT.iterdir()), reverse=True)
    size = sum(bytes_ for bytes_, _ in parts)
    ok, line = verdict(size)
    print(line)
    print("Terbesar: " + ", ".join(f"{name} {bytes_ / GB:.2f} GB" for bytes_, name in parts[:5]))
    if size / GB >= WARN_GB:
        print("Folder build Rust bisa dikosongkan: " + "; ".join(CLEANUP))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
