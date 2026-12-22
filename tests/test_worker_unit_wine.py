"""A remux runs eac3to under Wine inside the worker's sandbox."""

from __future__ import annotations

from pathlib import Path

UNIT = Path(__file__).resolve().parents[1] / "deploy" / "systemd" / "bdencode-worker.service.in"


def test_the_worker_hides_the_read_only_run_user_folder_from_wine() -> None:
    lines = UNIT.read_text(encoding="utf-8").splitlines()
    assert "ProtectHome=read-only" in lines
    assert "InaccessiblePaths=-/run/user" in lines
