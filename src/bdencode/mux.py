"""MKV assembly, tags, and post-mux inspection commands."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .hdr_dynamic import DynamicHdrPlan, validate_retained_side_data


@dataclass(frozen=True, slots=True)
class MuxTrack:
    path: Path
    language: str = "und"
    name: str | None = None
    default: bool = False
    forced: bool = False
    sync_offset_ms: Decimal = Decimal(0)
    subtitle_kind: str | None = None

    def __post_init__(self) -> None:
        if not self.language or len(self.language) > 35:
            raise ValueError("invalid BCP 47 language tag")
        if not isinstance(self.default, bool) or not isinstance(self.forced, bool):
            raise ValueError("track default and forced flags must be boolean")
        sync_offset = _decimal(self.sync_offset_ms, name="track sync offset")
        object.__setattr__(self, "sync_offset_ms", sync_offset)
        if self.subtitle_kind not in {None, "unknown", "full", "forced"}:
            raise ValueError(
                "subtitle_kind must be unknown, full, forced or omitted"
            )


@dataclass(frozen=True, slots=True)
class CommonTimelinePlan:
    """Mux offsets and expected starts on one normalized presentation timeline."""

    origin_seconds: Decimal
    expected_start_seconds: tuple[Decimal, ...]
    video_sync_offset_ms: Decimal
    track_sync_offsets_ms: tuple[Decimal, ...]


MS = Decimal("0.001")


def _whole_ms(value: Decimal) -> Decimal:
    """mkvmerge's ``--sync`` takes whole milliseconds (and Matroska stores them)."""

    # Adding zero turns a rounded -0 into 0 in the stored plan.
    return value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN) + Decimal(0)


def encoder_priming_seconds(codec: str, sample_rate: int | None) -> Decimal:
    """Silence an FFmpeg encoder puts before the content, which Matroska keeps.

    Measured (3.12.0) on a DTS-HD MA remux at 48 kHz by cross-correlating the
    decoded final MKV with the source: AC-3 and E-AC-3 came out exactly 256
    samples (5.333 ms) late; FLAC, DTS and copies at 0.  The final MKV carries
    no CodecDelay for AC-3, so players play the priming.
    """

    if codec.lower() in {"ac3", "eac3"} and sample_rate:
        return Decimal(256) / Decimal(sample_rate)
    return Decimal(0)


def plan_common_zero_timeline(
    reference_video_start: Decimal | str | int | float,
    retained_track_starts: Sequence[Decimal | str | int | float],
    *,
    encoded_video_start: Decimal | str | int | float = Decimal(0),
    sidecar_start_times: Sequence[Decimal | str | int | float] | None = None,
    sidecar_priming_seconds: Sequence[Decimal | str | int | float] | None = None,
) -> CommonTimelinePlan:
    """Preserve relative stream timing while rebasing the earliest stream to zero.

    The encoded video produced from Y4M starts at zero, while audio and subtitle
    sidecars normally retain the reference-remux timestamps.  The optional
    encoded/sidecar starts account for container rounding, so the calculated
    mux offsets restore the reviewed source relationship rather than assuming
    every intermediate starts exactly where its source did.

    ``sidecar_priming_seconds`` is the encoder delay of a converted track
    (``encoder_priming_seconds``): its packets must start that much before its
    content.  A packet cannot go below zero (mkvmerge drops it), so when a
    primed track would, the common zero moves earlier by whole milliseconds
    and every other stream starts that much later instead.  Offsets are whole
    milliseconds; ``expected_start_seconds`` holds where each stream's first
    packet lands, which a primed track places before its content.
    """

    starts = (
        _decimal(reference_video_start, name="reference video start"),
        *(
            _decimal(value, name=f"retained track {index} start")
            for index, value in enumerate(retained_track_starts, start=1)
        ),
    )
    encoded_start = _decimal(encoded_video_start, name="encoded video start")
    if sidecar_start_times is None:
        sidecar_starts = starts[1:]
    else:
        sidecar_starts = tuple(
            _decimal(value, name=f"sidecar {index} start")
            for index, value in enumerate(sidecar_start_times, start=1)
        )
        if len(sidecar_starts) != len(retained_track_starts):
            raise ValueError("sidecar starts must match retained track count")
    if sidecar_priming_seconds is None:
        priming = (Decimal(0),) * len(retained_track_starts)
    else:
        priming = tuple(
            _decimal(value, name=f"sidecar {index} priming")
            for index, value in enumerate(sidecar_priming_seconds, start=1)
        )
        if len(priming) != len(retained_track_starts) or any(p < 0 for p in priming):
            raise ValueError("sidecar priming must be one non-negative value per track")
    origin = min(starts)
    lead = max(
        (p - (start - origin) for start, p in zip(starts[1:], priming)),
        default=Decimal(0),
    )
    if lead > 0:
        origin -= _whole_ms(lead / MS) * MS
    expected_content = tuple(value - origin for value in starts)
    rounded = (
        _whole_ms((desired - p - sidecar_start) * Decimal(1000))
        for desired, p, sidecar_start in zip(
            expected_content[1:], priming, sidecar_starts, strict=True
        )
    )
    # Rounding to whole ms can put a first packet up to 0.5 ms below zero,
    # where mkvmerge drops it; one millisecond later keeps it.
    offsets = tuple(
        offset + 1 if sidecar_start + offset / Decimal(1000) < 0 else offset
        for offset, sidecar_start in zip(rounded, sidecar_starts, strict=True)
    )
    expected = (
        expected_content[0],
        *(
            sidecar_start + offset / Decimal(1000)
            for sidecar_start, offset in zip(sidecar_starts, offsets, strict=True)
        ),
    )
    return CommonTimelinePlan(
        origin_seconds=origin,
        expected_start_seconds=expected,
        video_sync_offset_ms=_whole_ms((expected[0] - encoded_start) * Decimal(1000)),
        track_sync_offsets_ms=offsets,
    )


@dataclass(frozen=True, slots=True)
class FinalVideoPolicy:
    codec_name: str
    profile: str
    width: int
    height: int
    pixel_format: str
    color_range: str
    color_space: str
    color_transfer: str
    color_primaries: str
    chroma_location: str
    level: int | None = None


@dataclass(frozen=True, slots=True)
class FinalTrackPolicy:
    codec_type: str
    codec_name: str


def mkvmerge_command(
    output_path: Path,
    video_path: Path,
    *,
    audio_tracks: Sequence[MuxTrack] = (),
    subtitle_tracks: Sequence[MuxTrack] = (),
    chapters_path: Path | None = None,
    title: str | None = None,
    video_sync_offset_ms: Decimal | str | int | float = Decimal(0),
    mkvmerge: str = "mkvmerge",
) -> list[str]:
    policy_errors = validate_mux_track_policy(
        audio_tracks=audio_tracks,
        subtitle_tracks=subtitle_tracks,
    )
    if policy_errors:
        raise ValueError("; ".join(policy_errors))
    video_sync = _decimal(video_sync_offset_ms, name="video sync offset")
    command = [mkvmerge, "--output", str(output_path)]
    if title:
        command.extend(("--title", title))
    if chapters_path:
        command.extend(("--chapters", str(chapters_path)))
    command.extend(
        (
            "--default-track-flag",
            "0:yes",
            "--forced-display-flag",
            "0:no",
            *(_sync_option(video_sync)),
            "--no-audio",
            "--no-subtitles",
            "--no-buttons",
            "--no-chapters",
            "--no-global-tags",
            "--no-attachments",
            str(video_path),
        )
    )
    for item in audio_tracks:
        command.extend(_track_options(item))
        command.extend(
            (
                "--no-video",
                "--no-subtitles",
                "--no-buttons",
                "--no-chapters",
                "--no-global-tags",
                "--no-attachments",
                str(item.path),
            )
        )
    for item in subtitle_tracks:
        command.extend(_track_options(item))
        command.extend(
            (
                "--no-video",
                "--no-audio",
                "--no-buttons",
                "--no-chapters",
                "--no-global-tags",
                "--no-attachments",
                str(item.path),
            )
        )
    return command


# mkvmerge exits with 1 when it finished but printed warnings (2 is an error).
# Blu-ray streams make it warn routinely: a TrueHD/AC-3/DTS track that does
# not start on a sync frame (it skips the leading bytes), timestamp gaps at
# clip joins, PGS subtitle quirks.  None of these changes what is muxed, and
# the QC stage then hashes every track's payload on both sides of the mux and
# checks the final topology, so a warning is recorded and the job continues.
#
# A warning stops the job only when its text reports lost or damaged data.
# The classes are tried in this order:
#   1. MKVMERGE_LEADING_BYTES_SKIPPED: a stream that starts mid-frame; the
#      skipped bytes are no complete frame (harmless, even though "skipped");
#      MKVMERGE_IGNORED_METADATA: unknown elements or tags left out;
#   2. MKVMERGE_DATA_LOSS_WARNING: truncated/corrupt/damaged data, an
#      unexpected end of a file, a read/write/I/O failure or a full disk, and
#      a track, packet, frame, block, subtitle entry or data that is ignored,
#      skipped, dropped, discarded, omitted, lost or not muxed: these stop the
#      job for review;
#   3. MKVMERGE_HARMLESS_WARNINGS: known harmless classes (timestamps,
#      Blu-ray audio bitstream notes, subtitles, chapters, track properties);
#   4. anything else is an unknown warning: recorded, and the job continues.
MKVMERGE_LEADING_BYTES_SKIPPED = re.compile(
    r"(?i)(?:(?:does not|doesn't|did not|didn't) start with|"
    r"first \d+ bytes? (?:will be|were|was|have been|has been) skipped|"
    r"not start(?:ing)? (?:on|with) a (?:valid )?(?:frame|header|sync))"
)
# Unknown or unsupported Matroska elements or tags that mkvmerge leaves out
# are metadata, not media: harmless although "ignored".
MKVMERGE_IGNORED_METADATA = re.compile(
    r"(?i)\b(?:elements?|tags?)\b.*\b(?:ignored|skipped)\b"
)
MKVMERGE_DATA_LOSS_WARNING = re.compile(
    r"(?i)(?:truncat\w*|corrupt\w*|damaged|unexpected(?:ly)? end|premature(?:ly)? end|"
    r"end of (?:the )?file (?:was )?reached (?:prematurely|too early)|"
    r"read error|write error|I/O error|input/output error|no space left|"
    r"\b(?:tracks?|packets?|frames?|blocks?|entries|entry|subtitles?|data)\b.*"
    r"\b(?:ignored|skipped|dropped|discarded|omitted|lost|"
    r"not (?:be )?(?:muxed|written|copied))\b)"
)
MKVMERGE_HARMLESS_WARNINGS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "timestamps",
        re.compile(
            r"(?i)(?:\b(?:time ?stamps?|time ?codes?)\b|\bgap\b|discontinu|"
            r"non-?monoton|out of order)"
        ),
    ),
    (
        "audio_bitstream",
        re.compile(
            r"(?i)\b(?:TrueHD|MLP|AC-?3|E-?AC-?3|DTS(?:-HD)?|LPCM|PCM)\b"
        ),
    ),
    ("subtitles", re.compile(r"(?i)\b(?:PGS|HDMV|SUP|subtitles?|S_HDMV)\b")),
    ("chapters", re.compile(r"(?i)\bchapters?\b")),
    (
        "track_properties",
        re.compile(
            r"(?i)(?:default duration|frame ?rate|aspect ratio|display (?:width|height|dimensions)|"
            r"codec private|language|track name|\bcues?\b)"
        ),
    ),
)
_MKVMERGE_WARNING_LINE = re.compile(
    r"^(?:#GUI#)?warning(?::\s*|\s+)(?P<text>.+)$", re.IGNORECASE
)
_QUOTED_PATH = re.compile(r"'([^']*[/\\][^']*)'")


@dataclass(frozen=True, slots=True)
class MkvmergeWarning:
    """One mkvmerge warning, its class and whether it stops the job."""

    code: str
    message: str
    blocking: bool

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "blocking": self.blocking}


def _public_mkvmerge_text(text: str) -> str:
    """The warning with each quoted file path shortened to its file name."""

    return _QUOTED_PATH.sub(
        lambda match: "'" + re.split(r"[/\\]", match[1])[-1] + "'", text.strip()
    )


def mkvmerge_warning_lines(text: str) -> tuple[str, ...]:
    """The ``Warning:`` messages of mkvmerge's console output."""

    found: list[str] = []
    for record in re.split(r"[\r\n]+", text):
        match = _MKVMERGE_WARNING_LINE.match(record.strip())
        if match is not None:
            found.append(match["text"].strip())
    return tuple(found)


def classify_mkvmerge_warning(message: str) -> MkvmergeWarning:
    public = _public_mkvmerge_text(message)
    if MKVMERGE_LEADING_BYTES_SKIPPED.search(message):
        return MkvmergeWarning("stream_starts_mid_frame", public, False)
    if MKVMERGE_IGNORED_METADATA.search(message):
        return MkvmergeWarning("ignored_metadata", public, False)
    if MKVMERGE_DATA_LOSS_WARNING.search(message):
        return MkvmergeWarning("data_loss", public, True)
    for code, pattern in MKVMERGE_HARMLESS_WARNINGS:
        if pattern.search(message):
            return MkvmergeWarning(code, public, False)
    return MkvmergeWarning("unknown", public, False)


def classify_mkvmerge_warnings(messages: Sequence[str]) -> tuple[MkvmergeWarning, ...]:
    return tuple(classify_mkvmerge_warning(item) for item in messages if item.strip())


def _track_options(item: MuxTrack) -> tuple[str, ...]:
    values = [
        "--language",
        f"0:{item.language}",
        "--default-track-flag",
        f"0:{'yes' if item.default else 'no'}",
        "--forced-display-flag",
        f"0:{'yes' if item.forced else 'no'}",
        *_sync_option(item.sync_offset_ms),
    ]
    if item.name:
        values.extend(("--track-name", f"0:{item.name}"))
    return tuple(values)


def _decimal(value: object, *, name: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return result


def _decimal_token(value: Decimal) -> str:
    if value == 0:
        return "0"
    token = format(value, "f")
    if "." in token:
        token = token.rstrip("0").rstrip(".")
    return token


def _sync_option(offset_ms: Decimal) -> tuple[str, ...]:
    if offset_ms == 0:
        return ()
    return ("--sync", f"0:{_decimal_token(offset_ms)}")


def validate_mux_track_policy(
    *,
    audio_tracks: Sequence[MuxTrack],
    subtitle_tracks: Sequence[MuxTrack],
) -> tuple[str, ...]:
    """Reject ambiguous defaults and unreviewed forced-subtitle declarations."""

    errors: list[str] = []
    if audio_tracks and sum(item.default for item in audio_tracks) != 1:
        errors.append("exactly one retained audio track must be default")
    for index, item in enumerate(audio_tracks, start=1):
        if item.forced:
            errors.append(f"audio track {index} cannot be forced")
        if item.subtitle_kind is not None:
            errors.append(f"audio track {index} cannot declare subtitle_kind")
    for index, item in enumerate(subtitle_tracks, start=1):
        if item.forced:
            if item.subtitle_kind == "full":
                errors.append(f"full subtitle track {index} cannot be forced")
            elif item.subtitle_kind != "forced":
                errors.append(
                    f"subtitle track {index} cannot be forced without an explicit "
                    "reviewed-forced classification"
                )
        elif item.subtitle_kind == "forced":
            errors.append(
                f"reviewed forced subtitle track {index} must set the forced flag"
            )
    return tuple(errors)


def stream_start_probe_command(
    input_path: Path, *, ffprobe: str = "ffprobe"
) -> list[str]:
    """Probe the absolute presentation start of every reference-remux stream."""

    return [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "stream=index,codec_type,start_time",
        "-of",
        "json",
        str(input_path),
    ]


def parse_stream_start_times(document: Mapping[str, Any]) -> dict[int, Decimal]:
    """Read a stream-index to absolute-start mapping without guessing gaps."""

    streams = document.get("streams")
    if not isinstance(streams, list):
        raise ValueError("ffprobe stream-start report has no streams array")
    result: dict[int, Decimal] = {}
    for position, stream in enumerate(streams):
        if not isinstance(stream, Mapping):
            raise ValueError(f"stream-start entry {position} is not an object")
        raw_index = stream.get("index")
        if isinstance(raw_index, bool):
            raise ValueError(f"stream-start entry {position} has no numeric index")
        try:
            index = int(raw_index)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"stream-start entry {position} has no numeric index"
            ) from exc
        if index in result:
            raise ValueError(f"duplicate stream index in start report: {index}")
        raw_start = stream.get("start_time")
        if raw_start is None or raw_start == "N/A":
            raise ValueError(f"stream {index} has no presentation start_time")
        result[index] = _decimal(raw_start, name=f"stream {index} start")
    if not result:
        raise ValueError("ffprobe stream-start report has no streams")
    return result


def first_packet_probe_command(
    input_path: Path, stream_spec: str, *, ffprobe: str = "ffprobe"
) -> list[str]:
    """The first packet's timestamps of one stream (``s:0``, ``a:1``, ...).

    A subtitle's ffprobe ``start_time`` is not the time of its first event:
    in a multi-stream file it is the container's start (inherited, usually
    0), and in a single-stream text-subtitle sidecar it is missing because no
    packet is read to probe it.  Subtitle timing is therefore measured on the
    packets themselves, the same way on both sides.
    """

    if not re.fullmatch(r"[vas]:\d+", stream_spec):
        raise ValueError("stream spec must be v:N, a:N or s:N")
    return [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        stream_spec,
        "-show_entries",
        "packet=pts_time,dts_time",
        "-read_intervals",
        "%+#1",
        "-of",
        "json",
        str(input_path),
    ]


def parse_first_packet_time(document: Mapping[str, Any]) -> Decimal | None:
    """The first packet's presentation time, or None for a stream without packets."""

    packets = document.get("packets")
    if not isinstance(packets, list):
        raise ValueError("ffprobe first-packet report has no packets array")
    if not packets:
        return None
    first = packets[0]
    if not isinstance(first, Mapping):
        raise ValueError("ffprobe first-packet entry is not an object")
    raw = first.get("pts_time")
    if raw in (None, "", "N/A"):
        raw = first.get("dts_time")
    if raw in (None, "", "N/A"):
        raise ValueError("the first packet has no timestamp")
    return _decimal(raw, name="first packet time")


def parse_stream_start_times_by_type(
    document: Mapping[str, Any],
) -> dict[tuple[str, int], Decimal]:
    """Resolve starts by FFmpeg type ordinal, independent of absolute indexes."""

    streams = document.get("streams")
    if not isinstance(streams, list):
        raise ValueError("ffprobe stream-start report has no streams array")
    ordinals: dict[str, int] = {}
    result: dict[tuple[str, int], Decimal] = {}
    for position, stream in enumerate(streams):
        if not isinstance(stream, Mapping):
            raise ValueError(f"stream-start entry {position} is not an object")
        codec_type = stream.get("codec_type")
        if not isinstance(codec_type, str) or not codec_type:
            raise ValueError(f"stream-start entry {position} has no codec_type")
        ordinal = ordinals.get(codec_type, 0)
        ordinals[codec_type] = ordinal + 1
        raw_start = stream.get("start_time")
        if raw_start is None or raw_start == "N/A":
            raise ValueError(
                f"{codec_type} stream ordinal {ordinal} has no presentation start_time"
            )
        result[(codec_type, ordinal)] = _decimal(
            raw_start, name=f"{codec_type} stream ordinal {ordinal} start"
        )
    if not result:
        raise ValueError("ffprobe stream-start report has no streams")
    return result


def inspection_commands(
    output_path: Path,
    report_root: Path,
    *,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    mediainfo: str = "mediainfo",
    mkvmerge: str = "mkvmerge",
    mkvinfo: str = "mkvinfo",
) -> list[tuple[list[str], Path]]:
    return [
        ([mediainfo, "--Full", str(output_path)], report_root / "mediainfo.txt"),
        (
            [
                mkvmerge,
                "--identify",
                "--identification-format",
                "json",
                str(output_path),
            ],
            report_root / "mkvmerge-identify.json",
        ),
        ([mkvinfo, str(output_path)], report_root / "mkvinfo.txt"),
        (
            [
                ffprobe,
                "-v",
                "error",
                "-show_streams",
                "-show_entries",
                "stream=index,codec_name,profile,level,codec_type,start_time,duration,width,height,pix_fmt,color_range,color_space,color_transfer,color_primaries,chroma_location,bits_per_raw_sample:stream_disposition:stream_side_data",
                "-of",
                "json",
                str(output_path),
            ],
            report_root / "ffprobe-streams.json",
        ),
        (
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-read_intervals",
                "%+2",
                "-show_frames",
                "-show_entries",
                "frame=media_type:frame_side_data",
                "-of",
                "json",
                str(output_path),
            ],
            report_root / "ffprobe-video-side-data.json",
        ),
        (
            [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-err_detect",
                "explode",
                # Machine progress on stdout (the stderr report must stay empty).
                "-stats_period",
                "2",
                "-progress",
                "pipe:1",
                "-i",
                str(output_path),
                "-map",
                "0:v?",
                "-map",
                "0:a?",
                "-f",
                "null",
                "-",
            ],
            report_root / "full-decode.log",
        ),
    ]


def validate_mkvmerge_identification(
    document: Mapping[str, Any],
    *,
    audio_tracks: Sequence[MuxTrack],
    subtitle_tracks: Sequence[MuxTrack],
    title: str,
) -> tuple[str, ...]:
    """Compare final Matroska topology and flags with the reviewed mux plan."""

    errors: list[str] = []
    errors.extend(
        validate_mux_track_policy(
            audio_tracks=audio_tracks,
            subtitle_tracks=subtitle_tracks,
        )
    )
    tracks = document.get("tracks")
    if not isinstance(tracks, list):
        return ("mkvmerge identification has no track array",)
    expected_types = [
        "video",
        *("audio" for _ in audio_tracks),
        *("subtitles" for _ in subtitle_tracks),
    ]
    actual_types = [item.get("type") for item in tracks if isinstance(item, Mapping)]
    if actual_types != expected_types:
        errors.append(
            f"track topology differs: expected {expected_types}, got {actual_types}"
        )

    actual_video = next(
        (
            item
            for item in tracks
            if isinstance(item, Mapping) and item.get("type") == "video"
        ),
        None,
    )
    video_properties = (
        actual_video.get("properties", {})
        if isinstance(actual_video, Mapping)
        else {}
    )
    if not isinstance(video_properties, Mapping) or not bool(
        video_properties.get("default_track", False)
    ):
        errors.append("the sole video track is not default")
    if isinstance(video_properties, Mapping) and bool(
        video_properties.get("forced_track", False)
    ):
        errors.append("the video track is unexpectedly forced")

    expected_media = [*audio_tracks, *subtitle_tracks]
    actual_media = [
        item
        for item in tracks
        if isinstance(item, Mapping) and item.get("type") != "video"
    ]
    for index, (actual, expected) in enumerate(
        zip(actual_media, expected_media, strict=False), start=1
    ):
        properties = actual.get("properties", {})
        if not isinstance(properties, Mapping):
            errors.append(f"track {index} has no properties")
            continue
        actual_language = properties.get("language_ietf") or properties.get("language")
        if str(actual_language or "und").casefold() != expected.language.casefold():
            errors.append(
                f"track {index} language differs: expected {expected.language}, got {actual_language}"
            )
        if bool(properties.get("default_track", False)) is not expected.default:
            errors.append(f"track {index} default flag differs")
        if bool(properties.get("forced_track", False)) is not expected.forced:
            errors.append(f"track {index} forced flag differs")
        if expected.name is not None and properties.get("track_name") != expected.name:
            errors.append(f"track {index} name differs")

    attachments = document.get("attachments", [])
    if not isinstance(attachments, list):
        attachments = []
    names = [item.get("file_name") for item in attachments if isinstance(item, Mapping)]
    if names:
        errors.append(
            f"attachment policy differs: public releases must have none, got {names}"
        )

    container = document.get("container", {})
    properties = (
        container.get("properties", {}) if isinstance(container, Mapping) else {}
    )
    if not isinstance(properties, Mapping) or properties.get("title") != title:
        errors.append("container title differs from the reviewed output name")
    return tuple(errors)


def _normalized_codec(value: object) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "", str(value).casefold())
    aliases = {
        "dtshd": "dts",
        "dtshdma": "dts",
        "dtshdsecondary": "dts",
        "eac3secondary": "eac3",
        "h264avc": "h264",
        "h265hevc": "hevc",
    }
    return aliases.get(normalized, normalized)


# FFprobe names for one encoder profile differ between FFmpeg builds (5.x
# reports libx265's 12-bit Main profile as "Rext"); compared without case,
# spaces or punctuation.
_PROFILE_ALIASES = (
    frozenset({"main12", "rext", "formatrangeextensions", "rangeextensions"}),
)
# Chroma sample location 0 ("left") is the H.264/HEVC default for 4:2:0: a
# stream that does not signal it is decoded exactly like one that signals
# "left", and FFmpeg builds differ in which of the two they report.
_DEFAULT_CHROMA_LOCATIONS = frozenset({"", "unspecified", "unknown", "left"})


def _profile_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value).casefold())


def _profiles_match(actual: object, expected: object) -> bool:
    actual_key, expected_key = _profile_key(actual), _profile_key(expected)
    if actual_key == expected_key:
        return True
    return any(
        actual_key in family and expected_key in family for family in _PROFILE_ALIASES
    )


def _level_number(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def validate_ffprobe_stream_policy(
    document: Mapping[str, Any],
    *,
    video: FinalVideoPolicy,
    media_tracks: Sequence[FinalTrackPolicy],
) -> tuple[str, ...]:
    """The final-stream policy errors (see :func:`assess_ffprobe_stream_policy`)."""

    errors, _warnings = assess_ffprobe_stream_policy(
        document, video=video, media_tracks=media_tracks
    )
    return errors


def assess_ffprobe_stream_policy(
    document: Mapping[str, Any],
    *,
    video: FinalVideoPolicy,
    media_tracks: Sequence[FinalTrackPolicy],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Compare the final streams with the reviewed policy: (errors, warnings).

    Codec, size, pixel format (bit depth), range, matrix, transfer and
    primaries must match exactly.  Differences in how FFmpeg builds name or
    default the descriptive fields are warnings: a profile alias, an
    unsignalled chroma location, an unreported level or a level below the
    configured one.
    """

    errors: list[str] = []
    warnings: list[str] = []
    raw_streams = document.get("streams")
    if not isinstance(raw_streams, list):
        return ("ffprobe stream report has no streams array",), ()
    # Attachments are never emitted by v2.  Ignore one here only so the media
    # topology diagnostic can report playable-stream differences independently;
    # the MKVToolNix topology validator rejects attachments separately.
    streams = [
        item
        for item in raw_streams
        if isinstance(item, Mapping) and item.get("codec_type") != "attachment"
    ]
    expected_types = ["video", *(item.codec_type for item in media_tracks)]
    actual_types = [str(item.get("codec_type")) for item in streams]
    if actual_types != expected_types:
        errors.append(
            f"ffprobe stream topology differs: expected {expected_types}, got {actual_types}"
        )
        return tuple(errors), ()

    actual_video = streams[0]
    expected_video = {
        "codec_name": video.codec_name,
        "profile": video.profile,
        "width": video.width,
        "height": video.height,
        "pix_fmt": video.pixel_format,
        "color_range": video.color_range,
        "color_space": video.color_space,
        "color_transfer": video.color_transfer,
        "color_primaries": video.color_primaries,
        "chroma_location": video.chroma_location,
    }
    if video.level is not None:
        expected_video["level"] = video.level
    for key, expected in expected_video.items():
        actual = actual_video.get(key)
        message = f"video {key} differs: expected {expected}, got {actual}"
        if key == "codec_name":
            matches = _normalized_codec(actual) == _normalized_codec(expected)
        elif key == "profile":
            matches = actual == expected
            if not matches and _profiles_match(actual, expected):
                warnings.append(f"video profile is reported as {actual} for {expected}")
                matches = True
        elif key == "level":
            matches = actual == expected
            actual_level = _level_number(actual)
            if not matches and (actual_level is None or actual_level < int(expected)):
                warnings.append(
                    f"video level is reported as {actual} (configured {expected})"
                )
                matches = True
        elif key == "chroma_location":
            matches = actual == expected
            actual_location = str(actual or "").casefold()
            expected_location = str(expected or "").casefold()
            if not matches and actual_location in _DEFAULT_CHROMA_LOCATIONS:
                matches = True
                if expected_location not in _DEFAULT_CHROMA_LOCATIONS:
                    warnings.append(
                        f"video chroma location is reported as {actual or 'unspecified'} "
                        f"(expected {expected})"
                    )
        else:
            matches = actual == expected
        if not matches:
            errors.append(message)

    for index, (actual, expected) in enumerate(
        zip(streams[1:], media_tracks, strict=True), start=1
    ):
        if _normalized_codec(actual.get("codec_name")) != _normalized_codec(
            expected.codec_name
        ):
            errors.append(
                f"track {index} codec differs: expected {expected.codec_name}, "
                f"got {actual.get('codec_name')}"
            )
    return tuple(errors), tuple(warnings)


def validate_stream_start_times(
    document: Mapping[str, Any],
    *,
    expected_start_times: Sequence[Decimal | str | int | float],
    tolerances: Sequence[Decimal | str | int | float] | None = None,
    zero_tolerance: Decimal | str | int | float = Decimal("0.001"),
) -> tuple[str, ...]:
    """Validate final media starts and their offsets on a common zero timeline.

    ``expected_start_times`` uses final playable-stream order (video, audios,
    subtitles).  Both expected and actual values are compared relative to
    their earliest stream, while the final container is separately required
    to place that earliest stream at zero.  Attachments are ignored.
    """

    raw_streams = document.get("streams")
    if not isinstance(raw_streams, list):
        return ("ffprobe stream report has no streams array",)
    streams = [
        item
        for item in raw_streams
        if isinstance(item, Mapping) and item.get("codec_type") != "attachment"
    ]
    expected = tuple(
        _decimal(value, name=f"expected stream {index} start")
        for index, value in enumerate(expected_start_times)
    )
    if len(streams) != len(expected):
        return (
            "stream-start topology differs: "
            f"expected {len(expected)} media streams, got {len(streams)}",
        )
    if not expected:
        return ("stream-start policy has no media streams",)
    if tolerances is None:
        tolerance_values = (Decimal("0.001"),) * len(expected)
    else:
        tolerance_values = tuple(
            _decimal(value, name=f"stream {index} start tolerance")
            for index, value in enumerate(tolerances)
        )
        if len(tolerance_values) != len(expected):
            raise ValueError("start tolerances must match expected stream count")
    if any(value < 0 for value in tolerance_values):
        raise ValueError("stream start tolerances cannot be negative")
    allowed_zero_delta = _decimal(zero_tolerance, name="zero tolerance")
    if allowed_zero_delta < 0:
        raise ValueError("zero tolerance cannot be negative")

    actual: list[Decimal] = []
    errors: list[str] = []
    for index, stream in enumerate(streams):
        raw_start = stream.get("start_time")
        if raw_start is None or raw_start == "N/A":
            errors.append(f"stream {index} has no start_time")
            continue
        try:
            actual.append(_decimal(raw_start, name=f"stream {index} start"))
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        return tuple(errors)

    actual_origin = min(actual)
    expected_origin = min(expected)
    if abs(actual_origin) > allowed_zero_delta:
        errors.append(
            "final media timeline does not start at zero: "
            f"earliest stream starts at {_decimal_token(actual_origin)}s"
        )
    normalized_actual = tuple(value - actual_origin for value in actual)
    normalized_expected = tuple(value - expected_origin for value in expected)
    for index, (actual_start, expected_start, tolerance) in enumerate(
        zip(
            normalized_actual,
            normalized_expected,
            tolerance_values,
            strict=True,
        )
    ):
        delta = actual_start - expected_start
        if abs(delta) > tolerance:
            errors.append(
                f"stream {index} relative start differs by "
                f"{_decimal_token(delta)}s (allowed {_decimal_token(tolerance)}s)"
            )
    return tuple(errors)


_MASTER_DISPLAY_RE = re.compile(
    r"^G\((\d+),(\d+)\)B\((\d+),(\d+)\)R\((\d+),(\d+)\)"
    r"WP\((\d+),(\d+)\)L\((\d+),(\d+)\)$"
)


def _side_data(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    found: list[Mapping[str, Any]] = []

    def visit(value: object) -> None:
        if isinstance(value, Mapping):
            if "side_data_type" in value:
                found.append(value)
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(document)
    return found


def validate_hdr10_side_data(
    stream_document: Mapping[str, Any],
    frame_document: Mapping[str, Any],
    *,
    enabled: bool,
    mastering_display: str | None,
    max_cll: int | None,
    max_fall: int | None,
    allowed_dynamic: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Check static HDR10 side data; dynamic layers are forbidden unless planned.

    ``allowed_dynamic`` lists the lower-case tokens a retained-HDR plan allows
    (see :func:`bdencode.hdr_dynamic.allowed_forbidden_tokens`); the presence
    of the retained layer itself is proven separately.
    """

    errors: list[str] = []
    side_data = [*_side_data(stream_document), *_side_data(frame_document)]
    types = [str(item.get("side_data_type", "")) for item in side_data]
    lowered = "\n".join(types).casefold()
    for forbidden in ("dolby vision", "dovi", "hdr dynamic", "hdr10+"):
        if forbidden in allowed_dynamic:
            continue
        if forbidden in lowered:
            errors.append(f"forbidden dynamic HDR side data is present: {forbidden}")

    mastering = [
        item
        for item in side_data
        if item.get("side_data_type") == "Mastering display metadata"
    ]
    content_light = [
        item
        for item in side_data
        if item.get("side_data_type") == "Content light level metadata"
    ]
    if not enabled:
        if mastering or content_light:
            errors.append("SDR output unexpectedly contains static HDR10 metadata")
        return tuple(errors)
    if not mastering or not content_light:
        errors.append(
            "HDR10 output is missing mastering display or content light metadata"
        )
        return tuple(errors)
    match = _MASTER_DISPLAY_RE.fullmatch(mastering_display or "")
    if match is None or max_cll is None or max_fall is None:
        return (*errors, "expected HDR10 metadata is incomplete")
    values = [int(item) for item in match.groups()]
    expected_mastering = {
        "green_x": Fraction(values[0], 50000),
        "green_y": Fraction(values[1], 50000),
        "blue_x": Fraction(values[2], 50000),
        "blue_y": Fraction(values[3], 50000),
        "red_x": Fraction(values[4], 50000),
        "red_y": Fraction(values[5], 50000),
        "white_point_x": Fraction(values[6], 50000),
        "white_point_y": Fraction(values[7], 50000),
        "max_luminance": Fraction(values[8], 10000),
        "min_luminance": Fraction(values[9], 10000),
    }
    for item in mastering:
        for key, expected in expected_mastering.items():
            try:
                actual = Fraction(str(item.get(key)))
            except (ValueError, ZeroDivisionError):
                errors.append(f"HDR10 mastering field {key} is missing or invalid")
                continue
            if actual != expected:
                errors.append(
                    f"HDR10 mastering field {key} differs: expected {expected}, got {actual}"
                )
    for item in content_light:
        if item.get("max_content") != max_cll or item.get("max_average") != max_fall:
            errors.append(
                "HDR10 MaxCLL/MaxFALL differs from the reviewed static metadata"
            )
    return tuple(dict.fromkeys(errors))


def validate_dynamic_hdr_output(
    stream_document: Mapping[str, Any],
    frame_document: Mapping[str, Any],
    plan: DynamicHdrPlan,
) -> tuple[str, ...]:
    """Prove the retained HDR10+/Dolby Vision layer reached the final MKV."""

    if not plan.retained:
        return ()
    side_data = [*_side_data(stream_document), *_side_data(frame_document)]
    return validate_retained_side_data(
        [str(item.get("side_data_type", "")) for item in side_data],
        side_data,
        plan,
    )
