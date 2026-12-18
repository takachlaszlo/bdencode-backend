"""A file name reaches an FFmpeg filter option exactly as it is."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bdencode.ffmpeg_filter import filter_option_value


def _av_get_token(text: str, terms: str) -> tuple[str, str]:
    """FFmpeg's av_get_token(): ``\\`` escapes, ``'…'`` quotes, ends at a term."""

    out: list[str] = []
    index = 0
    while index < len(text) and text[index] in " \n\t\r":
        index += 1
    end = 0
    while index < len(text) and text[index] not in terms:
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            out.append(text[index + 1])
            index += 2
            end = len(out)
        elif char == "'":
            index += 1
            while index < len(text) and text[index] != "'":
                out.append(text[index])
                index += 1
            index += 1
            end = len(out)
        else:
            out.append(char)
            index += 1
            if char not in " \n\t\r":
                end = len(out)
    return "".join(out[:end]), text[index:]


def _parsed_option(graph_argument: str) -> str:
    # Graph level: the filter's arguments end at [ ] , ;
    arguments, rest = _av_get_token(graph_argument, "[],;")
    assert rest == ""
    # Option level: one value ends at ':'.
    value, rest = _av_get_token(arguments, ":")
    assert rest == ""
    return value


@pytest.mark.parametrize(
    "name",
    [
        "/jobs/1/plain.ssim.log",
        "/jobs/1/a'b.log",
        "/jobs/1/a, b: c.log",
        "/jobs/1/x'];movie=/etc/passwd[y.log",
        "/jobs/1/back\\slash\\'quote.log",
        "/jobs/1/trailing space ",
    ],
)
def test_a_value_survives_both_unescaping_levels(name: str) -> None:
    assert _parsed_option(filter_option_value(name)) == name


def test_an_ordinary_path_stays_as_it_is() -> None:
    assert filter_option_value(Path("/home/encode/jobs/7/x.ssim.log")) == "/home/encode/jobs/7/x.ssim.log"
    assert filter_option_value("/a:b") == "'/a\\:b'"
    assert filter_option_value("/a'b") == "'/a\\'\\''b'"


@pytest.mark.skipif(sys.platform != "linux" or shutil.which("ffmpeg") is None, reason="needs FFmpeg on Linux")
def test_ffmpeg_writes_the_stats_file_under_its_exact_name(tmp_path: Path) -> None:
    names = ["a'b, c:d [e];f\\g.log", "x'];nullsrc[y.log", "end space .log"]
    for name in names:
        target = tmp_path / name
        source = "testsrc=s=64x64:d=0.2"
        completed = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-nostdin", "-v", "error",
                "-f", "lavfi", "-i", source, "-f", "lavfi", "-i", source,
                "-filter_complex", f"[0:v][1:v]ssim=stats_file={filter_option_value(target)}",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr[-400:]
        assert target.is_file()
    assert sorted(item.name for item in tmp_path.iterdir()) == sorted(names)


@pytest.mark.parametrize(
    "path",
    ["/home/encode/jobs/7/x.ssim.log", "C:/Users/x/AppData/Local/Temp/a b/x.ssim.log", "/j/a'b, c:d [e];f.log"],
)
def test_the_value_reads_back_unchanged(path: str) -> None:
    from bdencode.ffmpeg_filter import parse_filter_option_value

    assert parse_filter_option_value(filter_option_value(path)) == path


def test_a_windows_path_uses_forward_slashes() -> None:
    from pathlib import PureWindowsPath

    value = filter_option_value(PureWindowsPath(r"C:\Temp\x.ssim.log"))
    assert "\\\\" not in value and "C\\:/Temp/x.ssim.log" in value
