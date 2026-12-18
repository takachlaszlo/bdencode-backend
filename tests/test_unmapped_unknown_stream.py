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
