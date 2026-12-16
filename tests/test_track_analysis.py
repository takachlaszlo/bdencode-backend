"""Selection-time track analysis: commands, PGS event counts, suggestions."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest

from bdencode.media.inference import SampleWindow
from bdencode.media.track_analysis import (
    EVENT_MIN_BYTES,
    StreamRef,
    analyse_playlist,
    classify_subtitles,
    count_events,
    parse_stream_indexes,
    playlists_to_analyse,
    window_extract_command,
)


def test_stream_indexes_take_the_first_stream_of_each_pid() -> None:
    document = {
        "streams": [
            {"index": 0, "id": "0x1011", "codec_type": "video"},
            {"index": 1, "id": "0x1100", "codec_type": "audio"},
            {"index": 2, "id": "0x1102", "codec_type": "audio"},  # TrueHD
            {"index": 3, "id": "0x1102", "codec_type": "audio"},  # its AC-3 core
            {"index": 4, "id": "0x1200", "codec_type": "subtitle"},
        ]
    }
    assert parse_stream_indexes(json.dumps(document)) == {0x1011: 0, 0x1100: 1, 0x1102: 2, 0x1200: 4}


def test_one_disc_read_per_window_writes_wavs_and_subtitle_matroska(tmp_path: Path) -> None:
    command = window_extract_command(
        Path("/discs/Film"),
        16,
        SampleWindow(1200.0, 30.0),
        [StreamRef("audio:4352", 4352, 1)],
        [StreamRef("subtitle:4608", 4608, 4)],
        tmp_path,
    )
    assert command.count("-i") == 1
    assert command[command.index("-playlist") + 1] == "16"
    assert command[command.index("-ss") + 1] == "1200.000"
    assert command[command.index("-i") + 1] == "bluray:/discs/Film"
    audio = command.index(str(tmp_path / "audio-4352.wav"))
    assert command[audio - 11:audio] == ["-map", "0:1", "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le"]
    subtitle = command.index(str(tmp_path / "subtitle-4608.mks"))
    assert command[subtitle - 6:subtitle] == ["-map", "0:4", "-c", "copy", "-f", "matroska"]


def test_events_are_the_large_packets() -> None:
    sizes = "\n".join(["20", str(EVENT_MIN_BYTES), "31000", "18", "9000", "bad", ""])
    assert count_events(sizes) == 3


def test_rates_decide_full_and_forced() -> None:
    result = classify_subtitles(
        {"subtitle:1": 30, "subtitle:2": 0, "subtitle:3": 6},
        180.0,
        {"subtitle:1": "eng", "subtitle:2": "hun", "subtitle:3": "spa"},
    )
    assert result["subtitle:1"]["suggested_kind"] == "full"
    assert result["subtitle:1"]["confidence"] == "high"
    assert result["subtitle:1"]["events_per_minute"] == 10.0
    assert result["subtitle:2"]["suggested_kind"] == "forced"
    assert result["subtitle:2"]["confidence"] == "high"
    # 2/min: neither clearly full nor clearly forced.
    assert result["subtitle:3"]["suggested_kind"] is None
    assert result["subtitle:3"]["confidence"] == "low"


def test_the_rarer_of_two_same_language_subtitles_is_forced() -> None:
    result = classify_subtitles(
        {"subtitle:1": 36, "subtitle:2": 7},
        180.0,
        {"subtitle:1": "eng", "subtitle:2": "eng"},
    )
    # 2.3/min alone would be unclear; next to a 12/min English stream it is forced.
    assert result["subtitle:1"]["suggested_kind"] == "full"
    assert result["subtitle:2"]["suggested_kind"] == "forced"
    assert result["subtitle:2"]["confidence"] == "medium"


def test_only_recommended_playlists_with_distinct_tracks_are_analysed() -> None:
    def playlist(playlist_id: str, recommended: bool, streams: list[str]) -> dict[str, Any]:
        return {
            "playlist_id": playlist_id,
            "recommended": recommended,
            "streams": [{"id": sid, "kind": sid.split(":")[0]} for sid in streams],
        }

    chosen = playlists_to_analyse(
        [
            playlist("00001", True, ["audio:4352", "subtitle:4608"]),
            playlist("00002", False, ["audio:4352"]),
            playlist("00003", True, ["audio:4352", "subtitle:4608"]),  # same tracks: skip
            playlist("00004", True, ["audio:4353"]),
            playlist("00005", True, ["audio:4354"]),
            playlist("00006", True, ["audio:4355"]),
        ]
    )
    assert [item["playlist_id"] for item in chosen] == ["00001", "00004", "00005"]


def _write_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 1600)


def test_a_playlist_is_read_once_per_window_and_every_stream_is_reported(tmp_path: Path) -> None:
    playlist = {
        "playlist_id": "00016",
        "duration_seconds": 6900.0,
        "streams": [
            {"id": "video:4113", "kind": "video", "pid": 4113},
            {"id": "audio:4352", "kind": "audio", "pid": 4352, "language": {"iso639_2t": "eng"}},
            {"id": "audio:4354:truehd", "kind": "audio", "pid": 4354, "language": {"iso639_2t": "hun"}},
            {"id": "audio:4354:ac3", "kind": "audio", "pid": 4354, "language": {"iso639_2t": "hun"}},
            {"id": "subtitle:4608", "kind": "subtitle", "pid": 4608, "language": {"iso639_2t": "eng"}},
            {"id": "subtitle:4609", "kind": "subtitle", "pid": 4609, "language": {"iso639_2t": "eng"}},
        ],
    }
    reads: list[list[str]] = []

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffprobe" and "-playlist" in argv:
            return json.dumps({"streams": [
                {"index": 0, "id": "0x1011"}, {"index": 1, "id": "0x1100"},
                {"index": 2, "id": "0x1102"}, {"index": 3, "id": "0x1102"},
                {"index": 4, "id": "0x1200"}, {"index": 5, "id": "0x1201"},
            ]})
        if argv[0] == "ffmpeg":
            reads.append(argv)
            for item in argv:
                if item.endswith(".wav"):
                    _write_wav(Path(item))
                elif item.endswith(".mks"):
                    Path(item).write_bytes(b"mks")
            return ""
        # Packet sizes: 4608 is a full subtitle, 4609 shows one caption.
        if argv[-1].endswith("subtitle-4608.mks"):
            return "\n".join(["9000", "20"] * 5)
        if argv[-1].endswith("subtitle-4609.mks") and "window-03" in argv[-1]:
            return "9000\n20"
        return "20"

    detected: list[int] = []

    def detect(samples: Any) -> dict[str, Any]:
        detected.append(len(samples))
        return {"iso639_2t": "eng", "confidence": 0.95, "needs_review": False, "reason": "consensus"}

    result = analyse_playlist(Path("/discs/Film"), playlist, tmp_path, run=run, detect_language=detect)

    assert len(reads) == 6  # one disc read per window, all streams at once
    assert detected == [6, 6]  # one detection per PID, six samples each
    assert result["audio"]["audio:4354:ac3"] == result["audio"]["audio:4354:truehd"]
    assert result["audio"]["audio:4352"]["status"] == "detected"
    assert result["subtitles"]["subtitle:4608"]["events"] == 30
    assert result["subtitles"]["subtitle:4608"]["suggested_kind"] == "full"
    assert result["subtitles"]["subtitle:4609"]["events"] == 1
    assert result["subtitles"]["subtitle:4609"]["suggested_kind"] == "forced"


def test_without_speech_detection_audio_is_reported_unavailable(tmp_path: Path) -> None:
    playlist = {
        "playlist_id": "1",
        "duration_seconds": 600.0,
        "streams": [{"id": "audio:4352", "kind": "audio", "pid": 4352}],
    }

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffprobe":
            return json.dumps({"streams": [{"index": 1, "id": "0x1100"}]})
        return ""

    result = analyse_playlist(Path("/d"), playlist, tmp_path, run=run, detect_language=None)
    assert result["audio"] == {"audio:4352": {"status": "unavailable"}}
    assert result["subtitles"] == {}


def test_an_unreadable_window_or_subtitle_file_is_skipped_not_fatal(tmp_path: Path) -> None:
    """3.9 failed a whole disc (The Florist) on one cut subtitle window."""

    playlist = {
        "playlist_id": "00002",
        "duration_seconds": 6000.0,
        "streams": [
            {"id": "audio:4352", "kind": "audio", "pid": 4352},
            {"id": "subtitle:4608", "kind": "subtitle", "pid": 4608},
        ],
    }

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffprobe" and "-playlist" in argv:
            return json.dumps({"streams": [{"index": 1, "id": "0x1100"}, {"index": 4, "id": "0x1200"}]})
        if argv[0] == "ffmpeg":
            if "window-02" in str(cwd):
                raise RuntimeError("Residual encoded channels are present without core")
            for item in argv:
                if item.endswith(".wav"):
                    _write_wav(Path(item))
                elif item.endswith(".mks"):
                    Path(item).write_bytes(b"mks")
            return ""
        if "window-03" in str(cwd):
            raise RuntimeError("End of file")
        return "9000\n20"

    result = analyse_playlist(Path("/discs/Film"), playlist, tmp_path, run=run, detect_language=None)

    assert {"window": 2, "reason": "RuntimeError"} in result["skipped"]
    assert {"window": 3, "stream_id": "subtitle:4608", "reason": "unreadable_subtitle_window"} in result["skipped"]
    assert result["subtitles"]["subtitle:4608"]["events"] == 4  # windows 1, 4, 5, 6


def test_a_remux_file_is_read_by_stream_index(tmp_path: Path) -> None:
    source = tmp_path / "Film.mkv"
    source.write_bytes(b"mkv")
    playlist = {
        "playlist_id": "00001",
        "duration_seconds": 5400.0,
        "streams": [
            {"id": "video:0", "kind": "video", "index": 0, "codec": "hevc"},
            {"id": "audio:1", "kind": "audio", "index": 1, "codec": "truehd"},
            {"id": "subtitle:3", "kind": "subtitle", "index": 3, "codec": "subrip"},
        ],
    }
    reads: list[list[str]] = []

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffmpeg" and "-f" in argv and argv[argv.index("-f") + 1] == "srt":
            return "1\n00:00:01,000 --> 00:00:02,000\nWhat are you doing here? I don't know.\n\n2\n00:00:03,000 --> 00:00:04,000\nCome on, we have to go now. Thank you, it's okay.\n"
        if argv[0] == "ffmpeg":
            reads.append(argv)
            for item in argv:
                if item.endswith(".wav"):
                    _write_wav(Path(item))
                elif item.endswith(".mks"):
                    Path(item).write_bytes(b"mks")
            return ""
        return "9000\n20"

    result = analyse_playlist(source, playlist, tmp_path / "work", run=run, detect_language=None)

    assert all("-playlist" not in argv and not any(str(a).startswith("bluray:") for a in argv) for argv in reads)
    script = tmp_path / "work" / "window-01" / "window.ffconcat"
    assert reads[0][reads[0].index("-i") + 1] == str(script)
    assert f"file 'file:{source.as_posix()}'" in script.read_text(encoding="utf-8")
    assert ["-map", "0:1"] == reads[0][reads[0].index(str(tmp_path / "work" / "window-01" / "audio-1.wav")) - 11:][:2]
    language = result["subtitles"]["subtitle:3"]["language"]
    assert language["status"] == "detected" and language["iso639_2t"] == "eng" and language["method"] == "text"


def test_pgs_captions_are_read_with_ocr(tmp_path: Path, monkeypatch) -> None:
    import bdencode.media.track_analysis as module
    from test_subtitle_language import caption_sup

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/" + name)
    playlist = {
        "playlist_id": "00002",
        "duration_seconds": 6000.0,
        "streams": [{"id": "subtitle:4608", "kind": "subtitle", "pid": 4608, "codec": "hdmv_pgs_subtitle"}],
    }
    ocr_calls: list[list[str]] = []

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffprobe" and "-playlist" in argv:
            return json.dumps({"streams": [{"index": 4, "id": "0x1200"}]})
        if argv[0] == "ffmpeg" and argv[-2] == "sup":
            Path(argv[-1]).write_bytes(caption_sup())
            return ""
        if argv[0] == "ffmpeg":
            for item in argv:
                if item.endswith(".mks"):
                    Path(item).write_bytes(b"mks")
            return ""
        if argv[0] == "tesseract":
            ocr_calls.append(argv)
            return "Wirklich? Ja. Danke. Und danke. Fick dich, leck mich."
        return "9000\n20"

    result = analyse_playlist(Path("/discs/Film"), playlist, tmp_path, run=run, detect_language=None)

    language = result["subtitles"]["subtitle:4608"]["language"]
    assert language["method"] == "ocr" and language["status"] == "detected" and language["iso639_2t"] == "deu"
    assert 1 <= len(ocr_calls) <= 12 and all(call[1].endswith(".pgm") for call in ocr_calls)


def test_without_tesseract_pgs_language_is_unavailable(tmp_path: Path, monkeypatch) -> None:
    import bdencode.media.track_analysis as module

    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    playlist = {
        "playlist_id": "00002",
        "duration_seconds": 6000.0,
        "streams": [{"id": "subtitle:4608", "kind": "subtitle", "pid": 4608, "codec": "hdmv_pgs_subtitle"}],
    }

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffprobe" and "-playlist" in argv:
            return json.dumps({"streams": [{"index": 4, "id": "0x1200"}]})
        return "9000\n20"

    result = analyse_playlist(Path("/discs/Film"), playlist, tmp_path, run=run, detect_language=None)
    assert result["subtitles"]["subtitle:4608"]["language"] == {"status": "unavailable", "reason": "tesseract_missing", "method": "ocr"}


def test_text_subtitle_packets_are_captions_whatever_their_size() -> None:
    """SubRip captions are tiny packets; the PGS size rule called them forced."""

    from bdencode.media.track_analysis import event_min_bytes

    sizes = "\n".join(["38", "52", "61", "0"])
    assert count_events(sizes, event_min_bytes("subrip")) == 3
    assert count_events(sizes, event_min_bytes("hdmv_pgs_subtitle")) == 0


# The Experts (1989), playlist 00004: an 11 s opening clip, then the feature
# clip whose timestamps start at 600 s again.
_EXPERTS_SEGMENTS = [
    {"angle": 1, "clip_id": "00010", "in_time_seconds": 600.0, "out_time_seconds": 611.011, "relative_start_seconds": 0.0},
    {"angle": 1, "clip_id": "00004", "in_time_seconds": 600.0, "out_time_seconds": 6201.095489, "relative_start_seconds": 11.011},
    {"angle": 1, "clip_id": "00000", "in_time_seconds": 600.0, "out_time_seconds": 601.001, "relative_start_seconds": 5612.106489},
]


def _disc_with_clips(tmp_path: Path, *clip_ids: str) -> Path:
    stream = tmp_path / "disc" / "BDMV" / "STREAM"
    stream.mkdir(parents=True)
    for clip_id in clip_ids:
        (stream / f"{clip_id}.m2ts").write_bytes(b"")
    return tmp_path / "disc"


def test_a_window_is_placed_on_its_clip_s_own_clock(tmp_path: Path) -> None:
    from bdencode.media.track_analysis import clip_window

    disc = _disc_with_clips(tmp_path, "00010", "00004", "00000")
    window = clip_window(disc, _EXPERTS_SEGMENTS, SampleWindow(1386.051, 30.0))
    assert window is not None
    assert window.clip == disc / "BDMV" / "STREAM" / "00004.m2ts"
    assert abs(window.seek_pts_seconds - (600.0 + 1386.051 - 11.011)) < 1e-9
    assert window.duration_seconds == 30.0

    opening = clip_window(disc, _EXPERTS_SEGMENTS, SampleWindow(5.0, 30.0))
    assert opening is not None and opening.clip.name == "00010.m2ts"
    assert abs(opening.duration_seconds - 6.011) < 1e-9  # cut at the clip's end

    assert clip_window(_disc_with_clips(tmp_path / "x"), _EXPERTS_SEGMENTS, SampleWindow(1386.0)) is None
    other_angle = [dict(segment, angle=2) for segment in _EXPERTS_SEGMENTS]
    assert clip_window(disc, other_angle, SampleWindow(1386.0)) is None


def test_a_disc_window_is_read_from_its_clip_by_the_clip_s_stream_indexes(
    tmp_path: Path, monkeypatch
) -> None:
    import bdencode.media.track_analysis as module

    disc =_disc_with_clips(tmp_path, "00010", "00004", "00000")
    playlist = {
        "playlist_id": "00004",
        "duration_seconds": 5613.107489,
        "segments": _EXPERTS_SEGMENTS,
        "streams": [
            {"id": "audio:4352", "kind": "audio", "pid": 4352, "codec": "dts"},
            {"id": "subtitle:4608", "kind": "subtitle", "pid": 4608, "codec": "hdmv_pgs_subtitle"},
        ],
    }
    reads: list[list[str]] = []
    clip_probes: list[str] = []

    def run(argv: list[str], cwd: Path) -> str:
        if argv[0] == "ffprobe" and "-playlist" in argv:
            return json.dumps({"streams": [{"index": 1, "id": "0x1100"}, {"index": 2, "id": "0x1200"}]})
        if argv[0] == "ffprobe" and argv[-1].endswith(".m2ts"):
            clip_probes.append(argv[-1])
            # The clip lists its streams in another order than the playlist.
            return json.dumps({"streams": [{"index": 3, "id": "0x1100"}, {"index": 5, "id": "0x1200"}]})
        if argv[0] == "ffmpeg" and any(item.endswith(".wav") for item in argv):
            reads.append(argv)
            for item in argv:
                if item.endswith(".wav"):
                    _write_wav(Path(item))
                elif item.endswith(".mks"):
                    Path(item).write_bytes(b"mks")
            return ""
        return "9000\n20"

    # Where tesseract is installed (the servers), PGS caption OCR adds its own
    # ffmpeg calls; 4.1.5's server install failed on counting those as reads.
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    analyse_playlist(disc, playlist, tmp_path / "work", run=run, detect_language=None)

    assert len(reads) == 6
    assert clip_probes == [str(disc / "BDMV" / "STREAM" / "00004.m2ts")]  # probed once
    for argv in reads:
        assert "-playlist" not in argv
        script = Path(argv[argv.index("-i") + 1]).read_text(encoding="utf-8").splitlines()
        assert script[1].endswith("00004.m2ts'")
        inpoint, outpoint = (float(line.split()[1]) for line in script[2:4])
        # The clip's own clock, and an end for the whole read: a forced
        # subtitle without a later packet must not read on to the end.
        assert inpoint >= 600.0
        assert outpoint == pytest.approx(inpoint + 32.0)
        assert "0:3" in argv and "0:5" in argv


def test_a_playlist_read_probes_long_enough_for_a_silent_opening_clip() -> None:
    command = window_extract_command(
        Path("/discs/Film"), 4, SampleWindow(1386.0), [StreamRef("audio:4352", 4352, 1)], [], Path("/w")
    )
    assert command.index("-analyzeduration") < command.index("-playlist")


def test_the_window_script_quotes_the_path() -> None:
    from bdencode.media.track_analysis import ClipWindow, window_script

    script = window_script(ClipWindow(Path("/discs/It's Film/00001.m2ts"), 1074.063, 30.0))
    assert script == (
        "ffconcat version 1.0\n"
        "file 'file:/discs/It'\\''s Film/00001.m2ts'\n"
        "inpoint 1074.063\n"
        "outpoint 1106.063\n"
    )


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_a_rare_subtitle_does_not_read_the_file_to_its_end(tmp_path: Path) -> None:
    """The window of a file whose subtitle has one caption, long after it."""

    from bdencode.media.track_analysis import (
        WINDOW_SCRIPT_NAME,
        ClipWindow,
        clip_window_extract_command,
        window_script,
    )

    captions = tmp_path / "forced.srt"
    captions.write_text("1\n00:09:50,000 --> 00:09:52,000\nForced\n", encoding="utf-8")
    film = tmp_path / "It's a film.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
         "-i", str(captions), "-map", "0:a", "-map", "1:s", "-t", "600",
         "-c:a", "pcm_s16le", "-c:s", "srt", str(film)],
        check=True, stdin=subprocess.DEVNULL,
    )
    out = tmp_path / "window-01"
    out.mkdir()
    window = ClipWindow(film, 60.0, 30.0)
    (out / WINDOW_SCRIPT_NAME).write_text(window_script(window), encoding="utf-8")
    command = clip_window_extract_command(
        window, [StreamRef("audio:0", 0, 0)], [StreamRef("subtitle:1", 1, 1)], out
    )
    result = subprocess.run(
        [*command[:4], "debug", *command[5:]], check=True, capture_output=True, text=True,
        errors="replace", stdin=subprocess.DEVNULL,
    )
    with wave.open(str(out / "audio-0.wav"), "rb") as handle:
        seconds = handle.getnframes() / handle.getframerate()
    assert seconds == pytest.approx(30.0, abs=0.5)
    read = [int(count) for count in re.findall(r"(\d+) bytes read", result.stderr)]
    assert read and max(read) < film.stat().st_size / 4
