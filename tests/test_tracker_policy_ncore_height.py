"""nCore's 1080p and 2160p rules follow the picture, not the encoder."""

from __future__ import annotations

from bdencode.media.bluray import MediaStream, PlaylistCandidate, StreamKind, TrackRole, VideoCodec, VideoProperties
from bdencode.media.planner import TrackSelection
from bdencode.tracker_policy import TrackerProfile, tracker_findings


def _playlist(height: int) -> PlaylistCandidate:
    return PlaylistCandidate(
        "00900",
        6000.0,
        streams=(
            MediaStream(
                "video", 0, None, StreamKind.VIDEO, "hevc",
                video=VideoProperties(codec=VideoCodec.HEVC, width=height * 16 // 9, height=height),
            ),
            MediaStream("en-truehd", 0, None, StreamKind.AUDIO, "truehd", channels=6, roles=(TrackRole.MAIN,)),
            MediaStream("en-ac3", 0, None, StreamKind.AUDIO, "ac3", channels=6, roles=(TrackRole.MAIN,)),
        ),
    )


def _codes(height: int, encoder: str) -> list[str]:
    tracks = [
        TrackSelection("en-truehd", "copy", language="eng", order=1),
        TrackSelection("en-ac3", "copy", language="eng", order=2),
    ]
    return [
        item.code
        for item in tracker_findings(TrackerProfile.NCORE, encoder=encoder, playlist=_playlist(height), tracks=tracks)
    ]


def test_a_1080p_x265_encode_follows_the_1080p_audio_rules() -> None:
    assert "ncore_audio_format" in _codes(1080, "x265")


def test_a_2160p_x265_encode_may_keep_truehd() -> None:
    assert "ncore_audio_format" not in _codes(2160, "x265")
