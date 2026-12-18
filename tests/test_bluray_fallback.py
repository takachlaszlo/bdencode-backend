from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from bdencode.media.bluray import BluRayScanner, ToolCapabilities


def test_bluray_scan_skips_m2ts_fallback_when_playlists_exist(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    disc = storage / "DISC"
    (disc / "BDMV" / "PLAYLIST").mkdir(parents=True)
    (disc / "BDMV" / "STREAM").mkdir(parents=True)
    (disc / "BDMV" / "PLAYLIST" / "00001.mpls").write_bytes(b"MPLS0200")
    (disc / "BDMV" / "STREAM" / "00001.m2ts").write_bytes(b"\x00" * 16)

    scanner = BluRayScanner(
        capabilities=ToolCapabilities(ffprobe="/usr/bin/ffprobe", ffprobe_bluray=True),
        libbluray_provider=lambda _root: {
            "playlists": [{"id": "00001", "duration": 3600.0}]
        },
        source_root=storage,
    )

    with (
        patch.object(scanner, "_ffprobe_playlist", return_value={"streams": []}),
        patch.object(scanner, "_fallback_largest_clip") as fallback,
    ):
        result = scanner.scan(disc)

    fallback.assert_not_called()
    assert [item.playlist_id for item in result.playlists] == ["00001"]
    assert not any("No libbluray playlist backend" in w for w in result.warnings)
