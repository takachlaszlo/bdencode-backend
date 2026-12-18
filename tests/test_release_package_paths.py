"""Private paths in release text: drive paths of both slashes, more roots, spaces."""

from __future__ import annotations

import pytest

from bdencode.release import sanitize_release_text


def _clean(line: str) -> str:
    return sanitize_release_text(line, payload_filename="Film.mkv").strip()


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Title : C:/Users/taki/My Movies/Film.mkv", "Title : <redacted-path>"),
        ("Title : C:\\Users\\taki\\My Movies\\Film.mkv", "Title : <redacted-path>"),
        ("Comment : /media/nas/My Films/Film.mkv", "Comment : <redacted-path>"),
        ("Comment : /data/encode/x y.mkv", "Comment : <redacted-path>"),
        ("Encoded by : made from /opt/tools/x and more", "Encoded by : made from <redacted-path> and more"),
        ("Note : /root/a and /srv/b", "Note : <redacted-path>"),
    ],
)
def test_private_paths_are_redacted(line: str, expected: str) -> None:
    assert _clean(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "Format : Matroska",
        "Encoding settings : cpuid=1111039 / frame-threads=4 / numa-pools=8 / wpp",
        "Writing library : libebml v1.4.4 + libmatroska v1.7.1",
        "Title : https://example.org/data/film",
        "Duration : 2 h 1 min",
        "Bit rate : 48.0 Mb/s",
        "Title : Movie: The Return",
    ],
)
def test_ordinary_mediainfo_text_is_left_alone(line: str) -> None:
    assert _clean(line) == line
