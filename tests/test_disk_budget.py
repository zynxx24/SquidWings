"""scripts/disk_budget.py: the checkout stays under 15 GB, counted like du."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("disk_budget", Path(__file__).resolve().parents[1] / "scripts" / "disk_budget.py")
assert _SPEC is not None and _SPEC.loader is not None
disk_budget = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(disk_budget)


def test_verdict_limits() -> None:
    gb = disk_budget.GB
    assert disk_budget.verdict(int(4.8 * gb)) == (True, "Proyek memakai 4.8 GB dari batas 15 GB.")
    assert disk_budget.verdict(13 * gb)[0] and "mendekati" in disk_budget.verdict(13 * gb)[1]
    assert disk_budget.verdict(15 * gb) == (False, "Proyek memakai 15.0 GB, melewati batas 15 GB.")


@pytest.mark.skipif(os.name != "posix", reason="hard links and symlinks as on Linux and macOS")
def test_hard_links_once_symlinks_not_followed(tmp_path: Path) -> None:
    inside = tmp_path / "proj"
    inside.mkdir()
    (inside / "a.bin").write_bytes(b"x" * 100_000)
    os.link(inside / "a.bin", inside / "b.bin")
    outside = tmp_path / "data"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"y" * 1_000_000)
    (inside / "data").symlink_to(outside)
    size = disk_budget.folder_size(inside)
    assert 100_000 <= size < 200_000
