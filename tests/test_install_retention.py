"""install.sh keeps the current release and two rollback targets, nothing more."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("bash") is None, reason="runs the installer's bash"
)


def _function() -> str:
    text = (ROOT / "install/install.sh").read_text(encoding="utf-8")
    start = text.index("prune_releases() {")
    return text[start : text.index("\n}\n", start) + 3]


def _prune(parent: Path, current: Path) -> None:
    script = _function() + f'prune_releases "{parent}" "{current}" 0\n'
    subprocess.run(["bash", "-c", script], check=True)


def test_old_releases_go_and_the_current_and_two_previous_stay(tmp_path: Path) -> None:
    parent = tmp_path / "releases"
    names = [f"202612{day:02d}T120000Z-{day}" for day in range(1, 7)]
    for name in names:
        (parent / name).mkdir(parents=True)
    current = tmp_path / "current"
    current.symlink_to(parent / names[2])  # an older one is current: a rollback happened
    (parent / "not-a-release").mkdir()

    _prune(parent, current)

    assert sorted(path.name for path in parent.iterdir()) == sorted(
        [names[2], names[5], names[4], "not-a-release"]
    )


def test_a_borrowed_vmaf_build_is_kept(tmp_path: Path) -> None:
    parent = tmp_path / "tools"
    names = [f"202612{day:02d}T120000Z-{day}" for day in range(1, 6)]
    for name in names:
        (parent / name).mkdir(parents=True)
    (parent / names[0] / "vmaf").mkdir()
    (parent / names[4] / "vmaf").symlink_to(parent / names[0] / "vmaf")
    current = tmp_path / "current"
    current.symlink_to(parent / names[4])

    _prune(parent, current)

    assert sorted(path.name for path in parent.iterdir()) == [names[0], *names[2:]]
