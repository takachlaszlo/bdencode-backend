"""Audio integrity, objective analysis, and spectral evidence plans."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..audio import (
    EffectiveAudioPolicy,
    audio_decode_input_args,
    audio_timing_tolerance,
)
from .probe_rows import is_row_list, load_probe


@dataclass(frozen=True, slots=True)
class AudioProbe:
    codec: str
    sample_rate: int
    channels: int
    channel_layout: str | None
    sample_count: int | None
    start_time: Decimal
    duration: Decimal | None
    bits_per_raw_sample: int | None
    profile: str | None = None
    bit_rate: int | None = None
    duration_evidence: str | None = None
    packet_count: int | None = None


@dataclass(frozen=True, slots=True)
class AudioComparison:
    sample_rate_match: bool
    channels_match: bool
    channel_layout_match: bool
    sample_count_delta: int | None
    delay_seconds: Decimal
    duration_delta_seconds: Decimal | None

    @property
    def structurally_lossless(self) -> bool:
        return (
            self.sample_rate_match
            and self.channels_match
            and self.channel_layout_match
            and self.sample_count_delta == 0
            and self.delay_seconds == 0
        )

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["delay_seconds"] = str(self.delay_seconds)
        if self.duration_delta_seconds is not None:
            result["duration_delta_seconds"] = str(self.duration_delta_seconds)
        return result


AUDIO_FRAME_CONTINUITY_SCHEMA_VERSION = 1
# A step between two container timestamps may be off by one tick each.
AUDIO_TIMESTAMP_TOLERANCE_TICKS = 2

_MAX_REPORTED_AUDIO_DISCONTINUITIES = 32
# Every discontinuity up to this many keeps its position and size, so the
# ones at a playlist's clip joins can be told apart from the rest.
_MAX_RECORDED_AUDIO_DISCONTINUITIES = 1024

# A multi-clip Blu-ray playlist is played as one stream; at a clip join the
# sound of the next clip may start a little before or after the previous one
# ended.  A gap or overlap is a join artefact when it lies this close to a
# join of the playlist and is no longer than the second limit.  The join
# times are the video's (the title's); a discontinuity's position counts from
# the audio's own first frame, so it is moved onto the title by where that
# first frame sits (``*_title_offset_seconds``): 11 s on a playlist that
# opens with a clip without audio (Taffin 1988), about zero otherwise.
AUDIO_JOIN_WINDOW_SECONDS = Decimal("1.0")
AUDIO_MAXIMUM_JOIN_DISCONTINUITY_SECONDS = Decimal("0.5")


@dataclass(frozen=True, slots=True)
class AudioDiscontinuity:
    """One sample-cursor jump: positive ``delta_samples`` is a gap."""

    position_seconds: Decimal
    delta_samples: int


@dataclass(frozen=True, slots=True)
class AudioFrameContinuity:
    """Whole-track decoded audio-frame sample-cursor evidence.

    Container timestamps can only prove continuity to their time-base
    resolution: each may be off by one tick, a step between two of them by
    two.  ``timestamp_tolerance_samples`` records that uncertainty;
    gaps and overlaps are counted only when they exceed it.  Total decoded
    samples and the normalized presentation endpoint remain independent gates,
    so matching endpoints cannot hide an internal gap followed by an overlap.
    """

    codec: str
    sample_rate: int
    time_base: str
    frame_count: int
    first_pts_seconds: Decimal
    last_pts_seconds: Decimal
    normalized_end_seconds: Decimal
    total_samples: int
    timestamp_tolerance_samples: int
    gap_count: int
    overlap_count: int
    maximum_gap_samples: int
    maximum_overlap_samples: int
    discontinuity_frame_indexes: tuple[int, ...]
    # False when ffprobe reported no per-frame sample rate (ffprobe before
    # 6.0, e.g. Debian 12's 5.1); the stream's rate then stands for every
    # frame, and a rate change inside the stream cannot be seen.
    frame_sample_rates_reported: bool = True
    # Position (seconds from the first frame) and size of each discontinuity,
    # up to ``_MAX_RECORDED_AUDIO_DISCONTINUITIES``.
    discontinuities: tuple[AudioDiscontinuity, ...] = ()

    @property
    def continuous(self) -> bool:
        return self.gap_count == 0 and self.overlap_count == 0

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for field in (
            "first_pts_seconds",
            "last_pts_seconds",
            "normalized_end_seconds",
        ):
            value[field] = str(value[field])
        value["discontinuity_frame_indexes"] = list(self.discontinuity_frame_indexes)
        value["discontinuities"] = [
            {
                "position_seconds": str(item.position_seconds),
                "delta_samples": item.delta_samples,
            }
            for item in self.discontinuities
        ]
        value["continuous"] = self.continuous
        return value


@dataclass(frozen=True, slots=True)
class AudioFrameContinuityVerdict:
    """Source-to-encoded decoded sample-cursor comparison."""

    action: str
    source_continuous: bool
    encoded_continuous: bool
    source_sample_rate: int
    encoded_sample_rate: int
    expected_encoded_samples: int
    encoded_total_samples: int
    total_sample_delta: int
    normalized_end_delta_seconds: Decimal
    tolerance_samples: int
    tolerance_seconds: Decimal
    total_samples_within_tolerance: bool
    normalized_end_within_tolerance: bool
    passed: bool
    # Discontinuities that are not explained by a clip join of the playlist;
    # only these fail the check.
    source_unexcused_discontinuities: int = 0
    encoded_unexcused_discontinuities: int = 0
    # Gaps and overlaps at the playlist's clip joins: recorded, not failed.
    excused_join_discontinuities: int = 0
    join_slack_seconds: Decimal = Decimal(0)
    endpoint_tolerance_seconds: Decimal | None = None
    join_seconds: tuple[Decimal, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["normalized_end_delta_seconds"] = str(self.normalized_end_delta_seconds)
        value["tolerance_seconds"] = str(self.tolerance_seconds)
        value["join_slack_seconds"] = str(self.join_slack_seconds)
        value["endpoint_tolerance_seconds"] = (
            None
            if self.endpoint_tolerance_seconds is None
            else str(self.endpoint_tolerance_seconds)
        )
        value["join_seconds"] = [str(item) for item in self.join_seconds]
        return value


@dataclass(frozen=True, slots=True)
class AudioVerification:
    verification_mode: str
    expected_codec: str
    expected_sample_rate: int
    expected_channels: int
    codec_match: bool
    bitrate_match: bool
    sample_rate_match: bool
    channels_match: bool
    target_structure_match: bool
    decoded_pcm_sha256_required: bool
    decoded_pcm_sha256_match: bool | None
    timing_within_tolerance: bool
    duration_within_tolerance: bool
    timing_tolerance_seconds: Decimal
    duration_tolerance_seconds: Decimal
    passed: bool
    expected_bit_rate: int | None = None
    encode_bit_rate: int | None = None
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["timing_tolerance_seconds"] = str(self.timing_tolerance_seconds)
        value["duration_tolerance_seconds"] = str(self.duration_tolerance_seconds)
        value["warnings"] = list(self.warnings)
        return value


@dataclass(frozen=True, slots=True)
class AudioSignalAnalysis:
    """Final whole-track signal statistics parsed from an FFmpeg analysis log.

    ``clipping_detection`` records whether the clipped-sample count came from
    an explicit analyzer counter or was derived from the final ``astats``
    sample peak and peak count.  A full-scale sample (0 dBFS) is intentionally
    treated as clipping; an ebur128 intersample true peak above 0 dBTP is kept
    separate so copy and lossless policies can report it without pretending
    that decoded PCM samples were clipped.
    """

    integrated_lufs: Decimal | None
    loudness_range_lu: Decimal | None
    true_peak_dbfs: Decimal | None
    sample_peak_dbfs: Decimal | None
    peak_count: int | None
    clipped_samples: int | None
    nan_samples: int | None
    inf_samples: int | None
    denormal_samples: int | None
    clipping_detection: str

    @property
    def missing_fields(self) -> tuple[str, ...]:
        fields = (
            "integrated_lufs",
            "loudness_range_lu",
            "true_peak_dbfs",
            "sample_peak_dbfs",
            "peak_count",
            "clipped_samples",
            "nan_samples",
            "inf_samples",
            "denormal_samples",
        )
        return tuple(name for name in fields if getattr(self, name) is None)

    @property
    def complete(self) -> bool:
        return not self.missing_fields

    @property
    def has_non_finite_samples(self) -> bool:
        return (self.nan_samples or 0) > 0 or (self.inf_samples or 0) > 0

    @property
    def has_clipping(self) -> bool:
        return (self.clipped_samples or 0) > 0

    @property
    def has_denormals(self) -> bool:
        return (self.denormal_samples or 0) > 0

    @property
    def invalid_metric_fields(self) -> tuple[str, ...]:
        invalid: list[str] = []
        for name in (
            "integrated_lufs",
            "loudness_range_lu",
            "true_peak_dbfs",
            "sample_peak_dbfs",
        ):
            value = getattr(self, name)
            if value is None:
                continue
            # Negative infinity is the defined result for silence for
            # integrated loudness and peak measurements.  LRA, NaN and
            # positive infinity are never useful release-QC results.
            negative_infinity_is_silence = name != "loudness_range_lu"
            if (
                value.is_nan()
                or value == Decimal("Infinity")
                or (value == Decimal("-Infinity") and not negative_infinity_is_silence)
            ):
                invalid.append(name)
        return tuple(invalid)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for field in (
            "integrated_lufs",
            "loudness_range_lu",
            "true_peak_dbfs",
            "sample_peak_dbfs",
        ):
            if value[field] is not None:
                value[field] = str(value[field])
        value.update(
            {
                "complete": self.complete,
                "missing_fields": list(self.missing_fields),
                "has_non_finite_samples": self.has_non_finite_samples,
                "has_clipping": self.has_clipping,
                "has_denormals": self.has_denormals,
                "invalid_metric_fields": list(self.invalid_metric_fields),
            }
        )
        return value


@dataclass(frozen=True, slots=True)
class AudioSignalVerification:
    """Fail-closed source/encode signal-safety decision."""

    action: str
    strategy: str
    lossy_transcode: bool
    source_complete: bool
    encode_complete: bool
    source_true_peak_dbfs: Decimal | None
    encode_true_peak_dbfs: Decimal | None
    true_peak_increase_db: Decimal | None
    failures: tuple[str, ...]
    warnings: tuple[str, ...]
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for field in (
            "source_true_peak_dbfs",
            "encode_true_peak_dbfs",
            "true_peak_increase_db",
        ):
            if value[field] is not None:
                value[field] = str(value[field])
        value["failures"] = list(self.failures)
        value["warnings"] = list(self.warnings)
        return value


_FFMPEG_NUMBER = r"[+-]?(?:nan|inf(?:inity)?|(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
_LOG_PREFIX = r"(?:\[[^\]\r\n]+\]\s*)?"


def _summary_pattern(label: str, unit: str) -> re.Pattern[str]:
    return re.compile(
        rf"^\s*{_LOG_PREFIX}{label}\s*:\s*({_FFMPEG_NUMBER})\s*{unit}\s*$",
        re.IGNORECASE | re.MULTILINE,
    )


_INTEGRATED_LOUDNESS = _summary_pattern(r"I", r"LUFS")
_LOUDNESS_RANGE = _summary_pattern(r"LRA", r"LU")
_TRUE_PEAK = _summary_pattern(r"Peak", r"dBFS")
_SAMPLE_PEAK = _summary_pattern(r"Peak\s+level\s+dB", r"")
_PEAK_COUNT = _summary_pattern(r"Peak\s+count", r"")
_NAN_COUNT = _summary_pattern(r"Number\s+of\s+NaNs?", r"")
_INF_COUNT = _summary_pattern(r"Number\s+of\s+Infs?", r"")
_DENORMAL_COUNT = _summary_pattern(r"Number\s+of\s+denormals?", r"")
_EXPLICIT_CLIP_COUNT = re.compile(
    rf"^\s*{_LOG_PREFIX}(?:Number\s+of\s+)?(?:clipped\s+samples|"
    rf"clipping\s+count)\s*:\s*({_FFMPEG_NUMBER})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_CLIPPING_TIMES = re.compile(
    rf"\bclipping\s+({_FFMPEG_NUMBER})\s+times\b", re.IGNORECASE
)


def _last_decimal(pattern: re.Pattern[str], document: str) -> Decimal | None:
    matches = pattern.findall(document)
    if not matches:
        return None
    token = matches[-1]
    try:
        return Decimal(token)
    except InvalidOperation as exc:
        raise ValueError(f"invalid FFmpeg analysis number: {token!r}") from exc


def _count_or_none(value: Decimal | None, *, field: str) -> int | None:
    if value is None:
        return None
    if not value.is_finite() or value < 0:
        raise ValueError(f"FFmpeg {field} must be a finite non-negative count")
    # FFmpeg formats astats counters as decimal values.  They should be whole
    # numbers, but ceiling a fractional diagnostic count is safer than hiding
    # evidence due to an analyzer formatting quirk.
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def parse_audio_analysis(document: str | bytes) -> AudioSignalAnalysis:
    """Parse the final ebur128/astats results from a whole-track FFmpeg log.

    The anchored summary expressions deliberately ignore ebur128's rolling
    progress lines.  Taking the last matching astats value selects its final
    ``Overall`` block after any per-channel values.
    """

    text = (
        document.decode("utf-8", errors="replace")
        if isinstance(document, bytes)
        else document
    )
    integrated = _last_decimal(_INTEGRATED_LOUDNESS, text)
    loudness_range = _last_decimal(_LOUDNESS_RANGE, text)
    true_peak = _last_decimal(_TRUE_PEAK, text)
    sample_peak = _last_decimal(_SAMPLE_PEAK, text)
    peak_count = _count_or_none(_last_decimal(_PEAK_COUNT, text), field="peak count")
    nan_samples = _count_or_none(
        _last_decimal(_NAN_COUNT, text), field="NaN sample count"
    )
    inf_samples = _count_or_none(
        _last_decimal(_INF_COUNT, text), field="Inf sample count"
    )
    denormal_samples = _count_or_none(
        _last_decimal(_DENORMAL_COUNT, text), field="denormal sample count"
    )

    explicit_clipping = _last_decimal(_EXPLICIT_CLIP_COUNT, text)
    if explicit_clipping is None:
        explicit_clipping = _last_decimal(_CLIPPING_TIMES, text)
    if explicit_clipping is not None:
        clipped_samples = _count_or_none(
            explicit_clipping, field="clipped sample count"
        )
        clipping_detection = "explicit_counter"
    elif sample_peak is not None and (
        sample_peak == Decimal("-Infinity")
        or (sample_peak.is_finite() and sample_peak < 0)
    ):
        clipped_samples = 0
        clipping_detection = "below_full_scale"
    elif (
        sample_peak is not None
        and sample_peak.is_finite()
        and sample_peak >= 0
        and peak_count is not None
    ):
        clipped_samples = peak_count
        clipping_detection = "full_scale_peak_count"
    else:
        clipped_samples = None
        clipping_detection = "unknown"

    return AudioSignalAnalysis(
        integrated_lufs=integrated,
        loudness_range_lu=loudness_range,
        true_peak_dbfs=true_peak,
        sample_peak_dbfs=sample_peak,
        peak_count=peak_count,
        clipped_samples=clipped_samples,
        nan_samples=nan_samples,
        inf_samples=inf_samples,
        denormal_samples=denormal_samples,
        clipping_detection=clipping_detection,
    )


def _finite_decimal(value: Decimal | None) -> Decimal | None:
    return value if value is not None and value.is_finite() else None


# A lossy encode (and a DTS core extraction) decodes to different samples
# than its source, so it cannot inherit the source's clipping by PCM proof.
# Loud Blu-ray masters routinely touch full scale and carry intersample peaks
# above 0 dBTP, and a lossy codec moves those peaks by a few tenths of a dB:
# such findings are warnings.  The job stops only on damage the encode itself
# added.
#
# Full-scale samples: a decoded lossy stream is floating point, and astats
# counts the occasions the signal reaches its single maximum, so a loud
# master's encode reports a handful.  More than ten times the source's count
# and at least 1000 occasions is widespread new clipping, not a loud master.
LOSSY_NEW_CLIPPING_MINIMUM_SAMPLES = 1000
LOSSY_NEW_CLIPPING_SOURCE_FACTOR = 10
# Integrated loudness: a 7.1 to 5.1 downmix moves a whole film by well under
# 1.5 LU because the front channels dominate.  A shift above 3 LU (twice the
# acoustic power, or half of it) is a gain, channel-mapping or missing-channel
# defect.
LOSSY_MAXIMUM_LOUDNESS_SHIFT_LU = Decimal("3")
# A source quieter than this may legitimately gate to silence after encoding.
_AUDIBLE_SOURCE_LUFS = Decimal("-50")


def verify_audio_signal(
    source: AudioSignalAnalysis,
    encode: AudioSignalAnalysis,
    policy: EffectiveAudioPolicy,
    *,
    decoded_pcm_sha256_match: bool | None = None,
    maximum_lossy_true_peak_dbfs: Decimal = Decimal("0"),
    near_ceiling_dbfs: Decimal = Decimal("-1.0"),
    maximum_near_ceiling_increase_db: Decimal = Decimal("0.3"),
    maximum_loudness_shift_lu: Decimal = LOSSY_MAXIMUM_LOUDNESS_SHIFT_LU,
) -> AudioSignalVerification:
    """Validate whole-track audio signal safety for an effective output policy.

    Incomplete or invalid analyses and non-finite samples always fail.  Copy
    and FLAC may report source clipping as an inherited warning only when
    their complete decoded PCM SHA-256 values match; new, changed or unproven
    clipping remains a failure there.

    Policies without a PCM proof (lossy transcodes, DTS core extraction)
    report source clipping, true peaks above the ceiling and a near-ceiling
    true-peak rise as warnings.  They fail only on new damage: far more
    clipped samples than the source has (see
    ``LOSSY_NEW_CLIPPING_*``), an integrated loudness shift above
    ``maximum_loudness_shift_lu``, or a silent encode of an audible source.
    """

    if maximum_near_ceiling_increase_db < 0:
        raise ValueError("maximum true-peak increase must not be negative")
    if near_ceiling_dbfs > maximum_lossy_true_peak_dbfs:
        raise ValueError("near-ceiling threshold must not exceed the peak ceiling")
    if maximum_loudness_shift_lu <= 0:
        raise ValueError("maximum loudness shift must be positive")

    failures: list[str] = []
    warnings: list[str] = []
    pcm_proof_policy = policy.pcm_match_required
    inherited_clipping = (
        policy.pcm_match_required
        and decoded_pcm_sha256_match is True
        and source.has_clipping
        and encode.has_clipping
        and source.clipped_samples == encode.clipped_samples
    )
    for label, analysis in (("source", source), ("encode", encode)):
        if analysis.missing_fields:
            failures.append(
                f"{label} audio analysis is incomplete: "
                + ", ".join(analysis.missing_fields)
            )
        if analysis.invalid_metric_fields:
            failures.append(
                f"{label} audio analysis has invalid metrics: "
                + ", ".join(analysis.invalid_metric_fields)
            )
        if analysis.has_non_finite_samples:
            failures.append(
                f"{label} audio contains non-finite samples "
                f"(NaN={analysis.nan_samples or 0}, Inf={analysis.inf_samples or 0})"
            )
        if analysis.has_clipping and not inherited_clipping:
            message = (
                f"{label} audio contains {analysis.clipped_samples} clipped/full-scale samples"
            )
            if pcm_proof_policy:
                failures.append(message)
            else:
                warnings.append(message)
        if analysis.has_denormals:
            warnings.append(
                f"{label} audio contains {analysis.denormal_samples} denormal samples"
            )
    if inherited_clipping:
        warnings.append(
            "source and encode share "
            f"{source.clipped_samples} pre-existing clipped/full-scale samples; "
            "decoded PCM SHA-256 matches"
        )

    source_peak = _finite_decimal(source.true_peak_dbfs)
    encode_peak = _finite_decimal(encode.true_peak_dbfs)
    peak_increase = (
        encode_peak - source_peak
        if source_peak is not None and encode_peak is not None
        else None
    )
    lossy_transcode = policy.strategy == "lossy_transcode"
    if encode_peak is not None and encode_peak > maximum_lossy_true_peak_dbfs:
        warnings.append(
            f"encode true peak is {encode_peak} dBTP, above "
            f"{maximum_lossy_true_peak_dbfs} dBTP"
        )
    if source_peak is not None and source_peak > maximum_lossy_true_peak_dbfs:
        warnings.append(
            f"source true peak is {source_peak} dBTP, above "
            f"{maximum_lossy_true_peak_dbfs} dBTP"
        )
    if (
        lossy_transcode
        and source_peak is not None
        and source_peak >= near_ceiling_dbfs
        and peak_increase is not None
        and peak_increase > maximum_near_ceiling_increase_db
    ):
        warnings.append(
            f"lossy transcode increased near-ceiling true peak by "
            f"{peak_increase} dB (policy {maximum_near_ceiling_increase_db} dB)"
        )

    if not pcm_proof_policy:
        source_clipped = source.clipped_samples or 0
        encode_clipped = encode.clipped_samples or 0
        allowed_clipped = max(
            LOSSY_NEW_CLIPPING_MINIMUM_SAMPLES,
            LOSSY_NEW_CLIPPING_SOURCE_FACTOR * source_clipped,
        )
        if encode_clipped > allowed_clipped:
            failures.append(
                f"encode audio has {encode_clipped} clipped/full-scale samples, "
                f"far above the source's {source_clipped} (limit {allowed_clipped})"
            )
        source_loudness = _finite_decimal(source.integrated_lufs)
        encode_loudness = _finite_decimal(encode.integrated_lufs)
        if source_loudness is not None and encode_loudness is not None:
            shift = encode_loudness - source_loudness
            if abs(shift) > maximum_loudness_shift_lu:
                failures.append(
                    f"encode integrated loudness differs from the source by "
                    f"{shift} LU (limit {maximum_loudness_shift_lu} LU)"
                )
        elif (
            source_loudness is not None
            and source_loudness > _AUDIBLE_SOURCE_LUFS
            and encode.integrated_lufs == Decimal("-Infinity")
        ):
            failures.append("encode audio is silent while the source is audible")

    return AudioSignalVerification(
        action=policy.action,
        strategy=policy.strategy,
        lossy_transcode=lossy_transcode,
        source_complete=source.complete,
        encode_complete=encode.complete,
        source_true_peak_dbfs=source.true_peak_dbfs,
        encode_true_peak_dbfs=encode.true_peak_dbfs,
        true_peak_increase_db=peak_increase,
        failures=tuple(failures),
        warnings=tuple(warnings),
        passed=not failures,
    )


# ffprobe reports the bitrate a lossy stream's headers declare, which is not
# always the nominal preset value: a DTS "1536 kbps" frame (2013 bytes per 512
# samples at 48 kHz) reads back as 1509750 or 1509000 bit/s.  A wrong preset
# is off by a whole table step (640 against 448 kbps), far beyond 3 %.
AUDIO_BITRATE_TOLERANCE_RATIO = Decimal("0.03")
_EQUIVALENT_AUDIO_BIT_RATES: dict[tuple[str, int], frozenset[int]] = {
    ("dts", 1_536_000): frozenset({1_509_000, 1_509_750, 1_536_000}),
}


def audio_bit_rate_matches(codec: str, expected: int, reported: int) -> bool:
    """Whether a reported lossy bitrate is the expected preset's bitrate."""

    known = _EQUIVALENT_AUDIO_BIT_RATES.get((codec.casefold(), expected))
    if known is not None and reported in known:
        return True
    return abs(Decimal(reported - expected)) <= (
        Decimal(expected) * AUDIO_BITRATE_TOLERANCE_RATIO
    )


def verify_audio_output(
    source: AudioProbe,
    encode: AudioProbe,
    policy: EffectiveAudioPolicy,
    *,
    decoded_pcm_sha256_match: bool | None,
    join_slack_seconds: Decimal = Decimal(0),
) -> AudioVerification:
    """``join_slack_seconds``: the size of the gaps and overlaps at clip joins
    that the frame continuity check excused.  An encode lays the samples end
    to end, so its length may differ from the source's timeline by that much;
    the start and the sample count keep their own tolerances."""
    comparison = compare_audio_probes(source, encode)
    expected_codec = source.codec if policy.action == "copy" else policy.codec_name
    expected_sample_rate = (
        source.sample_rate if policy.sample_rate is None else policy.sample_rate
    )
    expected_channels = source.channels if policy.channels is None else policy.channels
    codec_match = encode.codec.casefold() == expected_codec.casefold()
    expected_bit_rate = (
        policy.bitrate_kbps * 1000 if policy.bitrate_kbps is not None else None
    )
    warnings: list[str] = []
    if expected_bit_rate is None:
        bitrate_match = True
    elif encode.bit_rate is None:
        # A missing header value is a measurement gap, not a wrong encode:
        # the codec, channels, sample rate and timing are still checked.
        bitrate_match = True
        warnings.append(
            f"encoded audio bitrate is not reported; expected {expected_bit_rate} bit/s"
        )
    else:
        bitrate_match = audio_bit_rate_matches(
            policy.codec_name, expected_bit_rate, encode.bit_rate
        )
    sample_rate_match = encode.sample_rate == expected_sample_rate
    channels_match = encode.channels == expected_channels
    if (
        not channels_match
        and getattr(policy, "strategy", None) == "dts_core_extract"
        and source.channels == 7
        and encode.channels in {6, 7}
    ):
        # The core of a 6.1 DTS-HD MA is plain 5.1 or DTS-ES with its own
        # back-centre channel; both are what the disc holds.
        channels_match = True
        expected_channels = encode.channels
    if policy.pcm_match_required:
        # Some Blu-ray PCM streams do not carry a channel-layout label even
        # though their channel count and decoded samples are unambiguous.  A
        # missing source label must not make an otherwise bit-identical FLAC
        # transcode fail.  When the source does declare a layout, keep
        # requiring the encoded track to preserve it.
        channel_layout_compatible = (
            source.channel_layout is None or comparison.channel_layout_match
        )
        target_structure_match = (
            codec_match
            and comparison.sample_rate_match
            and comparison.channels_match
            and channel_layout_compatible
        )
    else:
        target_structure_match = (
            codec_match and bitrate_match and sample_rate_match and channels_match
        )
    tolerance = (
        Decimal(1) / Decimal(expected_sample_rate)
        if policy.pcm_match_required
        else audio_timing_tolerance(policy.action, expected_sample_rate)
    )
    timing_match = abs(comparison.delay_seconds) <= tolerance
    # Lossy source and target codecs can independently round their container
    # endpoints by one codec frame.  Allow two target frames for the duration
    # delta while retaining the stricter one-frame start-time check.  Matroska
    # timestamps are commonly rounded to milliseconds, so lossless outputs use
    # a bounded 1 ms endpoint tolerance instead of the sub-millisecond
    # one-sample start-time tolerance.
    duration_tolerance = (
        Decimal("0.001") if policy.pcm_match_required else tolerance * Decimal(2)
    ) + max(join_slack_seconds, Decimal(0))
    duration_match = (
        comparison.duration_delta_seconds is not None
        and abs(comparison.duration_delta_seconds) <= duration_tolerance
    )
    pcm_gate = (
        decoded_pcm_sha256_match is True
        if policy.pcm_match_required
        else decoded_pcm_sha256_match is None
    )
    passed = target_structure_match and timing_match and pcm_gate and duration_match
    return AudioVerification(
        verification_mode=policy.verification_mode,
        expected_codec=expected_codec,
        expected_sample_rate=expected_sample_rate,
        expected_channels=expected_channels,
        codec_match=codec_match,
        bitrate_match=bitrate_match,
        sample_rate_match=sample_rate_match,
        channels_match=channels_match,
        target_structure_match=target_structure_match,
        decoded_pcm_sha256_required=policy.pcm_match_required,
        decoded_pcm_sha256_match=decoded_pcm_sha256_match,
        timing_within_tolerance=timing_match,
        duration_within_tolerance=duration_match,
        timing_tolerance_seconds=tolerance,
        duration_tolerance_seconds=duration_tolerance,
        passed=passed,
        expected_bit_rate=expected_bit_rate,
        encode_bit_rate=encode.bit_rate,
        warnings=tuple(warnings),
    )


MAX_SPECTRUM_WINDOW_SECONDS = Decimal("300")


@dataclass(frozen=True, slots=True)
class SpectrumWindow:
    index: int
    start_seconds: Decimal
    duration_seconds: Decimal
    height: int


def plan_spectrum_windows(
    duration_seconds: Decimal,
    *,
    height: int = 2160,
    max_window_seconds: Decimal = MAX_SPECTRUM_WINDOW_SECONDS,
) -> tuple[SpectrumWindow, ...]:
    """Split a whole track into equally sized, bounded-memory spectrum windows."""
    if duration_seconds <= 0:
        raise ValueError("spectrum duration must be positive")
    if height < 1:
        raise ValueError("spectrum height must be positive")
    if max_window_seconds <= 0:
        raise ValueError("maximum spectrum window must be positive")
    count = int(
        (duration_seconds / max_window_seconds).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    while True:
        if count > height:
            raise ValueError("spectrum has more windows than vertical pixels")
        base_height, extra_pixels = divmod(height, count)
        tallest_window = base_height + (1 if extra_pixels else 0)
        tallest_duration = duration_seconds * Decimal(tallest_window) / Decimal(height)
        if tallest_duration <= max_window_seconds:
            break
        count += 1
    windows: list[SpectrumWindow] = []
    start = Decimal(0)
    for index in range(count):
        window_height = base_height + (1 if index < extra_pixels else 0)
        window_duration = (
            duration_seconds - start
            if index == count - 1
            else duration_seconds * Decimal(window_height) / Decimal(height)
        )
        windows.append(
            SpectrumWindow(
                index=index,
                start_seconds=start,
                duration_seconds=window_duration,
                height=window_height,
            )
        )
        start += window_duration
    return tuple(windows)


def parse_audio_frame_continuity(
    document: Path | str | bytes | Mapping[str, Any],
) -> AudioFrameContinuity:
    """Parse a complete decoded-audio frame walk into a normalized cursor.

    The ffprobe document must contain exactly one selected stream and its
    ``nb_read_frames`` count.  This makes a truncated ``frames`` array invalid
    rather than treating its last decoded frame as the real track endpoint.
    Give a long track as its file: only then is it read frame by frame.
    """

    raw = load_probe(document, "frames")
    if not isinstance(raw, Mapping):
        raise ValueError("audio frame evidence must be a JSON object")
    streams_value = raw.get("streams")
    if not isinstance(streams_value, list):
        raise ValueError("audio frame evidence has no selected stream")
    streams = [
        item
        for item in streams_value
        if isinstance(item, Mapping) and item.get("codec_type") in (None, "audio")
    ]
    if len(streams) != 1:
        raise ValueError("audio frame evidence must contain one selected stream")
    stream = streams[0]
    frames = raw.get("frames")
    if not is_row_list(frames) or not frames:
        raise ValueError("audio frame evidence is empty or malformed")
    counted_frames = _strict_optional_int(stream.get("nb_read_frames"))
    if counted_frames is None or counted_frames != len(frames):
        raise ValueError("audio frame evidence is incomplete: frame count mismatch")

    stream_index = _strict_optional_int(stream.get("index"))
    stream_sample_rate = _strict_optional_int(stream.get("sample_rate"))
    if stream_sample_rate is None or stream_sample_rate <= 0:
        raise ValueError("audio frame stream sample rate must be positive")
    time_base_text = str(stream.get("time_base", ""))
    time_base_seconds = _parse_positive_time_base(time_base_text)
    # Each timestamp may be off by up to one tick, so the step between two of
    # them by up to two.  Measured on Clementine (2019, MKV remux, DTS-HD MA
    # in a 1 ms time base): the 529 900 frame timestamps scatter between
    # -1.667 and +0.333 ms around the exact sample timeline without drift, so
    # consecutive steps differ by up to 1.333 ms (64 samples) although not a
    # sample is missing.  A lost or added frame (512+ samples) stays far above.
    timestamp_tolerance_samples = int(
        (
            AUDIO_TIMESTAMP_TOLERANCE_TICKS
            * time_base_seconds
            * Decimal(stream_sample_rate)
        ).to_integral_value(rounding=ROUND_CEILING)
    )

    first_pts: Decimal | None = None
    last_pts: Decimal | None = None
    previous_end_cursor: int | None = None
    total_samples = 0
    gap_count = 0
    overlap_count = 0
    maximum_gap_samples = 0
    maximum_overlap_samples = 0
    discontinuity_indexes: list[int] = []
    discontinuities: list[AudioDiscontinuity] = []
    last_frame_samples = 0
    frames_without_rate = 0
    for index, frame in enumerate(frames):
        if not isinstance(frame, Mapping):
            raise ValueError(f"audio frame {index} is malformed")
        if frame.get("media_type") not in (None, "audio"):
            raise ValueError("audio frame evidence contains a non-audio frame")
        frame_stream_index = _strict_optional_int(frame.get("stream_index"))
        if (
            stream_index is not None
            and frame_stream_index is not None
            and frame_stream_index != stream_index
        ):
            raise ValueError("audio frame evidence contains another stream")
        reported_rate = frame.get("sample_rate")
        if reported_rate is None:
            frames_without_rate += 1
        elif _strict_optional_int(reported_rate) != stream_sample_rate:
            raise ValueError(f"audio frame {index} sample rate changed or is missing")
        frame_samples = _strict_optional_int(frame.get("nb_samples"))
        if frame_samples is None or frame_samples <= 0:
            raise ValueError(f"audio frame {index} has no positive sample count")
        pts = _decimal_or_none(frame.get("pts_time"))
        if pts is None:
            pts = _decimal_or_none(frame.get("best_effort_timestamp_time"))
        if pts is None or not pts.is_finite():
            raise ValueError(f"audio frame {index} has no finite presentation PTS")
        if first_pts is None:
            first_pts = pts
        normalized_pts = pts - first_pts
        cursor_decimal = normalized_pts * Decimal(stream_sample_rate)
        cursor = int(cursor_decimal.to_integral_value(rounding=ROUND_HALF_UP))
        if previous_end_cursor is not None:
            delta = cursor - previous_end_cursor
            if delta > timestamp_tolerance_samples:
                gap_count += 1
                maximum_gap_samples = max(maximum_gap_samples, delta)
            elif delta < -timestamp_tolerance_samples:
                overlap_count += 1
                maximum_overlap_samples = max(maximum_overlap_samples, -delta)
            if abs(delta) > timestamp_tolerance_samples:
                if len(discontinuity_indexes) < _MAX_REPORTED_AUDIO_DISCONTINUITIES:
                    discontinuity_indexes.append(index)
                if len(discontinuities) < _MAX_RECORDED_AUDIO_DISCONTINUITIES:
                    discontinuities.append(AudioDiscontinuity(normalized_pts, delta))
        previous_end_cursor = cursor + frame_samples
        total_samples += frame_samples
        last_pts = pts
        last_frame_samples = frame_samples

    # Either ffprobe reports every frame's rate or none (older ffprobe); a
    # partly reported walk is not trustworthy evidence.
    if 0 < frames_without_rate < len(frames):
        raise ValueError("audio frame sample rate is missing for some frames")
    assert first_pts is not None and last_pts is not None
    normalized_end = (
        last_pts - first_pts + Decimal(last_frame_samples) / Decimal(stream_sample_rate)
    )
    if normalized_end <= 0:
        raise ValueError("audio frame evidence has no positive normalized endpoint")
    return AudioFrameContinuity(
        codec=str(stream.get("codec_name", "unknown")),
        sample_rate=stream_sample_rate,
        time_base=time_base_text,
        frame_count=len(frames),
        first_pts_seconds=first_pts,
        last_pts_seconds=last_pts,
        normalized_end_seconds=normalized_end,
        total_samples=total_samples,
        timestamp_tolerance_samples=timestamp_tolerance_samples,
        gap_count=gap_count,
        overlap_count=overlap_count,
        maximum_gap_samples=maximum_gap_samples,
        maximum_overlap_samples=maximum_overlap_samples,
        discontinuity_frame_indexes=tuple(discontinuity_indexes),
        frame_sample_rates_reported=frames_without_rate == 0,
        discontinuities=tuple(discontinuities),
    )


def _split_join_discontinuities(
    evidence: AudioFrameContinuity,
    join_seconds: tuple[Decimal, ...],
    *,
    window_seconds: Decimal,
    maximum_seconds: Decimal,
    title_offset_seconds: Decimal = Decimal(0),
) -> tuple[int, tuple[AudioDiscontinuity, ...]]:
    """Count the discontinuities a clip join does not explain.

    Returns that count and the excused join discontinuities.  A discontinuity
    beyond the recorded ones has no position, so it is never excused.
    """

    maximum_samples = maximum_seconds * Decimal(evidence.sample_rate)
    excused: list[AudioDiscontinuity] = []
    for item in evidence.discontinuities:
        if abs(item.delta_samples) <= maximum_samples and any(
            abs(item.position_seconds + title_offset_seconds - join) <= window_seconds
            for join in join_seconds
        ):
            excused.append(item)
    total = evidence.gap_count + evidence.overlap_count
    return total - len(excused), tuple(excused)


def compare_audio_frame_continuity(
    source: AudioFrameContinuity,
    encoded: AudioFrameContinuity,
    policy: EffectiveAudioPolicy,
    *,
    join_seconds: tuple[Decimal, ...] = (),
    join_window_seconds: Decimal = AUDIO_JOIN_WINDOW_SECONDS,
    maximum_join_discontinuity_seconds: Decimal = (
        AUDIO_MAXIMUM_JOIN_DISCONTINUITY_SECONDS
    ),
    source_title_offset_seconds: Decimal = Decimal(0),
    encoded_title_offset_seconds: Decimal = Decimal(0),
) -> AudioFrameContinuityVerdict:
    """Compare normalized decoded sample counts and endpoints under policy.

    ``join_seconds`` are the clip joins of a multi-clip playlist.  A gap or
    overlap at a join (see ``AUDIO_JOIN_WINDOW_SECONDS``) is recorded but does
    not fail; the endpoint tolerance grows by the size of those join
    discontinuities, because an encoder may close a join gap instead of
    keeping it.  The decoded total sample count keeps its codec tolerance:
    lost or invented sound still fails.

    ``source_title_offset_seconds`` and ``encoded_title_offset_seconds`` are
    where each side's first audio frame sits on the title's timeline (its
    first packet minus the video's start in the same file).
    """

    joins = tuple(sorted(set(join_seconds)))
    source_unexcused, source_excused = _split_join_discontinuities(
        source,
        joins,
        window_seconds=join_window_seconds,
        maximum_seconds=maximum_join_discontinuity_seconds,
        title_offset_seconds=source_title_offset_seconds,
    )
    encoded_unexcused, encoded_excused = _split_join_discontinuities(
        encoded,
        joins,
        window_seconds=join_window_seconds,
        maximum_seconds=maximum_join_discontinuity_seconds,
        title_offset_seconds=encoded_title_offset_seconds,
    )
    join_slack_seconds = sum(
        (
            Decimal(abs(item.delta_samples)) / Decimal(evidence.sample_rate)
            for evidence, excused in (
                (source, source_excused),
                (encoded, encoded_excused),
            )
            for item in excused
        ),
        Decimal(0),
    )
    source_sample_duration = Decimal(source.total_samples) / Decimal(source.sample_rate)
    expected_encoded_samples = int(
        (source_sample_duration * Decimal(encoded.sample_rate)).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )
    total_sample_delta = encoded.total_samples - expected_encoded_samples
    normalized_end_delta = (
        encoded.normalized_end_seconds - source.normalized_end_seconds
    )
    tolerance_seconds = (
        Decimal("0.001")
        if policy.pcm_match_required
        else audio_timing_tolerance(policy.action, encoded.sample_rate) * Decimal(2)
    )
    tolerance_samples = int(
        (tolerance_seconds * Decimal(encoded.sample_rate)).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    sample_count_match = abs(total_sample_delta) <= tolerance_samples
    endpoint_tolerance = tolerance_seconds + join_slack_seconds
    endpoint_match = abs(normalized_end_delta) <= endpoint_tolerance
    passed = (
        source_unexcused == 0
        and encoded_unexcused == 0
        and sample_count_match
        and endpoint_match
    )
    return AudioFrameContinuityVerdict(
        action=policy.action,
        source_continuous=source.continuous,
        encoded_continuous=encoded.continuous,
        source_sample_rate=source.sample_rate,
        encoded_sample_rate=encoded.sample_rate,
        expected_encoded_samples=expected_encoded_samples,
        encoded_total_samples=encoded.total_samples,
        total_sample_delta=total_sample_delta,
        normalized_end_delta_seconds=normalized_end_delta,
        tolerance_samples=tolerance_samples,
        tolerance_seconds=tolerance_seconds,
        total_samples_within_tolerance=sample_count_match,
        normalized_end_within_tolerance=endpoint_match,
        passed=passed,
        source_unexcused_discontinuities=source_unexcused,
        encoded_unexcused_discontinuities=encoded_unexcused,
        excused_join_discontinuities=len(source_excused) + len(encoded_excused),
        join_slack_seconds=join_slack_seconds,
        endpoint_tolerance_seconds=endpoint_tolerance,
        join_seconds=joins,
    )


def _parse_positive_time_base(value: str) -> Decimal:
    parts = value.split("/", 1)
    if len(parts) != 2:
        raise ValueError("audio frame stream time base is missing or malformed")
    try:
        numerator = Decimal(parts[0])
        denominator = Decimal(parts[1])
    except InvalidOperation as exc:
        raise ValueError("audio frame stream time base is malformed") from exc
    if (
        not numerator.is_finite()
        or not denominator.is_finite()
        or numerator <= 0
        or denominator <= 0
    ):
        raise ValueError("audio frame stream time base must be finite and positive")
    return numerator / denominator


def parse_audio_probe(document: Path | str | bytes | Mapping[str, Any]) -> AudioProbe:
    raw = load_probe(document, "packets")
    streams = [
        item
        for item in raw.get("streams", [])
        if item.get("codec_type") in (None, "audio")
    ]
    if len(streams) != 1:
        raise ValueError("audio probe must contain exactly one selected stream")
    item = streams[0]
    try:
        sample_rate = int(item["sample_rate"])
        channels = int(item["channels"])
    except (KeyError, TypeError, ValueError) as exc:
        # Callers translate ValueError into a reviewable QC result; a missing
        # ffprobe field must not surface as an unclassified worker failure.
        raise ValueError(
            "audio probe stream has no usable sample_rate and channels"
        ) from exc
    if sample_rate <= 0:
        raise ValueError("audio probe sample rate must be positive")
    stream_start = _decimal_or_none(item.get("start_time"))
    packet_duration, packet_start, packet_count = _packet_tail_duration(raw, item)
    # The first packet is where the sound starts.  ffprobe's stream start_time
    # in a multi-stream MKV is the container's start whenever the stream's
    # first packet lies past its probe window: Taffin 1988's audio starts at
    # 11.011 s but its start_time read 0, a false -11 s delay (4.1.1 and
    # older).  start_time only stands in when no packets were read.
    start_time = (
        packet_start
        if packet_start is not None
        else stream_start
        if stream_start is not None
        else Decimal(0)
    )
    stream_duration = _decimal_or_none(item.get("duration"))
    sample_count = _optional_int(item.get("nb_samples"))
    if sample_count is not None and sample_count < 0:
        raise ValueError("audio probe sample count must not be negative")

    # Packet evidence is authoritative whenever the command returned packets.
    # A stream-level sample count or duration remains a track-specific fallback
    # for legacy/foreign probe documents, but the multiplexed container duration
    # must never stand in for an audio track that ended early.
    if packet_duration is not None:
        duration = packet_duration - start_time
        duration_evidence = "complete_packet_tail"
    elif sample_count is not None:
        duration = Decimal(sample_count) / Decimal(sample_rate)
        duration_evidence = "stream_sample_count"
    else:
        duration = stream_duration
        duration_evidence = "stream_duration" if duration is not None else None
    if duration is not None and (not duration.is_finite() or duration <= 0):
        raise ValueError("audio track duration must be finite and positive")
    return AudioProbe(
        codec=str(item.get("codec_name", "unknown")),
        profile=_optional_str(item.get("profile")),
        bit_rate=_optional_int(item.get("bit_rate")),
        sample_rate=sample_rate,
        channels=channels,
        channel_layout=item.get("channel_layout"),
        sample_count=sample_count,
        start_time=start_time,
        duration=duration,
        bits_per_raw_sample=_optional_int(item.get("bits_per_raw_sample")),
        duration_evidence=duration_evidence,
        packet_count=packet_count,
    )


_MAX_UNTIMED_PACKET_RUN = 16


def _packet_tail_duration(
    raw: Mapping[str, Any], stream: Mapping[str, Any]
) -> tuple[Decimal | None, Decimal | None, int | None]:
    """Return the absolute selected-audio packet tail and first packet PTS.

    ``audio_probe_command`` asks ffprobe both to emit every selected packet and
    to count the packets it read.  Requiring those counts to agree prevents a
    partial/truncated JSON document from being accepted as whole-track tail
    evidence.
    """

    packets_value = raw.get("packets")
    if packets_value is None:
        return None, None, None
    if not is_row_list(packets_value) or not packets_value:
        raise ValueError("audio packet-tail evidence is empty or malformed")
    packet_count = _optional_int(stream.get("nb_read_packets"))
    if packet_count is None or packet_count != len(packets_value):
        raise ValueError(
            "audio packet-tail evidence is incomplete: packet count mismatch"
        )

    stream_index = _optional_int(stream.get("index"))
    first_pts: Decimal | None = None
    last_end: Decimal | None = None
    fallback_duration: Decimal | None = None
    untimed_run = 0
    for index, packet in enumerate(packets_value):
        if not isinstance(packet, Mapping):
            raise ValueError(f"audio packet {index} is malformed")
        packet_stream_index = _optional_int(packet.get("stream_index"))
        if (
            stream_index is not None
            and packet_stream_index is not None
            and packet_stream_index != stream_index
        ):
            raise ValueError("audio packet-tail evidence contains another stream")
        pts = _decimal_or_none(packet.get("pts_time"))
        if pts is None:
            pts = _decimal_or_none(packet.get("dts_time"))
        if pts is None and 0 < index < len(packets_value) - 1:
            # Matroska lacing can leave a packet inside a TrueHD track without
            # a timestamp; its timed neighbours already bound the tail.
            untimed_run += 1
            if untimed_run <= _MAX_UNTIMED_PACKET_RUN:
                continue
        untimed_run = 0
        packet_duration = _decimal_or_none(packet.get("duration_time"))
        if packet_duration is None:
            # FFmpeg 5.1 (Debian 12) prints no packet duration for TrueHD:
            # its access units are evenly spaced, so the mean spacing of the
            # timestamps stands in (it only moves the very last endpoint).
            if fallback_duration is None:
                fallback_duration = _mean_packet_spacing(packets_value)
                if fallback_duration is None:
                    raise ValueError(
                        f"audio packet {index} has no finite endpoint evidence"
                    )
            packet_duration = fallback_duration
        if (
            pts is None
            or packet_duration is None
            or not pts.is_finite()
            or not packet_duration.is_finite()
            or packet_duration < 0
        ):
            raise ValueError(f"audio packet {index} has no finite endpoint evidence")
        packet_end = pts + packet_duration
        first_pts = pts if first_pts is None else min(first_pts, pts)
        last_end = packet_end if last_end is None else max(last_end, packet_end)
    assert first_pts is not None and last_end is not None
    return last_end, first_pts, packet_count


def _mean_packet_spacing(packets: Iterable[Any]) -> Decimal | None:
    """The mean timestamp step of a packet list, or ``None`` without two.

    A packet without a timestamp still occupies its place in the step count.
    """

    count = timed = 0
    lowest = highest = Decimal(0)
    for packet in packets:
        if not isinstance(packet, Mapping):
            return None
        value = _decimal_or_none(packet.get("pts_time"))
        if value is None:
            value = _decimal_or_none(packet.get("dts_time"))
        count += 1
        if value is None:
            continue
        if not value.is_finite():
            return None
        lowest = value if not timed else min(lowest, value)
        highest = value if not timed else max(highest, value)
        timed += 1
    if timed < 2:
        return None
    spacing = (highest - lowest) / (count - 1)
    return spacing if spacing > 0 else None


def _decimal_or_none(value: Any) -> Decimal | None:
    return None if value in (None, "N/A") else Decimal(str(value))


def _optional_int(value: Any) -> int | None:
    try:
        return None if value in (None, "N/A", "") else int(value)
    except (TypeError, ValueError):
        return None


def _strict_optional_int(value: Any) -> int | None:
    """Parse ffprobe integer scalars without accepting bools or floats."""

    if value in (None, "N/A", ""):
        return None
    if isinstance(value, bool):
        raise ValueError("boolean is not valid integer audio-frame evidence")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    raise ValueError("audio-frame integer evidence is malformed")


def _optional_str(value: Any) -> str | None:
    return None if value in (None, "N/A", "", "unknown") else str(value)


def compare_audio_probes(source: AudioProbe, encoded: AudioProbe) -> AudioComparison:
    count_delta = None
    if source.sample_count is not None and encoded.sample_count is not None:
        count_delta = encoded.sample_count - source.sample_count
    duration_delta = None
    if source.duration is not None and encoded.duration is not None:
        duration_delta = encoded.duration - source.duration
    return AudioComparison(
        sample_rate_match=source.sample_rate == encoded.sample_rate,
        channels_match=source.channels == encoded.channels,
        channel_layout_match=source.channel_layout == encoded.channel_layout,
        sample_count_delta=count_delta,
        delay_seconds=encoded.start_time - source.start_time,
        duration_delta_seconds=duration_delta,
    )


def audio_probe_command(
    path: Path, stream: int = 0, *, ffprobe: str = "ffprobe"
) -> list[str]:
    return [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        f"a:{stream}",
        "-count_packets",
        "-show_packets",
        "-show_entries",
        "stream=index,codec_type,codec_name,profile,bit_rate,sample_rate,channels,channel_layout,nb_samples,nb_read_packets,start_time,duration,bits_per_raw_sample:packet=stream_index,pts_time,dts_time,duration_time",
        "-of",
        "json=compact=1",
        str(path),
    ]


def audio_frame_continuity_probe_command(
    path: Path,
    stream: int = 0,
    *,
    input_codec: str = "unknown",
    ffprobe: str = "ffprobe",
) -> list[str]:
    """Decode and report every selected audio frame with cursor evidence."""

    return [
        ffprobe,
        "-v",
        "error",
        *audio_decode_input_args(input_codec),
        "-select_streams",
        f"a:{stream}",
        "-count_frames",
        "-show_frames",
        "-show_streams",
        "-show_entries",
        "stream=index,codec_type,codec_name,sample_rate,time_base,nb_read_frames:frame=media_type,stream_index,pts_time,best_effort_timestamp_time,nb_samples,sample_rate",
        "-of",
        "json=compact=1",
        str(path),
    ]


def pcm_hash_command(
    path: Path,
    stream: int = 0,
    *,
    input_codec: str = "unknown",
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    """Hash canonical decoded PCM without depending on decoder frame boundaries.

    FFmpeg's ``framemd5`` output also records packet sizes, timestamps and frame
    boundaries.  Those can legitimately differ after a lossless FLAC transcode
    even when every decoded sample is identical.  The hash muxer instead hashes
    the canonical signed 32-bit PCM payload directly and emits only a tiny
    SHA-256 record, so a feature-length multichannel track never has to be
    materialized as raw PCM on disk.
    """
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        *audio_decode_input_args(input_codec),
        "-i",
        str(path),
        "-map",
        f"0:a:{stream}",
        "-c:a",
        "pcm_s32le",
        "-f",
        "hash",
        "-hash",
        "sha256",
        "-",
    ]


def analysis_command(
    path: Path,
    stream: int,
    log_path: Path,
    *,
    input_codec: str = "unknown",
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "info",
        *audio_decode_input_args(input_codec),
        "-i",
        str(path),
        "-map",
        f"0:a:{stream}",
        "-af",
        "ebur128=peak=true,astats=metadata=1:reset=0,aphasemeter=video=0:phasing=1",
        "-f",
        "null",
        "-",
    ]


def spectrum_command(
    path: Path,
    stream: int,
    output_path: Path,
    *,
    start_seconds: Decimal,
    duration_seconds: Decimal,
    width: int = 3840,
    height: int = 2160,
    input_codec: str = "unknown",
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    if width < 320 or height < 1:
        raise ValueError("spectrum image is too small")
    if start_seconds < 0:
        raise ValueError("spectrum start must not be negative")
    if not 0 < duration_seconds <= MAX_SPECTRUM_WINDOW_SECONDS:
        raise ValueError("spectrum window must be between 0 and 300 seconds")
    # Fixed scale/legend settings are shared by source and encode for visual parity.
    filter_value = (
        f"[0:a:{stream}]showspectrumpic=s={width}x{height}:legend=0:"
        "color=intensity:scale=log:fscale=log:win_func=blackman:"
        "orientation=horizontal,format=rgb48be[spectrum]"
    )
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "warning",
        "-ss",
        str(start_seconds),
        "-t",
        str(duration_seconds),
        *audio_decode_input_args(input_codec),
        "-i",
        str(path),
        "-filter_complex",
        filter_value,
        "-map",
        "[spectrum]",
        "-an",
        "-frames:v",
        "1",
        "-c:v",
        "png",
        "-pix_fmt",
        "rgb48be",
        "-compression_level",
        "6",
        "-update",
        "1",
        "-y",
        str(output_path),
    ]


def spectrum_stitch_command(
    inputs: tuple[Path, ...],
    output_path: Path,
    *,
    ffmpeg: str = "ffmpeg",
) -> list[str]:
    if not inputs:
        raise ValueError("at least one spectrum window is required")
    command = [ffmpeg, "-hide_banner", "-nostdin", "-v", "warning"]
    for path in inputs:
        command.extend(("-i", str(path)))
    if len(inputs) == 1:
        filter_value = "[0:v:0]format=rgb48be[spectrum]"
    else:
        labels = "".join(f"[{index}:v:0]" for index in range(len(inputs)))
        filter_value = f"{labels}vstack=inputs={len(inputs)},format=rgb48be[spectrum]"
    command.extend(
        (
            "-filter_complex",
            filter_value,
            "-map",
            "[spectrum]",
            "-an",
            "-frames:v",
            "1",
            "-c:v",
            "png",
            "-pix_fmt",
            "rgb48be",
            "-compression_level",
            "6",
            "-update",
            "1",
            "-y",
            str(output_path),
        )
    )
    return command


def flac_encode_args(*, compression_level: int = 8) -> list[str]:
    if not 0 <= compression_level <= 12:
        raise ValueError("FLAC compression level must be between 0 and 12")
    return ["-c:a", "flac", "-compression_level", str(compression_level)]
