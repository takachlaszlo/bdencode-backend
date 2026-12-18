"""The file order of a folder torrent is the same on every system."""

from __future__ import annotations

from pathlib import Path

from bdencode.torrent_file import bdecode, build_torrent


def test_files_are_ordered_by_their_relative_parts(tmp_path: Path) -> None:
    folder = tmp_path / "Movie"
    for relative in ("a b/x.mkv", "a/x.mkv", "B.mkv", "a.mkv"):
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())

    built = build_torrent(folder, source="nCore", announce="https://ncore.pro/announce")

    paths = [[part.decode() for part in item[b"path"]] for item in bdecode(built.data)[b"info"][b"files"]]
    # Plain string order of the parts: upper case first, "a" before "a b" before "a.mkv".
    assert paths == [["B.mkv"], ["a", "x.mkv"], ["a b", "x.mkv"], ["a.mkv"]]
