from __future__ import annotations

from bdencode.process import classify_media_diagnostics
from bdencode.worker import _strip_unmapped_unknown_stream_lines


def test_strips_probe_noise_for_unmapped_unknown_none_stream() -> None:
    log = """\
[mpegts @ 0x57b0869aa580] PES packet size mismatch
[mpegts @ 0x57b0869aa580] Packet corrupt (stream = 46, dts = 1046220).
[mpegts @ 0x57b0869aa580] probed stream 46 failed
  Stream #0:0[0x1011]: Video: hevc (Main 10), yuv420p10le
  Stream #0:46[0x1fff]: Unknown: none
  Stream #0:0 -> #0:0 (copy)
"""
    cleaned = _strip_unmapped_unknown_stream_lines(log)
    assert "Packet corrupt (stream = 46" not in cleaned
    assert "PES packet size mismatch" not in cleaned
    assert "probed stream 46 failed" not in cleaned
    assert not [
        item
        for item in classify_media_diagnostics(cleaned, context="source")
        if item.requires_review
    ]


def test_preserves_corruption_for_real_or_mapped_streams() -> None:
    log = """\
[mpegts @ 0x57b0869aa580] PES packet size mismatch
[mpegts @ 0x57b0869aa580] Packet corrupt (stream = 0, dts = 12345).
[mpegts @ 0x57b0869aa580] PES packet size mismatch
[mpegts @ 0x57b0869aa580] Packet corrupt (stream = 46, dts = 1046220).
  Stream #0:0[0x1011]: Video: hevc (Main 10), yuv420p10le
  Stream #0:46[0x1fff]: Unknown: none
  Stream #0:0 -> #0:0 (copy)
  Stream #0:46 -> #0:1 (copy)
"""
    cleaned = _strip_unmapped_unknown_stream_lines(log)
    assert cleaned == log


_LATE_LOG = """\
  Stream #0:0[0x1011]: Video: h264 (High), yuv420p
  Stream #0:1[0x1100]: Audio: pcm_bluray (HDMV / 0x564D4448), 48000 Hz, stereo
  Stream #0:0 -> #0:0 (copy)
  Stream #0:1 -> #0:1 (pcm_bluray (native) -> pcm_s24le (native))
[mpegts @ 0x561293406bc0] probed stream 3 failed
[mpegts @ 0x561293406bc0] New (null) stream 0:3 at pos:23016349056 and DTS:5922.75s
"""


def test_a_stream_met_only_while_reading_is_not_source_damage() -> None:
    cleaned = _strip_unmapped_unknown_stream_lines(_LATE_LOG)
    assert "probed stream 3 failed" not in cleaned
    assert not [
        item
        for item in classify_media_diagnostics(cleaned, context="source")
        if item.requires_review
    ]


def test_a_failed_probe_of_a_listed_or_mapped_stream_stays() -> None:
    for log in (
        _LATE_LOG.replace("stream 3 failed", "stream 1 failed").replace("0:3 at", "0:1 at"),
        "[mpegts @ 0x1] probed stream 3 failed\n[mpegts @ 0x1] New (null) stream 0:3 at pos:1 and DTS:1s\n",
        "  Stream #0:0 -> #0:0 (copy)\n[mpegts @ 0x1] probed stream 3 failed\n",
    ):
        assert "probed stream" in _strip_unmapped_unknown_stream_lines(log)
