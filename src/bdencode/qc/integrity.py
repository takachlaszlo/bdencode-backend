"""Source decode and encoded-video integrity quality-control primitives.

The packet-size probe deliberately measures elementary packet payload bytes
instead of container file sizes.  That keeps the source/encode comparison
stable across Matroska metadata, attachments, indexes, and muxer versions.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from array import array
from dataclasses import asdict, dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator, Literal, Mapping, Sequence

from .probe_rows import is_row_list, load_probe


DEFAULT_MINIMUM_SAVINGS_RATIO = Decimal("0.001")
DEFAULT_VIDEO_COMPLETENESS_TOLERANCE_FRAMES = 2
DEFAULT_VIDEO_CADENCE_TOLERANCE_MS = Decimal("1")
_STREAM_HASH_RE = re.compile(
    r"^\s*\d+\s*,\s*([vas])\s*,\s*SHA256=([0-9a-fA-F]{64})\s*$"
)


@dataclass(frozen=True, slots=True)
class VideoPacketSummary:
    """Exact aggregate of the selected video's compressed packet payloads."""

    packet_count: int
    total_bytes: int
    smallest_packet_bytes: int
    largest_packet_bytes: int

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class PacketTimelineEntry:
    """One packet's normalized millisecond timing and payload size."""

    pts_ms: int | None
    dts_ms: int | None
    duration_ms: int | None
    size_bytes: int


_ABSENT_MS = -(2**31)


class PacketTimelineEntries(Sequence[PacketTimelineEntry]):
    """The entries of a timeline, 16 bytes each; an entry object is made on access."""

    __slots__ = ("_pts", "_dts", "_durations", "_sizes")

    def __init__(
        self, pts: array[int], dts: array[int], durations: array[int], sizes: array[int]
    ) -> None:
        self._pts = pts
        self._dts = dts
        self._durations = durations
        self._sizes = sizes

    @staticmethod
    def _entry(pts: int, dts: int, duration: int, size: int) -> PacketTimelineEntry:
        return PacketTimelineEntry(
            pts_ms=None if pts == _ABSENT_MS else pts,
            dts_ms=None if dts == _ABSENT_MS else dts,
            duration_ms=None if duration == _ABSENT_MS else duration,
            size_bytes=size,
        )

    def __len__(self) -> int:
        return len(self._sizes)

    def __iter__(self) -> Iterator[PacketTimelineEntry]:
        return map(self._entry, self._pts, self._dts, self._durations, self._sizes)

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return tuple(self[item] for item in range(*index.indices(len(self))))
        return self._entry(
            self._pts[index], self._dts[index], self._durations[index], self._sizes[index]
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(
            left == right for left, right in zip(self, other, strict=True)
        )

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class PacketTimelineFingerprint:
    """Canonical packet-timeline evidence with uniform start offset removed."""

    entries: Sequence[PacketTimelineEntry]
    canonical_sha256: str
    presentation_span_ms: int | None

    @property
    def packet_count(self) -> int:
        return len(self.entries)

    @property
    def missing_pts_count(self) -> int:
        return sum(entry.pts_ms is None for entry in self.entries)

    @property
    def missing_dts_count(self) -> int:
        return sum(entry.dts_ms is None for entry in self.entries)

    @property
    def missing_duration_count(self) -> int:
        return sum(entry.duration_ms is None for entry in self.entries)

    def to_dict(self) -> dict[str, Any]:
        return {
            "packet_count": self.packet_count,
            "canonical_sha256": self.canonical_sha256,
            "presentation_span_ms": self.presentation_span_ms,
            "missing_pts_count": self.missing_pts_count,
            "missing_dts_count": self.missing_dts_count,
            "missing_duration_count": self.missing_duration_count,
        }


@dataclass(frozen=True, slots=True)
class PacketTimelineVerdict:
    """Tolerance-aware sidecar/final packet timeline comparison."""

    packet_count_matches: bool
    mismatch_count: int
    first_mismatch_indexes: tuple[int, ...]
    tolerance_ms: int
    passed: bool
    timestamp_tolerance_ms: int = 1

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["first_mismatch_indexes"] = list(self.first_mismatch_indexes)
        return value


@dataclass(frozen=True, slots=True)
class VideoCadenceVerdict:
    """CFR grid validation for every final video packet PTS/duration."""

    reference_frame_count: int
    packet_count: int
    fps_numerator: int
    fps_denominator: int
    tolerance_ms: Decimal
    maximum_pts_error_ms: Decimal | None
    maximum_duration_error_ms: Decimal | None
    packet_count_matches: bool
    all_pts_present: bool
    all_durations_present: bool
    pts_are_unique: bool
    passed: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for name in (
            "tolerance_ms",
            "maximum_pts_error_ms",
            "maximum_duration_error_ms",
        ):
            item = value[name]
            value[name] = str(item) if item is not None else None
        value["reasons"] = list(self.reasons)
        return value


@dataclass(frozen=True, slots=True)
class VideoEfficiencyVerdict:
    """Result of the elementary-stream size policy for a lossy encode."""

    source_bytes: int
    encoded_bytes: int
    encoded_is_lossy: bool
    check_applied: bool
    passed: bool
    saved_bytes: int
    encoded_to_source_ratio: Decimal
    minimum_savings_ratio: Decimal
    required_savings_bytes: int
    maximum_encoded_bytes: int | None
    reason: str | None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["encoded_to_source_ratio"] = str(self.encoded_to_source_ratio)
        value["minimum_savings_ratio"] = str(self.minimum_savings_ratio)
        return value


@dataclass(frozen=True, slots=True)
class VideoCompletenessVerdict:
    """Frame-count and duration verdict for a completed Matroska video track."""

    reference_frame_count: int
    encoded_packet_count: int
    fps_numerator: int
    fps_denominator: int
    tolerance_frames: int
    frame_duration_seconds: Decimal
    reference_duration_seconds: Decimal
    title_duration_seconds: Decimal
    final_video_duration_seconds: Decimal
    duration_delta_seconds: Decimal
    final_duration_delta_seconds: Decimal
    maximum_duration_delta_seconds: Decimal
    packet_count_matches: bool
    duration_matches: bool
    final_duration_matches: bool
    passed: bool
    reasons: tuple[str, ...]
    title_duration_is_estimate: bool = False
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready, precision-preserving representation."""

        return {
            "reference_frame_count": self.reference_frame_count,
            "encoded_packet_count": self.encoded_packet_count,
            "fps_numerator": self.fps_numerator,
            "fps_denominator": self.fps_denominator,
            "tolerance_frames": self.tolerance_frames,
            "frame_duration_seconds": str(self.frame_duration_seconds),
            "reference_duration_seconds": str(self.reference_duration_seconds),
            "title_duration_seconds": str(self.title_duration_seconds),
            "final_video_duration_seconds": str(
                self.final_video_duration_seconds
            ),
            "duration_delta_seconds": str(self.duration_delta_seconds),
            "final_duration_delta_seconds": str(
                self.final_duration_delta_seconds
            ),
            "maximum_duration_delta_seconds": str(
                self.maximum_duration_delta_seconds
            ),
            "packet_count_matches": self.packet_count_matches,
            "duration_matches": self.duration_matches,
            "passed": self.passed,
            "reasons": list(self.reasons),
            "title_duration_is_estimate": self.title_duration_is_estimate,
            "warnings": list(self.warnings),
        }


class VideoEfficiencyError(ValueError):
    """Raised when a lossy encode does not satisfy the size-efficiency gate."""


class VideoCompletenessError(ValueError):
    """Raised when the final video is incomplete or its evidence is invalid."""


def _strict_positive_integer(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _strict_nonnegative_integer(value: int, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _positive_decimal(
    value: Decimal | int | float | str,
    *,
    name: str,
) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive finite number") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return parsed


# FFmpeg's message when the timestamps of an input stream jump.  FFmpeg 6.1+
# logs it as a warning in the input stream's context, where "vist"/"aist"
# streams carry the picture and the sound and "sist" the subtitles:
#   [vist#0:0/hevc @ 0x...] timestamp discontinuity (stream id=4113): ...
# FFmpeg 5.1 (Debian 12) logs it without a context and only at debug level:
#   timestamp discontinuity for stream #0:1 (id=4352, type=audio): ...
# A ``-loglevel level`` tag ("[warning] ") may stand before the text.
_TIMESTAMP_JUMP = re.compile(
    r"(?:\[(?P<kind>[vas])ist#[^\]]*\]\s*(?:\[[a-z]+\]\s*)?timestamp discontinuity\b"
    r"|timestamp discontinuity for stream #\d+:\d+ \(id=\d+, type=(?P<type>[a-z]+)\))"
)

# The demuxer and parser messages that the cut at a clip join (or at the end
# of the title) causes: the earlier clip's last packet is incomplete, so the
# MPEG-TS demuxer flags it ("Packet corrupt"), a TrueHD parser fails its
# parity check, and the timestamps jump.  FFmpeg reports the flagged packet a
# second time ("corrupt input packet in stream 0").  Only these are set apart by
# the time of the join; every other message near a join is judged as usual.
_JOIN_ARTIFACT = re.compile(
    r"(?i)(?:packet corrupt|corrupt input packet in stream|parity check failed|PES packet size mismatch|"
    r"timestamp discontinuity|non[- ]monoton|invalid dropping)"
)

# FFmpeg's progress record ("frame=  123 fps=... time=00:01:02.34 ...").
_PROGRESS_RECORD = re.compile(r"^(?:\[[^\]]*\]\s*)*(?:frame=|size=)")
_PROGRESS_TIME = re.compile(r"\btime=\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_PROGRESS_FRAME = re.compile(r"\bframe=\s*(\d+)")
_INPUT_VIDEO_FPS = re.compile(r"Stream #0:\d+[^\n\r]*: Video: [^\n\r]*?, (\d+(?:\.\d+)?) fps\b")


def _jump_kind(record: str) -> str | None:
    match = _TIMESTAMP_JUMP.search(record)
    if match is None:
        return None
    if match["kind"]:
        return match["kind"]
    return {"video": "v", "audio": "a", "subtitle": "s"}.get(match["type"] or "", "d")


def _progress_seconds(record: str) -> float | None:
    if not _PROGRESS_RECORD.match(record.strip()):
        return None
    match = _PROGRESS_TIME.search(record)
    if match is None:
        return None
    return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])


def _frame_seconds(text: str, records: Sequence[str], title_seconds: float | None) -> list[float] | None:
    """The playlist time of every progress record from its frame count.

    FFmpeg's ``time=`` is that of the stream furthest behind: a forced subtitle
    with few captions holds it back by minutes (Runner 2026: 01:30:48 at the end
    of a 01:38:46 title), or keeps it at N/A.  The frame count does not lag.  It
    is used only when the log's frames are exactly the title's: an interrupted
    remux, or a stream counted in fields, gives ``None``.  A record that is not
    a progress record gets -1.
    """

    rate = _INPUT_VIDEO_FPS.search(text)
    if rate is None or title_seconds is None or title_seconds <= 0 or float(rate[1]) <= 0:
        return None
    frames = [
        int(match[1])
        if _PROGRESS_RECORD.match(record.strip()) and (match := _PROGRESS_FRAME.search(record))
        else -1
        for record in records
    ]
    total = max(frames, default=-1)
    # The log rounds the rate (23.98 for 23.976), hence the relative tolerance.
    if total <= 0 or abs(total / float(rate[1]) - title_seconds) > max(2.0, title_seconds * 0.0005):
        return None
    return [value / total * title_seconds if value >= 0 else -1.0 for value in frames]


def split_clip_join_lines(
    text: str,
    joins: int,
    *,
    moments: Sequence[float] = (),
    title_seconds: float | None = None,
    before: int = 2,
    after: int = 2,
    gap: int = 4,
    window_before: float = 20.0,
    window_after: float = 10.0,
) -> tuple[str, tuple[str, ...]] | None:
    """Separate the remux messages that a playlist's clip joins explain.

    libbluray plays a multi-clip playlist as one stream.  At every join the
    timestamps jump, so FFmpeg logs a "timestamp discontinuity" for each
    picture and sound stream, and the demuxer may report the earlier clip's
    cut last packet ("Packet corrupt", "mlpparse: Parity check failed").
    Each burst of picture/sound jumps is one join; the messages from
    ``before`` records ahead of a burst to ``after`` records past it belong
    to it.  Subtitle streams jump at the joins too, whenever their next
    packet comes.

    FFmpeg 5.1 does not log the jumps at the remux's log level, so the join
    messages are also found by time: ``moments`` are the playlist times of
    the joins (and of the end of the title, where the last packet is cut
    the same way).  A cut-packet or timestamp message whose position between
    two progress records reaches from ``window_before`` seconds ahead of to
    ``window_after`` seconds past a moment belongs to it; that is the span
    :func:`clip_join_decode_command` decodes strictly.  A log without
    progress records gives no time, and nothing is set apart by time.  With
    ``title_seconds``, the playlist's length, the records' frame counts give
    the time when they can (:func:`_frame_seconds`).

    Returns the remaining log and the join messages, or ``None`` when the
    log has more bursts than the playlist has joins: then something other
    than a join moved the timestamps.
    """

    if joins < 0:
        raise ValueError("the number of clip joins cannot be negative")
    if window_before < 0 or window_after < 0:
        raise ValueError("clip join time windows cannot be negative")
    records = re.split(r"[\r\n]+", text)
    jumps = [
        index
        for index, record in enumerate(records)
        if _jump_kind(record) in {"v", "a"}
    ]
    bursts: list[list[int]] = []
    for index in jumps:
        if bursts and index - bursts[-1][1] <= gap:
            bursts[-1][1] = index
        else:
            bursts.append([index, index])
    if len(bursts) > joins:
        return None
    inside: set[int] = set()
    for first, last in bursts:
        inside.update(range(max(0, first - before), min(len(records), last + after + 1)))
    times = [_progress_seconds(record) for record in records]
    by_frames = _frame_seconds(text, records, title_seconds) if moments else None
    if by_frames is not None:
        times = [value if value >= 0 else None for value in by_frames]
    timed = any(value is not None for value in times)
    # The progress time last seen before, and first seen after, each record.
    previous: list[float | None] = []
    seen: float | None = None
    for value in times:
        previous.append(seen)
        if value is not None:
            seen = value
    following: list[float | None] = [None] * len(records)
    seen = None
    for index in range(len(records) - 1, -1, -1):
        following[index] = seen
        if times[index] is not None:
            seen = times[index]

    def near_a_moment(index: int) -> bool:
        if not timed or not moments:
            return False
        earlier = previous[index]
        later = following[index]
        low = earlier if earlier is not None else 0.0
        high = later if later is not None else float("inf")
        return any(
            low <= moment + window_after and high >= moment - window_before
            for moment in moments
        )

    kept: list[str] = []
    joined: list[str] = []
    for index, record in enumerate(records):
        message = record.strip()
        subtitle_jump = joins > 0 and _jump_kind(record) == "s"
        # Progress records and the muxer's closing summary are not messages.
        noise = message.startswith(("frame=", "[out#")) or times[index] is not None
        timed_artifact = bool(_JOIN_ARTIFACT.search(message)) and near_a_moment(index)
        if message and not noise and (index in inside or subtitle_jump or timed_artifact):
            joined.append(message)
        else:
            kept.append(record)
    if not joined:
        return text, ()
    return "\n".join(kept), tuple(joined)


def _join_message_key(message: str) -> str:
    """A join message without its context, level tag, numbers and timestamps.

    The context differs between the source and the final file (``[mpegts @
    0x...]`` against ``[matroska,webm @ 0x...]``); the message text does not.
    """

    key = re.sub(r"^(?:\[[^\]]*\]\s*)+", "", message.strip())
    key = re.sub(r"0x[0-9a-fA-F]+", "0x", key)
    key = re.sub(r"\bNOPTS\b", "N", key)
    key = re.sub(r"-?\d+", "N", key)
    return " ".join(key.split())


# Messages of a full decode that show a defect in the decoded file.  The
# decode runs with ``-xerror``/``explode`` and exits non-zero on a frame a
# decoder rejects; these are the messages that report damage, concealment or
# a failed read of the file while the decode can still reach the end.
_FINAL_DECODE_FATAL = re.compile(
    r"(?i)(?:error while decoding|decoding error|invalid NAL|decode_slice_header error|"
    r"concealing \d+ DC|corrupt decoded frame|missing reference picture|"
    r"mmco:\s*unref short failure|reference picture missing during reorder|"
    r"packet corrupt|corrupt(?:ed)? input packet|CRC error|PES packet size mismatch|"
    r"truncated (?:file|packet|nal)|unexpected end of file|"
    r"read error|I/O error|Input/output error|No space left on device|"
    r"Invalid data found|EBML|exceeds containing master element)"
)


@dataclass(frozen=True, slots=True)
class FinalDecodeVerdict:
    """The messages of the final file's full decode, sorted by meaning."""

    blocking: tuple[str, ...]
    warnings: tuple[str, ...]
    excused_join_messages: tuple[str, ...]

    @property
    def status(self) -> str:
        if self.blocking:
            return "needs_review"
        if self.warnings or self.excused_join_messages:
            return "passed_with_warnings"
        return "passed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "blocking": list(self.blocking),
            "warnings": list(self.warnings),
            "excused_join_messages": list(self.excused_join_messages),
        }


def classify_final_decode_log(
    text: str, *, join_messages: Sequence[str] = ()
) -> FinalDecodeVerdict:
    """Judge the error-level log of the final file's full decode.

    The decode runs with ``-xerror``/``-err_detect explode``: a frame the
    decoders reject ends it with a failure before this is called.  What the
    log still holds is judged line by line:

    * a message of :data:`_FINAL_DECODE_FATAL` (damage, concealment, a failed
      read) blocks the file, unless it is one of the source's verified
      clip-join messages (``join_messages`` of ``clip-joins.json``): copied
      TrueHD/DTS tracks carry the join's cut packet into the final file, and
      the source check proved by a strict decode across the join that it
      damages no frame.  Each verified join message excuses one line of the
      same text (level tag, pointers, stream numbers and timestamps aside);
    * every other message (a parser's parity note, a timestamp correction)
      is a warning: the decoders accepted every frame.
    """

    budget: dict[str, int] = {}
    for message in join_messages:
        key = _join_message_key(message)
        budget[key] = budget.get(key, 0) + 1
    blocking: list[str] = []
    warnings: list[str] = []
    excused: list[str] = []
    for raw in re.split(r"[\r\n]+", text):
        line = raw.strip()
        if not line or _progress_seconds(line) is not None:
            continue
        key = _join_message_key(line)
        if _JOIN_ARTIFACT.search(line) and budget.get(key, 0) > 0:
            budget[key] -= 1
            excused.append(line)
        elif _FINAL_DECODE_FATAL.search(line):
            blocking.append(line)
        else:
            warnings.append(line)
    return FinalDecodeVerdict(tuple(blocking), tuple(warnings), tuple(excused))


def clip_join_decode_command(
    path: Path,
    join_seconds: float,
    *,
    ffmpeg: str = "ffmpeg",
    before_seconds: float = 20.0,
    after_seconds: float = 10.0,
) -> list[str]:
    """Strictly decode the picture and every sound stream across one clip join.

    ``-xerror`` with ``explode`` makes any decode error a failure, so a clean
    exit shows that the messages logged at the join left no damaged frame.
    """

    if join_seconds < 0 or before_seconds < 0 or after_seconds <= 0:
        raise ValueError("clip join decode window is invalid")
    start = max(0.0, join_seconds - before_seconds)
    duration = join_seconds + after_seconds - start
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-err_detect",
        "explode",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-f",
        "null",
        "-",
    ]


def source_video_integrity_command(
    path: Path,
    stream: int = 0,
    *,
    ffmpeg: str = "ffmpeg",
    threads: int | None = None,
    cropdetect: bool = False,
) -> list[str]:
    """Build a fail-fast, full pixel-decode scan of one video stream.

    FFmpeg's stderr remains the durable diagnostic log.  Machine-readable
    progress is emitted on stdout, which lets a caller supervise a long scan
    without weakening ``-xerror``/``explode`` error handling.  No copy codec is
    selected: every source frame must pass through the decoder before the null
    muxer accepts it.  ``threads`` sets the decoder's frame threads.
    ``cropdetect`` adds the active picture of every single frame to the log
    (``reset=1``), which verifies a crop chosen from the keyframes and tells a
    lasting wider shot from a one-frame flash in the bar.
    """

    if stream < 0:
        raise ValueError("video stream ordinal must not be negative")
    if threads is not None and threads < 1:
        raise ValueError("decoder thread count must be positive")
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "repeat+level+info",
        "-nostats",
        "-stats_period",
        "1",
        "-progress",
        "pipe:1",
        "-xerror",
        "-err_detect",
        "explode",
        *(("-threads", str(threads)) if threads is not None else ()),
        "-i",
        str(path),
        "-map",
        f"0:v:{stream}",
        "-map_metadata",
        "-1",
        *(("-vf", "cropdetect=limit=0.094:round=2:reset=1") if cropdetect else ()),
        "-f",
        "null",
        "-",
    ]


def video_packet_size_command(
    path: Path,
    stream: int = 0,
    *,
    ffprobe: str = "ffprobe",
) -> list[str]:
    """Build an exact, compact packet-payload size probe for one video stream."""

    if stream < 0:
        raise ValueError("video stream ordinal must not be negative")
    return [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        f"v:{stream}",
        "-show_packets",
        "-show_entries",
        "packet=size",
        "-of",
        "csv=p=0",
        str(path),
    ]


def packet_timeline_probe_command(
    path: Path,
    *,
    stream_type: Literal["v", "a", "s"],
    stream: int = 0,
    ffprobe: str = "ffprobe",
) -> list[str]:
    """Build a complete type-ordinal packet timestamp probe."""

    if stream_type not in {"v", "a", "s"}:
        raise ValueError("stream type must be v, a or s")
    if isinstance(stream, bool) or not isinstance(stream, int) or stream < 0:
        raise ValueError("stream ordinal must be a non-negative integer")
    return [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        f"{stream_type}:{stream}",
        "-show_packets",
        "-show_entries",
        "packet=pts_time,dts_time,duration_time,size",
        "-of",
        "json=compact=1",
        str(path),
    ]


# A reference longer than its playlist by less than this is not looked into; a
# smaller pause between two pictures is not a hole.
TIMELINE_EXCESS_SECONDS = 0.3
TIMELINE_HOLE_SECONDS = 0.25


def video_end_command(path: Path, *, ffprobe: str = "ffprobe") -> list[str]:
    """Where FFmpeg's Matroska muxer says the picture ends (its DURATION tag)."""

    return [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream_tags=DURATION", "-of", "json", str(path),
    ]


def parse_video_end(text: str) -> float | None:
    """The DURATION tag (``01:32:53.350000000``) in seconds; None without one."""

    try:
        streams = json.loads(text or "{}").get("streams") or []
        hours, minutes, seconds = str(streams[0]["tags"]["DURATION"]).split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None


def video_times_command(path: Path, *, ffprobe: str = "ffprobe") -> list[str]:
    return [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path),
    ]


def timeline_holes(text: str) -> list[tuple[float, float]]:
    """(start, length) of every place where no picture is shown."""

    times = []
    for line in text.splitlines():
        try:
            times.append(float(line.split(",", 1)[0]))
        except ValueError:
            continue
    times.sort()
    return [
        (round(left, 3), round(right - left, 3))
        for left, right in zip(times, times[1:])
        if right - left > TIMELINE_HOLE_SECONDS
    ]


def _optional_packet_time(value: Any, *, field: str) -> Decimal | None:
    if value in (None, "", "N/A"):
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"packet {field} is not numeric") from exc
    if not parsed.is_finite():
        raise ValueError(f"packet {field} must be finite")
    return parsed


_ABSENT_NS = -(2**63)


def _nanoseconds(value: Decimal | None) -> int:
    if value is None:
        return _ABSENT_NS
    return int((value * 1_000_000_000).to_integral_value(rounding=ROUND_HALF_UP))


def _milliseconds_from(values: array[int], origin: int) -> array[int]:
    """Rounded half away from zero, as Decimal's ROUND_HALF_UP does."""

    result = array("i")
    for value in values:
        if value == _ABSENT_NS:
            result.append(_ABSENT_MS)
            continue
        delta = value - origin
        rounded = (abs(delta) + 500_000) // 1_000_000
        result.append(rounded if delta >= 0 else -rounded)
    return result


def _json_int(value: int | None) -> str:
    return "null" if value is None else str(value)


_MAX_LACED_GAP_PACKETS = 16
_MAX_LACED_STEP_NS = 20_000_000  # 20 ms per step


def _fill_laced_audio_gaps(
    pts_ns: array[int],
    dts_ns: array[int],
    missing_indexes: Sequence[int],
) -> None:
    """Interpolate interior packets whose container timestamp was omitted by lacing.

    Matroska lacing (common on TrueHD access units) can leave an interior
    packet with neither PTS nor DTS while its immediate neighbours carry valid
    monotonic timestamps milliseconds apart.  Leading/trailing gaps, long runs
    (> 16 consecutive packets), non-monotonic bounds, or wide gaps (> 20 ms per
    step) are rejected with the original ValueError.
    """

    total = len(pts_ns)
    pos = 0
    while pos < len(missing_indexes):
        run_start = missing_indexes[pos]
        run_end = run_start
        while pos + 1 < len(missing_indexes) and missing_indexes[pos + 1] == run_end + 1:
            pos += 1
            run_end = missing_indexes[pos]
        pos += 1

        run_len = run_end - run_start + 1
        if run_start == 0 or run_end == total - 1 or run_len > _MAX_LACED_GAP_PACKETS:
            raise ValueError(f"packet timeline entry {run_start + 1} has no PTS or DTS")
        left_idx = run_start - 1
        right_idx = run_end + 1
        max_span = _MAX_LACED_STEP_NS * (run_len + 1)

        filled_any = False
        for series in (pts_ns, dts_ns):
            left_val = series[left_idx]
            right_val = series[right_idx]
            if left_val == _ABSENT_NS or right_val == _ABSENT_NS:
                continue
            span = right_val - left_val
            if span < 0 or span > max_span:
                raise ValueError(
                    f"packet timeline entry {run_start + 1} has no PTS or DTS"
                )
            for step in range(1, run_len + 1):
                series[left_idx + step] = left_val + (span * step) // (run_len + 1)
            filled_any = True
        if not filled_any:
            raise ValueError(f"packet timeline entry {run_start + 1} has no PTS or DTS")


def parse_packet_timeline(
    document: Path | Mapping[str, Any] | str | bytes,
    *,
    allow_laced_gaps: bool = False,
) -> PacketTimelineFingerprint:
    """Parse and normalize a complete ffprobe packet timeline.

    Give a long track as its file: only then is it read packet by packet.
    When ``allow_laced_gaps`` is true (used for audio tracks), short interior
    runs of packets lacking both PTS and DTS due to Matroska lacing are
    linearly interpolated from their immediately surrounding packets.
    """

    try:
        raw = load_probe(document, "packets")
    except json.JSONDecodeError as exc:
        raise ValueError("packet timeline probe is not valid JSON") from exc
    if not isinstance(raw, Mapping) or not is_row_list(raw.get("packets")):
        raise ValueError("packet timeline probe has no packets array")
    packets = raw["packets"]
    if not packets:
        raise ValueError("packet timeline probe contains no packets")

    # Nanoseconds first: the shared origin is known only after the last packet.
    pts_ns, dts_ns, duration_ns = array("q"), array("q"), array("q")
    sizes = array("i")
    missing_both: list[int] = []
    for index, packet in enumerate(packets, start=1):
        if not isinstance(packet, Mapping):
            raise ValueError(f"packet timeline entry {index} is invalid")
        pts = _optional_packet_time(packet.get("pts_time"), field="PTS")
        dts = _optional_packet_time(packet.get("dts_time"), field="DTS")
        duration = _optional_packet_time(
            packet.get("duration_time"), field="duration"
        )
        if pts is None and dts is None:
            if not allow_laced_gaps:
                raise ValueError(f"packet timeline entry {index} has no PTS or DTS")
            missing_both.append(index - 1)
        if duration is not None and duration < 0:
            raise ValueError(f"packet timeline entry {index} has negative duration")
        size = packet.get("size")
        if isinstance(size, bool):
            raise ValueError(f"packet timeline entry {index} size is invalid")
        try:
            parsed_size = int(str(size))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"packet timeline entry {index} size is invalid"
            ) from exc
        if parsed_size <= 0:
            raise ValueError(
                f"packet timeline entry {index} size must be positive"
            )
        try:
            pts_ns.append(_nanoseconds(pts))
            dts_ns.append(_nanoseconds(dts))
            duration_ns.append(_nanoseconds(duration))
            sizes.append(parsed_size)
        except OverflowError as exc:
            raise ValueError(f"packet timeline entry {index} is out of range") from exc

    if missing_both:
        _fill_laced_audio_gaps(pts_ns, dts_ns, missing_both)

    # One shared origin removes only the legitimate mux-wide --sync offset.
    # Normalizing PTS and DTS independently would hide a changed composition /
    # decoder delay relationship even though packet order still looked intact.
    origin = min((value for value in pts_ns if value != _ABSENT_NS), default=None)
    if origin is None:
        origin = min(value for value in dts_ns if value != _ABSENT_NS)
    try:
        entries = PacketTimelineEntries(
            _milliseconds_from(pts_ns, origin),
            _milliseconds_from(dts_ns, origin),
            _milliseconds_from(duration_ns, 0),
            sizes,
        )
    except OverflowError as exc:
        raise ValueError("packet timeline is out of range") from exc
    digest = hashlib.sha256()
    digest.update(b"[")
    span: int | None = None
    complete = True
    for index, entry in enumerate(entries):
        # The bytes of json.dumps(entries, sort_keys=True, separators=(",", ":")).
        digest.update(
            (
                f'{"," if index else ""}{{"dts_ms":{_json_int(entry.dts_ms)},'
                f'"duration_ms":{_json_int(entry.duration_ms)},'
                f'"pts_ms":{_json_int(entry.pts_ms)},"size_bytes":{entry.size_bytes}}}'
            ).encode("ascii")
        )
        if entry.pts_ms is None or entry.duration_ms is None:
            complete = False
        else:
            end = entry.pts_ms + entry.duration_ms
            span = end if span is None else max(span, end)
    digest.update(b"]")
    return PacketTimelineFingerprint(
        entries=entries,
        canonical_sha256=digest.hexdigest(),
        presentation_span_ms=span if complete else None,
    )


def compare_packet_timelines(
    source: PacketTimelineFingerprint,
    final: PacketTimelineFingerprint,
    *,
    tolerance_ms: int = 1,
    timestamp_tolerance_ms: int | None = None,
) -> PacketTimelineVerdict:
    """Compare normalized packet timing while allowing Matroska ms rounding.

    ``timestamp_tolerance_ms`` can widen only normalized PTS/DTS comparison for
    a remux.  Packet durations retain ``tolerance_ms`` so a container timebase
    conversion cannot mask a changed packet cadence.
    """

    if (
        isinstance(tolerance_ms, bool)
        or not isinstance(tolerance_ms, int)
        or tolerance_ms < 0
    ):
        raise ValueError("packet timeline tolerance must be non-negative")
    if timestamp_tolerance_ms is None:
        timestamp_tolerance_ms = tolerance_ms
    if (
        isinstance(timestamp_tolerance_ms, bool)
        or not isinstance(timestamp_tolerance_ms, int)
        or timestamp_tolerance_ms < 0
    ):
        raise ValueError("packet timestamp tolerance must be non-negative")
    mismatches: list[int] = []
    mismatch_count = 0
    for index, (left, right) in enumerate(
        zip(source.entries, final.entries, strict=False)
    ):
        timing_matches = True
        for field in ("pts_ms", "dts_ms", "duration_ms"):
            left_value = getattr(left, field)
            right_value = getattr(right, field)
            field_tolerance = (
                tolerance_ms
                if field == "duration_ms"
                else timestamp_tolerance_ms
            )
            if (left_value is None) != (right_value is None) or (
                left_value is not None
                and right_value is not None
                and abs(left_value - right_value) > field_tolerance
            ):
                timing_matches = False
        if left.size_bytes != right.size_bytes or not timing_matches:
            mismatch_count += 1
            if len(mismatches) < 10:
                mismatches.append(index)
    packet_count_matches = source.packet_count == final.packet_count
    if not packet_count_matches:
        shorter, longer = sorted((source.packet_count, final.packet_count))
        mismatch_count += longer - shorter
        mismatches.extend(range(shorter, min(longer, shorter + 10)))
    return PacketTimelineVerdict(
        packet_count_matches=packet_count_matches,
        mismatch_count=mismatch_count,
        first_mismatch_indexes=tuple(mismatches[:10]),
        tolerance_ms=tolerance_ms,
        timestamp_tolerance_ms=timestamp_tolerance_ms,
        passed=packet_count_matches and not mismatch_count,
    )


def evaluate_video_cadence(
    timeline: PacketTimelineFingerprint,
    reference_frame_count: int,
    *,
    fps_numerator: int,
    fps_denominator: int,
    tolerance_ms: Decimal | int | float | str = DEFAULT_VIDEO_CADENCE_TOLERANCE_MS,
) -> VideoCadenceVerdict:
    """Validate every final video packet against its exact CFR time grid."""

    if not isinstance(timeline, PacketTimelineFingerprint):
        raise ValueError("video packet timeline evidence is invalid")
    reference_frames = _strict_positive_integer(
        reference_frame_count, name="reference frame count"
    )
    numerator = _strict_positive_integer(fps_numerator, name="FPS numerator")
    denominator = _strict_positive_integer(fps_denominator, name="FPS denominator")
    if isinstance(tolerance_ms, bool):
        raise ValueError("video cadence tolerance must be a finite non-negative number")
    try:
        tolerance = Decimal(str(tolerance_ms))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(
            "video cadence tolerance must be a finite non-negative number"
        ) from exc
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError(
            "video cadence tolerance must be a finite non-negative number"
        )

    packet_count_matches = timeline.packet_count == reference_frames
    all_pts_present = timeline.missing_pts_count == 0
    all_durations_present = timeline.missing_duration_count == 0
    pts_values = sorted(
        entry.pts_ms for entry in timeline.entries if entry.pts_ms is not None
    )
    pts_are_unique = len(pts_values) == len(set(pts_values))
    frame_duration_ms = Decimal(1000) * Decimal(denominator) / Decimal(numerator)
    pts_errors = tuple(
        abs(Decimal(value) - Decimal(index) * frame_duration_ms)
        for index, value in enumerate(pts_values)
    )
    duration_errors = tuple(
        abs(Decimal(entry.duration_ms) - frame_duration_ms)
        for entry in timeline.entries
        if entry.duration_ms is not None
    )
    maximum_pts_error = max(pts_errors) if pts_errors else None
    maximum_duration_error = max(duration_errors) if duration_errors else None

    reasons: list[str] = []
    if not packet_count_matches:
        reasons.append(
            "final video packet-timeline count does not match the reference frame "
            f"count: packets={timeline.packet_count}, frames={reference_frames}"
        )
    if not all_pts_present:
        reasons.append("final video packet timeline has missing presentation timestamps")
    if not all_durations_present:
        reasons.append("final video packet timeline has missing packet durations")
    if not pts_are_unique:
        reasons.append("final video presentation timestamps are not unique")
    if maximum_pts_error is not None and maximum_pts_error > tolerance:
        reasons.append(
            "final video presentation timestamps deviate from the CFR grid: "
            f"maximum_error_ms={maximum_pts_error}, tolerance_ms={tolerance}"
        )
    if maximum_duration_error is not None and maximum_duration_error > tolerance:
        reasons.append(
            "final video packet durations deviate from the CFR grid: "
            f"maximum_error_ms={maximum_duration_error}, tolerance_ms={tolerance}"
        )

    return VideoCadenceVerdict(
        reference_frame_count=reference_frames,
        packet_count=timeline.packet_count,
        fps_numerator=numerator,
        fps_denominator=denominator,
        tolerance_ms=tolerance,
        maximum_pts_error_ms=maximum_pts_error,
        maximum_duration_error_ms=maximum_duration_error,
        packet_count_matches=packet_count_matches,
        all_pts_present=all_pts_present,
        all_durations_present=all_durations_present,
        pts_are_unique=pts_are_unique,
        passed=not reasons,
        reasons=tuple(reasons),
    )


def require_video_cadence(
    timeline: PacketTimelineFingerprint,
    reference_frame_count: int,
    *,
    fps_numerator: int,
    fps_denominator: int,
    tolerance_ms: Decimal | int | float | str = DEFAULT_VIDEO_CADENCE_TOLERANCE_MS,
) -> VideoCadenceVerdict:
    """Return a passing CFR cadence verdict or fail closed for review."""

    try:
        verdict = evaluate_video_cadence(
            timeline,
            reference_frame_count,
            fps_numerator=fps_numerator,
            fps_denominator=fps_denominator,
            tolerance_ms=tolerance_ms,
        )
    except ValueError as exc:
        raise VideoCompletenessError(
            f"invalid video-cadence evidence: {exc}"
        ) from exc
    if not verdict.passed:
        raise VideoCompletenessError("; ".join(verdict.reasons))
    return verdict


def video_stream_hash_command(
    path: Path,
    stream: int = 0,
    *,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    """Hash one compressed video stream's packet payload through stream copy."""

    return stream_payload_hash_command(
        path,
        stream_type="v",
        stream=stream,
        ffmpeg=ffmpeg,
    )


def stream_payload_hash_command(
    path: Path,
    *,
    stream_type: Literal["v", "a", "s"],
    stream: int = 0,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    """Hash one selected compressed stream exactly as it crosses the mux."""

    if stream_type not in {"v", "a", "s"}:
        raise ValueError("stream type must be v, a or s")
    if isinstance(stream, bool) or not isinstance(stream, int) or stream < 0:
        raise ValueError("stream ordinal must be a non-negative integer")
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-err_detect",
        "explode",
        "-i",
        str(path),
        "-map",
        f"0:{stream_type}:{stream}",
        "-c",
        "copy",
        "-f",
        "streamhash",
        "-hash",
        "sha256",
        "-",
    ]


def parse_video_stream_hash(report: str | bytes) -> str:
    """Parse exactly one FFmpeg streamhash SHA-256 for a video stream."""

    return parse_stream_payload_hash(report, expected_stream_type="v")


def parse_stream_payload_hash(
    report: str | bytes,
    *,
    expected_stream_type: Literal["v", "a", "s"],
) -> str:
    """Parse exactly one type-checked FFmpeg streamhash SHA-256."""

    if expected_stream_type not in {"v", "a", "s"}:
        raise ValueError("expected stream type must be v, a or s")
    if isinstance(report, bytes):
        report = report.decode("utf-8")
    matches = [
        (match.group(1), match.group(2).lower())
        for line in report.splitlines()
        if (match := _STREAM_HASH_RE.fullmatch(line)) is not None
    ]
    if len(matches) != 1:
        raise ValueError("streamhash report must contain exactly one SHA-256")
    stream_type, digest = matches[0]
    if stream_type != expected_stream_type:
        raise ValueError(
            "streamhash report type differs from the selected stream type"
        )
    return digest


def parse_video_packet_sizes(report: str | bytes) -> VideoPacketSummary:
    """Parse ``video_packet_size_command`` output and sum payload bytes exactly."""

    if isinstance(report, bytes):
        report = report.decode("utf-8")
    packet_count = 0
    total_bytes = 0
    smallest_packet_bytes: int | None = None
    largest_packet_bytes: int | None = None
    for line_number, row in enumerate(csv.reader(io.StringIO(report)), start=1):
        values = [value.strip() for value in row if value.strip()]
        if not values:
            continue
        if len(values) != 1:
            raise ValueError(
                f"video packet-size report line {line_number} has "
                f"{len(values)} fields instead of one"
            )
        try:
            size = int(values[0], 10)
        except ValueError as exc:
            raise ValueError(
                f"video packet-size report line {line_number} is not an integer"
            ) from exc
        if size < 0:
            raise ValueError(
                f"video packet-size report line {line_number} is negative"
            )
        packet_count += 1
        total_bytes += size
        smallest_packet_bytes = (
            size
            if smallest_packet_bytes is None
            else min(smallest_packet_bytes, size)
        )
        largest_packet_bytes = (
            size if largest_packet_bytes is None else max(largest_packet_bytes, size)
        )
    if packet_count == 0:
        raise ValueError("video packet-size report contains no packets")
    if total_bytes <= 0:
        raise ValueError("video packet-size report has no payload bytes")
    assert smallest_packet_bytes is not None
    assert largest_packet_bytes is not None
    return VideoPacketSummary(
        packet_count=packet_count,
        total_bytes=total_bytes,
        smallest_packet_bytes=smallest_packet_bytes,
        largest_packet_bytes=largest_packet_bytes,
    )


def evaluate_video_completeness(
    reference_frame_count: int,
    encoded_packet_count: int,
    *,
    fps_numerator: int,
    fps_denominator: int,
    title_duration_seconds: Decimal | int | float | str,
    final_video_duration_seconds: Decimal | int | float | str,
    tolerance_frames: int = DEFAULT_VIDEO_COMPLETENESS_TOLERANCE_FRAMES,
    title_duration_is_estimate: bool = False,
) -> VideoCompletenessVerdict:
    """Evaluate whether the encoded Matroska video covers the complete title.

    Matroska carries one H.264/HEVC access unit per video packet, so an encoded
    packet count different from the reference frame count fails unconditionally.
    Independent duration checks derive the reference duration from its exact
    frame count and rational FPS, then require both the reviewed playlist and
    the final Matroska packet timeline to remain within ``tolerance_frames``.

    ``title_duration_is_estimate`` marks a playlist duration that came from
    ffprobe's container estimate (the libbluray playlist reader failed or
    timed out during the scan) rather than from the playlist itself.  Such a
    duration is not evidence of a lost segment: a mismatch against it is a
    warning, while the packet count and the final timeline still decide.

    Invalid or non-finite evidence raises instead of producing a passing verdict.
    Use :func:`require_video_completeness` for a single fail-closed gate.
    """

    reference_frames = _strict_positive_integer(
        reference_frame_count, name="reference frame count"
    )
    encoded_packets = _strict_positive_integer(
        encoded_packet_count, name="encoded packet count"
    )
    numerator = _strict_positive_integer(fps_numerator, name="FPS numerator")
    denominator = _strict_positive_integer(fps_denominator, name="FPS denominator")
    tolerance = _strict_nonnegative_integer(
        tolerance_frames, name="video completeness tolerance frames"
    )
    title_duration = _positive_decimal(
        title_duration_seconds, name="title duration"
    )
    final_video_duration = _positive_decimal(
        final_video_duration_seconds, name="final video duration"
    )

    frame_duration = Decimal(denominator) / Decimal(numerator)
    reference_duration = Decimal(reference_frames) * frame_duration
    duration_delta = abs(reference_duration - title_duration)
    final_duration_delta = abs(reference_duration - final_video_duration)
    maximum_duration_delta = Decimal(tolerance) * frame_duration
    packet_count_matches = encoded_packets == reference_frames
    duration_matches = duration_delta <= maximum_duration_delta
    final_duration_matches = final_duration_delta <= maximum_duration_delta

    reasons: list[str] = []
    if not packet_count_matches:
        reasons.append(
            "encoded Matroska video packet count does not match reference frame "
            f"count: encoded_packets={encoded_packets}, "
            f"reference_frames={reference_frames}"
        )
    warnings: list[str] = []
    if not duration_matches:
        (warnings if title_duration_is_estimate else reasons).append(
            "reference frame-derived duration does not match "
            + (
                "the estimated playlist/title duration "
                if title_duration_is_estimate
                else "playlist/title duration "
            )
            + f"within {tolerance} frame(s): "
            f"reference_duration_seconds={reference_duration}, "
            f"title_duration_seconds={title_duration}, "
            f"delta_seconds={duration_delta}, "
            f"maximum_delta_seconds={maximum_duration_delta}"
        )
    if not final_duration_matches:
        reasons.append(
            "final Matroska packet-timeline duration does not match the "
            f"reference within {tolerance} frame(s): "
            f"reference_duration_seconds={reference_duration}, "
            f"final_video_duration_seconds={final_video_duration}, "
            f"delta_seconds={final_duration_delta}, "
            f"maximum_delta_seconds={maximum_duration_delta}"
        )

    return VideoCompletenessVerdict(
        reference_frame_count=reference_frames,
        encoded_packet_count=encoded_packets,
        fps_numerator=numerator,
        fps_denominator=denominator,
        tolerance_frames=tolerance,
        frame_duration_seconds=frame_duration,
        reference_duration_seconds=reference_duration,
        title_duration_seconds=title_duration,
        final_video_duration_seconds=final_video_duration,
        duration_delta_seconds=duration_delta,
        final_duration_delta_seconds=final_duration_delta,
        maximum_duration_delta_seconds=maximum_duration_delta,
        packet_count_matches=packet_count_matches,
        duration_matches=duration_matches,
        final_duration_matches=final_duration_matches,
        passed=(
            packet_count_matches
            and (duration_matches or title_duration_is_estimate)
            and final_duration_matches
        ),
        reasons=tuple(reasons),
        title_duration_is_estimate=title_duration_is_estimate,
        warnings=tuple(warnings),
    )


def require_video_completeness(
    reference_frame_count: int,
    encoded_packet_count: int,
    *,
    fps_numerator: int,
    fps_denominator: int,
    title_duration_seconds: Decimal | int | float | str,
    final_video_duration_seconds: Decimal | int | float | str,
    tolerance_frames: int = DEFAULT_VIDEO_COMPLETENESS_TOLERANCE_FRAMES,
    title_duration_is_estimate: bool = False,
) -> VideoCompletenessVerdict:
    """Return a passing completeness verdict or raise for manual review."""

    try:
        verdict = evaluate_video_completeness(
            reference_frame_count,
            encoded_packet_count,
            fps_numerator=fps_numerator,
            fps_denominator=fps_denominator,
            title_duration_seconds=title_duration_seconds,
            final_video_duration_seconds=final_video_duration_seconds,
            tolerance_frames=tolerance_frames,
            title_duration_is_estimate=title_duration_is_estimate,
        )
    except ValueError as exc:
        raise VideoCompletenessError(
            f"invalid video-completeness evidence: {exc}"
        ) from exc
    if not verdict.passed:
        raise VideoCompletenessError("; ".join(verdict.reasons))
    return verdict


def evaluate_video_efficiency(
    source_bytes: int,
    encoded_bytes: int,
    *,
    encoded_is_lossy: bool = True,
    minimum_savings_ratio: Decimal = DEFAULT_MINIMUM_SAVINGS_RATIO,
) -> VideoEfficiencyVerdict:
    """Evaluate whether a lossy encode is materially smaller than its source.

    The default 0.1% savings margin is deliberately small, but it ensures that
    an equal-size or larger lossy output can never pass due to integer rounding.
    Set the margin to zero to require only one byte of savings.
    """

    if source_bytes <= 0:
        raise ValueError("source video payload size must be positive")
    if encoded_bytes <= 0:
        raise ValueError("encoded video payload size must be positive")
    minimum_savings_ratio = Decimal(minimum_savings_ratio)
    if not Decimal(0) <= minimum_savings_ratio < Decimal(1):
        raise ValueError("minimum savings ratio must be at least zero and below one")

    ratio = Decimal(encoded_bytes) / Decimal(source_bytes)
    saved_bytes = source_bytes - encoded_bytes
    check_applied = bool(encoded_is_lossy)
    required_savings_bytes = 0
    maximum_encoded_bytes = None
    if check_applied:
        required_savings_bytes = max(
            1,
            int(
                (Decimal(source_bytes) * minimum_savings_ratio).to_integral_value(
                    rounding=ROUND_CEILING
                )
            ),
        )
        maximum_encoded_bytes = source_bytes - required_savings_bytes
    passed = not check_applied or (
        maximum_encoded_bytes is not None
        and encoded_bytes <= maximum_encoded_bytes
    )
    reason = None
    if not passed:
        reason = (
            "lossy encoded video is not smaller than the source by the required "
            f"margin: encoded={encoded_bytes} bytes, source={source_bytes} bytes, "
            f"ratio={ratio:.6f}, required_savings={required_savings_bytes} bytes"
        )
    return VideoEfficiencyVerdict(
        source_bytes=source_bytes,
        encoded_bytes=encoded_bytes,
        encoded_is_lossy=encoded_is_lossy,
        check_applied=check_applied,
        passed=passed,
        saved_bytes=saved_bytes,
        encoded_to_source_ratio=ratio,
        minimum_savings_ratio=minimum_savings_ratio,
        required_savings_bytes=required_savings_bytes,
        maximum_encoded_bytes=maximum_encoded_bytes,
        reason=reason,
    )


def require_video_efficiency(
    source_bytes: int,
    encoded_bytes: int,
    *,
    encoded_is_lossy: bool = True,
    minimum_savings_ratio: Decimal = DEFAULT_MINIMUM_SAVINGS_RATIO,
) -> VideoEfficiencyVerdict:
    """Return a passing verdict or raise with a review-ready explanation."""

    verdict = evaluate_video_efficiency(
        source_bytes,
        encoded_bytes,
        encoded_is_lossy=encoded_is_lossy,
        minimum_savings_ratio=minimum_savings_ratio,
    )
    if not verdict.passed:
        assert verdict.reason is not None
        raise VideoEfficiencyError(verdict.reason)
    return verdict


__all__ = [
    "DEFAULT_MINIMUM_SAVINGS_RATIO",
    "DEFAULT_VIDEO_CADENCE_TOLERANCE_MS",
    "DEFAULT_VIDEO_COMPLETENESS_TOLERANCE_FRAMES",
    "VideoCompletenessError",
    "VideoCompletenessVerdict",
    "VideoCadenceVerdict",
    "VideoEfficiencyError",
    "VideoEfficiencyVerdict",
    "VideoPacketSummary",
    "FinalDecodeVerdict",
    "classify_final_decode_log",
    "clip_join_decode_command",
    "PacketTimelineEntry",
    "PacketTimelineFingerprint",
    "PacketTimelineVerdict",
    "compare_packet_timelines",
    "evaluate_video_completeness",
    "evaluate_video_cadence",
    "evaluate_video_efficiency",
    "parse_video_packet_sizes",
    "parse_stream_payload_hash",
    "parse_packet_timeline",
    "parse_video_stream_hash",
    "require_video_completeness",
    "require_video_cadence",
    "require_video_efficiency",
    "source_video_integrity_command",
    "split_clip_join_lines",
    "packet_timeline_probe_command",
    "stream_payload_hash_command",
    "video_packet_size_command",
    "video_stream_hash_command",
]
