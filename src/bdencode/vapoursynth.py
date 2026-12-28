"""Deterministic VapourSynth reference scripts for headless operation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any


class SourceFilter(StrEnum):
    # L-SMASH indexes the container's packets (about 90 s for a 60 GB UHD
    # reference); BestSource decodes every frame for its index (about 45 min).
    # Both deliver bit-identical pictures for the same frame numbers.
    LSMAS = "lsmas"
    BESTSOURCE = "bestsource"


# L-SMASH-Works can hand back a stale picture for the first seek of a new
# source instance when that seek lands on or beside a keyframe; every later
# seek is exact.  Measured on Taffin (1988, multi-clip AVC): a single-frame
# read of keyframe 66334 returned the black opening picture (Y 16.0), while the
# same frame read after any earlier request matched a linear decode (Y 111.98).
# A frame read on its own therefore decodes from this many frames earlier and
# keeps only the last; a sample script spends its first seek on a discarded
# frame this far before its first window.
LSMAS_FIRST_SEEK_PREROLL_FRAMES = 8
LSMAS_SAMPLE_WARMUP_DISTANCE = 24


def reference_frame_preroll(frame: int) -> tuple[int, str]:
    """Return the vspipe start frame and the FFmpeg filter that keeps ``frame``.

    vspipe decodes from up to ``LSMAS_FIRST_SEEK_PREROLL_FRAMES`` earlier, so
    the instance's first seek never serves the requested picture.
    """

    if type(frame) is not int or frame < 0:
        raise ValueError("the frame index must be a non-negative integer")
    start = max(0, frame - LSMAS_FIRST_SEEK_PREROLL_FRAMES)
    return start, f"select=eq(n\\,{frame - start})"


class TemporalFilter(StrEnum):
    PROGRESSIVE = "progressive"
    IVTC_TFF = "ivtc_tff"
    IVTC_BFF = "ivtc_bff"
    BWDIF_TFF = "bwdif_tff"
    BWDIF_BFF = "bwdif_bff"
    HYBRID_SAFE_BOB_TFF = "hybrid_safe_bob_tff"
    HYBRID_SAFE_BOB_BFF = "hybrid_safe_bob_bff"


@dataclass(frozen=True, slots=True)
class Crop:
    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0

    def __post_init__(self) -> None:
        values = tuple(asdict(self).values())
        if any(
            isinstance(value, bool) or not isinstance(value, int) for value in values
        ):
            raise ValueError("4:2:0 crop values must be integers")
        if any(value < 0 or value % 2 for value in values):
            raise ValueError("4:2:0 crop values must be non-negative even integers")

    @classmethod
    def from_detected_borders(
        cls,
        *,
        left: int = 0,
        top: int = 0,
        right: int = 0,
        bottom: int = 0,
        safety: int = 0,
    ) -> Crop:
        """Round measured borders inward to a safe 4:2:0 crop."""

        values = (left, top, right, bottom, safety)
        if any(
            isinstance(value, bool) or not isinstance(value, int) for value in values
        ):
            raise ValueError("detected borders and safety must be integers")
        if any(value < 0 for value in values):
            raise ValueError("detected borders and safety cannot be negative")

        def safe(value: int) -> int:
            return (max(0, value - safety) // 2) * 2

        return cls(safe(left), safe(top), safe(right), safe(bottom))

    @property
    def enabled(self) -> bool:
        return any(asdict(self).values())

    def output_dimensions(self, width: int, height: int) -> tuple[int, int]:
        if (
            isinstance(width, bool)
            or isinstance(height, bool)
            or not isinstance(width, int)
            or not isinstance(height, int)
            or width <= 0
            or height <= 0
        ):
            raise ValueError("source dimensions must be positive integers")
        if width % 2 or height % 2:
            raise ValueError("4:2:0 source dimensions must be even")
        output_width = width - self.left - self.right
        output_height = height - self.top - self.bottom
        if output_width < 16 or output_height < 16:
            raise ValueError("crop must leave even dimensions of at least 16 pixels")
        if output_width % 2 or output_height % 2:
            raise ValueError("4:2:0 cropped dimensions must be even")
        return output_width, output_height


@dataclass(frozen=True, slots=True)
class ReferenceScriptPlan:
    source: Path
    cache_path: Path
    script_path: Path
    track: int = 0
    temporal_filter: TemporalFilter = TemporalFilter.PROGRESSIVE
    crop: Crop = Crop()
    output_width: int | None = None
    output_height: int | None = None
    decoder_threads: int = 0
    # Optional (start_frame, frame_count) windows on the finished timeline.  A
    # sample script splices them after every other filter, so a CRF probe sees
    # exactly the picture the release encode will receive.
    sample_windows: tuple[tuple[int, int], ...] = ()
    source_filter: SourceFilter = SourceFilter.LSMAS
    # Dolby Vision profile 7 FEL: the track whose picture is composed into the base layer.
    enhancement_track: int | None = None

    def __post_init__(self) -> None:
        if self.track < 0:
            raise ValueError("video track cannot be negative")
        if self.enhancement_track is not None and (
            self.enhancement_track < 0
            or self.enhancement_track == self.track
            or self.temporal_filter is not TemporalFilter.PROGRESSIVE
        ):
            raise ValueError(
                "an enhancement layer needs its own track and a progressive timeline"
            )
        previous_end = 0
        for window in self.sample_windows:
            if (
                len(window) != 2
                or any(type(value) is not int for value in window)
                or window[0] < previous_end
                or window[1] < 1
            ):
                raise ValueError(
                    "sample windows must be ordered, non-overlapping "
                    "(start, count) integer pairs"
                )
            previous_end = window[0] + window[1]
        if (self.output_width is None) != (self.output_height is None):
            raise ValueError("output width and height must be supplied together")
        if self.output_width is not None and (
            self.output_width < 16
            or self.output_height is None
            or self.output_height < 16
            or self.output_width % 2
            or self.output_height % 2
        ):
            raise ValueError("output dimensions must be even and at least 16")


def _source_lines(
    plan: ReferenceScriptPlan, name: str = "src", track: int | None = None
) -> list[str]:
    source = json.dumps(str(plan.source.resolve(strict=False)))
    cache = str(plan.cache_path.resolve(strict=False))
    if track is None:
        track = plan.track
    else:
        cache += f"-track{track}"
    if plan.source_filter is SourceFilter.LSMAS:
        return [
            f"{name} = core.lsmas.LWLibavSource(",
            f"    source={source}, stream_index={track}, threads={plan.decoder_threads},",
            f"    cachefile={json.dumps(cache + '.lwi')},",
            ")",
            # Downstream Y4M consumers and encoders require one stable format.
            # A Blu-ray title is constant-format; fail rather than silently
            # accepting a malformed source whose format changes mid-playlist.
            f"if {name}.format is None:",
            '    raise ValueError("the source changes its format mid-stream")',
        ]
    return [
        f"{name} = core.bs.VideoSource(",
        f"    source={source}, track={track}, threads={plan.decoder_threads},",
        f"    cachemode=4, cachepath={json.dumps(cache)}, maxdecoders=1, showprogress=True,",
        # Downstream Y4M consumers and encoders require one stable format.  A
        # Blu-ray title is constant-format; fail rather than silently accepting
        # a malformed source whose format changes mid-playlist.
        # The encode is CFR and its full output timeline is checked against
        # vspipe --info. BestSource's exporttimestamps=True changes the return
        # value into a multi-key VSMap and materializes an otherwise unused
        # array for every frame.
        "    variableformat=0,",
        ")",
    ]


def _composition_lines(plan: ReferenceScriptPlan) -> list[str]:
    """Rebuild the full Dolby Vision picture of a profile 7 FEL source.

    libplacebo (vs-placebo, on Vulkan) applies the reshaping of each frame's
    RPU to the base layer and adds the enhancement layer's residual.  Both
    layers are enlarged to 4:4:4 by repeating samples and the result keeps only
    the original chroma positions, so libplacebo never runs its own (slow)
    scalers and the chroma is not filtered twice.  Peak detection, tone and
    gamut mapping are off: source and output are the same PQ BT.2020 signal.
    """

    top_left = 'chromaloc_in_s="top_left", chromaloc_s="top_left"'
    return [
        "",
        "# Dolby Vision FEL: base layer + enhancement layer + RPU -> full picture",
        *_source_lines(plan, "el", plan.enhancement_track),
        "if el.num_frames != src.num_frames:",
        '    raise ValueError("the Dolby Vision layers differ in length")',
        "el = core.resize.Point(el, width=src.width, height=src.height, "
        'format=YUV444P16, chromaloc_in_s="top_left")',
        'src = core.resize.Point(src, format=YUV444P16, chromaloc_in_s="top_left")',
        "src = core.placebo.Tonemap(",
        "    src, src_csp=3, dst_csp=1, dovi_el=el, dynamic_peak_detection=0,",
        '    tone_mapping_function_s="clip", gamut_mapping=0,',
        ")",
        f"src = core.resize.Point(src, format=YUV420P16, {top_left})",
        "",
    ]


def render_reference_script(plan: ReferenceScriptPlan) -> str:
    lines = [
        "# Generated by BDEncode. Edits make the recorded hash invalid.",
        "from vapoursynth import core",
        *(
            ["from vapoursynth import YUV420P10, YUV420P16, YUV444P16"]
            if plan.enhancement_track is not None
            else []
        ),
        "",
        *_source_lines(plan),
    ]
    if plan.enhancement_track is not None:
        lines.extend(_composition_lines(plan))
    temporal = plan.temporal_filter
    if temporal is TemporalFilter.IVTC_TFF:
        lines.extend(
            ["src = core.vivtc.VFM(src, order=1)", "src = core.vivtc.VDecimate(src)"]
        )
    elif temporal is TemporalFilter.IVTC_BFF:
        lines.extend(
            ["src = core.vivtc.VFM(src, order=0)", "src = core.vivtc.VDecimate(src)"]
        )
    elif temporal is TemporalFilter.BWDIF_TFF:
        lines.append("src = core.bwdif.Bwdif(src, field=1)")
    elif temporal is TemporalFilter.BWDIF_BFF:
        lines.append("src = core.bwdif.Bwdif(src, field=0)")
    elif temporal is TemporalFilter.HYBRID_SAFE_BOB_TFF:
        lines.append("src = core.bwdif.Bwdif(src, field=3)")
    elif temporal is TemporalFilter.HYBRID_SAFE_BOB_BFF:
        lines.append("src = core.bwdif.Bwdif(src, field=2)")

    lines.extend(
        [
            "if src.width % 2 or src.height % 2:",
            '    raise ValueError("4:2:0 source dimensions must be even")',
        ]
    )
    if plan.crop.enabled:
        horizontal = plan.crop.left + plan.crop.right
        vertical = plan.crop.top + plan.crop.bottom
        lines.extend(
            [
                f"if src.width - {horizontal} < 16 or src.height - {vertical} < 16:",
                '    raise ValueError("crop must leave at least 16 pixels per dimension")',
            ]
        )
        lines.append(
            "src = core.std.CropRel(src, "
            f"left={plan.crop.left}, top={plan.crop.top}, "
            f"right={plan.crop.right}, bottom={plan.crop.bottom})"
        )
    if plan.output_width is not None and plan.output_height is not None:
        lines.append(
            f"src = core.resize.Spline36(src, width={plan.output_width}, height={plan.output_height})"
        )
    if plan.enhancement_track is not None:
        lines.append(
            'src = core.resize.Point(src, format=YUV420P10, dither_type="error_diffusion")'
        )
    if plan.sample_windows:
        first_start = plan.sample_windows[0][0]
        if (
            plan.source_filter is SourceFilter.LSMAS
            and first_start >= LSMAS_SAMPLE_WARMUP_DISTANCE
        ):
            # Spend the unreliable first seek on a frame no window uses; the
            # windows then read exact pictures (see the constant).
            lines.append(
                f"src.get_frame({first_start - LSMAS_SAMPLE_WARMUP_DISTANCE})"
            )
        pieces = ", ".join(
            f"src[{start}:{start + count}]" for start, count in plan.sample_windows
        )
        lines.append(
            f"src = {pieces}"
            if len(plan.sample_windows) == 1
            else f"src = core.std.Splice([{pieces}], mismatch=False)"
        )
    lines.extend(["", "src.set_output()", ""])
    return "\n".join(lines)


def script_record(plan: ReferenceScriptPlan, content: str) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema_version": 1,
        "source": str(plan.source),
        "cache_path": str(plan.cache_path),
        "track": plan.track,
        "temporal_filter": plan.temporal_filter.value,
        "crop": asdict(plan.crop),
        "output_width": plan.output_width,
        "output_height": plan.output_height,
        "decoder_threads": plan.decoder_threads,
        "script_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }
    if plan.source_filter is not SourceFilter.BESTSOURCE:
        # BestSource records stay byte-identical to those of earlier releases.
        record["source_filter"] = plan.source_filter.value
    if plan.enhancement_track is not None:
        record["enhancement_track"] = plan.enhancement_track
    if plan.sample_windows:
        # Present only for sample scripts, so the digest of every ordinary
        # reference-script checkpoint stays byte-identical across upgrades.
        record["sample_windows"] = [list(window) for window in plan.sample_windows]
    return record
