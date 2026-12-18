"""FastAPI surface for the backend core (no frontend assets)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Mapping
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import __version__
from .audio import AUDIO_ACTIONS, audio_presets_payload
from .capabilities import capability_snapshot, dynamic_hdr_support, remux_support
from .crf_search import AutoCrfConfig
from .i18n import parse_accept_language, reset_language, set_language, t
from .ai_recommendation import (
    AIRecommendationError,
    AIRecommendationRequest,
    AIRecommendationResponse,
    AIRecommendationService,
    AIRecommendationUnavailable,
    RecommendationContext,
)
from .encoder_log import read_encoder_log
from .comparison_evaluation import (
    EVALUATION_NAME,
    collect_facts,
    deterministic_evaluation,
    facts_digest,
)
from .ai_settings import (
    AIPreferences,
    AIProvider,
    CredentialRequestUnavailable,
    PROVIDER_CREDENTIALS,
    credential_request_directory,
    key_management_view,
    save_preferences,
    settings_path as ai_settings_path,
    submit_named_credential_request,
    validate_api_key,
)
from .tracker_settings import (
    SECRET_CREDENTIALS,
    TrackerSecret,
    TrackerSettings,
    load_settings as load_tracker_settings,
    save_settings as save_tracker_settings,
    settings_path as tracker_settings_path,
    tracker_status,
    validate_secret as validate_tracker_secret,
)
from .upload_settings import (
    HOST_CREDENTIALS,
    UploadHost,
    UploadPreferences,
    save_preferences as save_upload_preferences,
    settings_path as upload_settings_path,
    upload_status,
    validate_upload_key,
)
from .external import source as external_source
from .external.source import external_support
from .db import (
    Database,
    NotFoundError,
    QueueBlockedError,
    StateConflictError,
)
from .config import load_settings
from .models import (
    BLOCKING_STATES,
    TERMINAL_STATES,
    Artifact,
    ArtifactCreate,
    ArtifactKind,
    ArtifactList,
    CapabilitiesResponse,
    ContentType,
    DiscType,
    Event,
    EventCreate,
    EventList,
    HealthResponse,
    Job,
    JobCreate,
    JobList,
    JobProgressRequest,
    JobReloadRequest,
    JobRestartRequest,
    JobRetryRequest,
    JobSelectionRequest,
    JobState,
    JobTransitionRequest,
    ListMeta,
    QueueClaimResponse,
    Scan,
    ScanCreate,
    ScanList,
    ScanState,
    ScanUpdate,
    SelectionValidationResponse,
    allowed_transitions,
)
from .maintenance import (
    MaintenanceDomainGuard,
    MaintenanceJournal,
    MaintenanceSafetyError,
    MaintenanceTargetSpec,
    inspect_job_storage,
)
from .queue import JobQueue
from .cpu_policy import current_cpu_percent
from .live_progress import read_live
from .tracker_policy import tracker_findings
from .review import (
    ReviewError,
    accept_video_metrics,
    apply_track_languages,
    language_review,
    reset_upload,
    review_kind,
    upload_overview,
    video_metrics_overview,
)
from .completed_names import OUTPUT_NAME_TAKEN, output_name_taken
from .config import ConfigurationError, Settings
from .doctor import (
    MANDATORY_TOOLS,
    RECOMMENDED_TOOLS,
    WORKER_SERVICE,
    _service_active,
    build_report,
)

# How long the installed-tool probe of the System page stays valid.
TOOL_SNAPSHOT_TTL_SECONDS = 600
# One source folder lists at most this many entries.  The aither folder of
# canada2 held 2259 (522 folders, 1737 MKV files); the old limit of 1000
# silently left out every MKV file after the first 478.
SOURCE_BROWSER_ENTRY_LIMIT = 5000
# What the external-source browser offers beside folders: every video file the
# fitting reads, and DVD images.
EXTERNAL_BROWSE_SUFFIXES = frozenset({*external_source.FILE_SUFFIXES, ".iso"})
from .media.profiles import (
    DetailLevel,
    VideoEncoder,
    gop_for_frame_rate,
    profile_schema,
    recommended_profile,
)
from .media.aither_presets import aither_preset_settings, aither_presets
from .media.noise_profiles import noise_profiles, preset_settings
from .media.mkv_source import is_mkv_source
from .media.planner import EncodePlanner, EncodeRequest
from .analyzer import MkvAnalyzer
from .api_extras import register_extra_routes
from .release import ReleaseMetadata, ReleasePreparationState
from .release_profiles import RELEASE_PROFILE_VALIDATION_ERROR
from .release_publish import AitherUploadRequest, NcoreUploadRequest
from .release_service import (
    ReleasePreparationView,
    ReleaseService,
    ReleaseServiceError,
)
from .utils import atomic_write_json, sha256_file
from .worker import (
    ReviewRequired,
    _field_handling,
    _planner_crop,
    _scan_from_dict,
    parse_selection,
    resolve_selection_dynamic_hdr,
)


API_PREFIX = "/api/v1"
API_VERSION = "1"
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _is_api_state_change(request: Request) -> bool:
    """Return whether a request crosses the API mutation trust boundary.

    The application serves only the API, so the method alone decides.  The path
    must not: Uvicorn puts its ``root_path`` ("/encoder") in front of it, and a
    check for "/api/v1" let every cross-site request through (4.3.11 and older).
    """

    return request.method.upper() in _STATE_CHANGING_METHODS


def _same_origin_violation(request: Request) -> str | None:
    """Classify browser cross-origin mutations without blocking API clients.

    Non-browser clients normally omit both browser provenance headers and remain
    compatible. ``scope['scheme']`` is deliberate: in production Uvicorn
    derives it from the trusted loopback reverse proxy, while the public
    authority is retained in the proxy-preserved Host header.
    """

    fetch_sites = {
        token.strip().casefold()
        for value in request.headers.getlist("sec-fetch-site")
        for token in value.split(",")
    }
    if "cross-site" in fetch_sites:
        return "cross-site"
    if fetch_sites == {"same-origin"}:
        # The browser's own verdict, which a page cannot set.  It also holds
        # behind a proxy that ends TLS and reports the scheme as plain http.
        return None

    origins = request.headers.getlist("origin")
    if not origins:
        return None
    hosts = request.headers.getlist("host")
    if len(origins) != 1 or len(hosts) != 1:
        return "invalid-origin"

    origin = origins[0].strip()
    host = hosts[0].strip()
    try:
        parsed = urlsplit(origin)
        # Force validation of a possibly malformed explicit port.
        _ = parsed.port
    except ValueError:
        return "invalid-origin"
    expected_scheme = str(request.scope.get("scheme", "")).casefold()
    if (
        expected_scheme not in {"http", "https"}
        or parsed.scheme.casefold() != expected_scheme
        or not parsed.netloc
        or parsed.netloc.casefold() != host.casefold()
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return "origin-mismatch"
    return None


class _ApiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AICredentialBody(_ApiRequest):
    # Never logged or echoed; validated per provider before it leaves the API.
    api_key: str = Field(min_length=1, max_length=400, repr=False)


class UploadCredentialBody(_ApiRequest):
    # No length bounds here: a failed field constraint would echo the value in
    # the 422 body.  ``validate_upload_key`` checks the format without it.
    api_key: str = Field(repr=False)


class JobControlActionRequest(_ApiRequest):
    expected_control_revision: int | None = Field(default=None, ge=1)
    message: str | None = Field(default=None, max_length=4000)


class CleanupRequest(_ApiRequest):
    scope: Literal["temporary"] = "temporary"
    expected_version: int | None = Field(default=None, ge=1)


class TrackLanguagesRequest(_ApiRequest):
    """Operator-confirmed ISO 639-2 language per retained track."""

    languages: dict[str, str] = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1)


class UploadResetRequest(_ApiRequest):
    """Start the image upload over, optionally with another host or image set."""

    provider: Literal["auto", "imgbb", "catbox", "freeimage"] | None = None
    image_set: Literal["all", "sdr", "native"] | None = None
    upload_images: bool = True
    expected_version: int | None = Field(default=None, ge=1)


class VideoMetricsAcceptRequest(_ApiRequest):
    """Accept the sampled video measurement of the finished encode."""

    expected_version: int | None = Field(default=None, ge=1)


class EvaluationRequest(_ApiRequest):
    """Evaluate a finished encode again; with ``use_ai`` the configured AI does it."""

    use_ai: bool = True


class ReleasePreparationCreateRequest(_ApiRequest):
    profile_id: str = Field(min_length=1, max_length=64)
    metadata: ReleaseMetadata


class ReleaseActionRequest(_ApiRequest):
    expected_version: int = Field(ge=1)


class DuplicateAcknowledgementRequest(_ApiRequest):
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)


class AdoptUploadRequest(_ApiRequest):
    expected_version: int = Field(ge=1)
    url: str = Field(min_length=1, max_length=2000)


class TrackerSecretBody(_ApiRequest):
    # No length bounds here: a failed field constraint would echo the value in
    # the 422 body.  ``validate_secret`` checks the format without it.
    value: str = Field(repr=False)


class CompletedReleaseDeleteRequest(_ApiRequest):
    confirmation: str = Field(min_length=1, max_length=255)
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    force_if_seeded: bool = False
    preparation_versions: dict[str, int]

    @field_validator("preparation_versions", mode="before")
    @classmethod
    def validate_preparation_versions(cls, value: Any) -> dict[str, int]:
        if (
            not isinstance(value, Mapping)
            or len(value) > 1000
            or any(
                not isinstance(identifier, str)
                or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                or type(version) is not int
                or version < 1
                for identifier, version in value.items()
            )
        ):
            raise ValueError("invalid release preparation version snapshot")
        return dict(value)


def _resolve_existing(path: str | Path, *, description: str) -> Path:
    """Resolve operator-supplied input, mapping filesystem misses to API errors.

    A missing path is a 404 and an unresolvable one (symlink loop, permission
    error, embedded NUL) a 422; neither may escape as an unhandled 500.
    """

    try:
        return Path(path).expanduser().resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NotFoundError(f"{description} does not exist") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigurationError(f"{description} cannot be resolved") from exc


def default_database_path() -> Path:
    configured = os.environ.get("BDENCODE_DB_PATH")
    if configured:
        return Path(configured).expanduser()
    return load_settings().resolved_database_path


def create_app(
    database: Database | str | Path | None = None,
    *,
    settings: Settings | None = None,
    ai_recommender: AIRecommendationService | None = None,
) -> FastAPI:
    if isinstance(database, Database):
        db = database
    else:
        db = Database(database or default_database_path())
    queue = JobQueue(db)
    release_service: ReleaseService | None = None
    release_service_lock = threading.Lock()
    maintenance_journal: MaintenanceJournal | None = None
    recommendation_service = ai_recommender or AIRecommendationService(
        model=(settings.ai_model if settings is not None else "gpt-5.6-terra"),
        timeout_seconds=(
            settings.ai_timeout_seconds if settings is not None else 60.0
        ),
        preferences_path=(
            ai_settings_path(settings.state_root) if settings is not None else None
        ),
    )

    if settings is not None and all(
        path.is_dir()
        for path in (
            settings.data_root,
            settings.jobs_root,
            settings.completed_root,
            settings.release_kits_root,
        )
    ):
        maintenance_journal = MaintenanceJournal(db, settings)
        maintenance_journal.recover()

    def configured_maintenance_journal() -> MaintenanceJournal:
        nonlocal maintenance_journal
        if settings is None:
            raise ConfigurationError("maintenance service is not configured")
        if maintenance_journal is None:
            maintenance_journal = MaintenanceJournal(db, settings)
            maintenance_journal.recover()
        return maintenance_journal

    def configured_release_service() -> ReleaseService:
        nonlocal release_service
        if settings is None:
            raise ConfigurationError("release service is not configured")
        if release_service is None:
            # Construction performs durable crash recovery.  Serialize the
            # first request so two concurrent requests cannot recover the same
            # operation lease through two independent service instances.
            with release_service_lock:
                if release_service is None:
                    release_service = ReleaseService(
                        db,
                        settings,
                        maintenance_journal=configured_maintenance_journal(),
                    )
        return release_service

    application = FastAPI(
        title="Accofil BDEncode",
        version=__version__,
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=f"{API_PREFIX}/redoc",
        openapi_url=f"{API_PREFIX}/openapi.json",
    )
    application.state.database = db
    application.state.queue = queue
    application.state.settings = settings
    application.state.maintenance_journal = maintenance_journal

    @application.middleware("http")
    async def require_same_origin_mutations(
        http_request: Request, call_next
    ) -> Response:
        if _is_api_state_change(http_request) and _same_origin_violation(http_request):
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "detail": "cross-origin state-changing requests are forbidden"
                },
            )
        return await call_next(http_request)

    @application.middleware("http")
    async def interface_language(http_request: Request, call_next) -> Response:
        # Messages built while answering follow the interface language.
        token = set_language(
            parse_accept_language(http_request.headers.get("accept-language"))
        )
        try:
            return await call_next(http_request)
        finally:
            reset_language(token)

    @application.exception_handler(NotFoundError)
    async def not_found_handler(_request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @application.exception_handler(StateConflictError)
    async def conflict_handler(
        _request: Request, exc: StateConflictError
    ) -> JSONResponse:
        content: dict[str, str] = {"detail": str(exc)}
        if exc.current is not None:
            content["current_state"] = exc.current.value
        return JSONResponse(status_code=409, content=content)

    @application.exception_handler(QueueBlockedError)
    async def blocked_handler(
        _request: Request, exc: QueueBlockedError
    ) -> JSONResponse:
        content: dict[str, object] = {"detail": str(exc)}
        if exc.active_job is not None:
            content["active_job"] = exc.active_job.model_dump(mode="json")
        return JSONResponse(status_code=409, content=content)

    @application.exception_handler(ConfigurationError)
    async def configuration_handler(
        _request: Request, exc: ConfigurationError
    ) -> JSONResponse:
        if exc.code == RELEASE_PROFILE_VALIDATION_ERROR:
            return JSONResponse(
                status_code=422,
                content={
                    "detail": "release profile configuration is invalid",
                    "code": RELEASE_PROFILE_VALIDATION_ERROR,
                },
            )
        content: dict[str, object] = {"detail": str(exc)}
        if exc.code:
            content["code"] = exc.code
        if exc.context:
            content["context"] = exc.context
        return JSONResponse(status_code=422, content=content)

    @application.exception_handler(ReviewError)
    async def review_handler(_request: Request, exc: ReviewError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @application.exception_handler(MaintenanceSafetyError)
    async def maintenance_safety_handler(
        _request: Request, exc: MaintenanceSafetyError
    ) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @application.exception_handler(ReleaseServiceError)
    async def release_service_handler(
        _request: Request, exc: ReleaseServiceError
    ) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @application.exception_handler(AIRecommendationUnavailable)
    async def ai_unavailable_handler(
        _request: Request, exc: AIRecommendationUnavailable
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc), "code": "ai_recommendation_unavailable"},
        )

    @application.exception_handler(AIRecommendationError)
    async def ai_error_handler(
        _request: Request, exc: AIRecommendationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=502,
            content={"detail": str(exc), "code": "ai_recommendation_failed"},
        )

    worker_state: dict[str, Any] = {"value": None, "at": -1e9}

    def observed_worker_active() -> bool | None:
        """Whether the worker service runs; the page polls often, systemd is asked every few seconds."""

        now = time.monotonic()
        if now - worker_state["at"] > 4:
            worker_state.update(value=_service_active(WORKER_SERVICE), at=now)
        return worker_state["value"]

    def observed_disk() -> tuple[int | None, int | None]:
        if settings is None:
            return None, None
        try:
            usage = shutil.disk_usage(settings.data_root)
        except OSError:
            return None, None
        return usage.free, usage.total

    @application.get(f"{API_PREFIX}/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        active = db.encoding_job()
        preparing = db.preparing_job()
        disk_free, disk_total = observed_disk()
        return HealthResponse(
            worker_active=observed_worker_active(),
            disk_free_bytes=disk_free,
            disk_total_bytes=disk_total,
            status="ok",
            database=db.display_path,
            schema_version=db.schema_version(),
            active_job_id=active.id if active else None,
            blocking_state=active.state if active else None,
            preparing_job_id=preparing.id if preparing else None,
            ready_jobs=queue.ready_count(),
            queued_jobs=queue.queued_count(),
        )

    @application.get(f"{API_PREFIX}/capabilities", response_model=CapabilitiesResponse)
    def capabilities() -> CapabilitiesResponse:
        transitions = {
            state.value: sorted(allowed_transitions(state), key=lambda item: item.value)
            for state in JobState
        }
        return CapabilitiesResponse(
            api_version=API_VERSION,
            backend_version=__version__,
            job_states=list(JobState),
            terminal_states=sorted(TERMINAL_STATES, key=lambda item: item.value),
            blocking_states=sorted(BLOCKING_STATES, key=lambda item: item.value),
            transitions=transitions,
            input_video_codecs=["AVC", "VC-1", "MPEG-2", "HEVC"],
            output_video_codecs=["x264", "x265"],
            disc_types=list(DiscType),
            content_types=list(ContentType),
            detail_levels=["beginner", "advanced", "pro"],
            audio_actions=list(AUDIO_ACTIONS),
            constraints={
                "max_active_jobs": 1,
                "max_concurrent_scans": 1,
                "queued_jobs_allowed": True,
                "preparation_during_encode": True,
                "ready_queue_requires_selection": True,
                "cancelled_job_restart": True,
                "failed_cancelled_job_purge": True,
                "durable_pause_resume": True,
                "control_request_acknowledgement": True,
                "storage_cleanup_preview": True,
                "release_preparation": True,
                "cpu_budget_fraction": (
                    current_cpu_percent(settings) / 100 if settings is not None else 0.8
                ),
                "supports_3d": False,
                "dolby_vision_retention": True,
                "dolby_vision_retention_status": "experimental",
                "dynamic_hdr_modes": ["discard", "auto", "hdr10plus", "dolby_vision"],
                "auto_crf": True,
                "auto_crf_defaults": AutoCrfConfig().to_dict(),
                "hdr_modes": ["SDR", "HDR10"],
                "comparison_images": "lossless PNG",
                "ai_recommendation": True,
                "ai_recommendation_requires_confirmation": True,
                "audio_transcode_presets": audio_presets_payload(),
                # Since 4.0: a torrent, the upload and the seed, each by the operator.
                "external_sources": external_support(),
                "tracker_upload": {"trackers": ["aither", "ncore"]},
                # Aither-style remuxes: eac3to under Wine on this host.
                "remux": remux_support(),
            },
        )

    tool_cache: dict[str, Any] = {"value": None, "at": 0.0, "refreshing": False}
    tool_lock = threading.Lock()  # guards tool_cache
    probe_lock = threading.Lock()  # one probe at a time; waiters reuse its result

    def _compute_tool_snapshot() -> None:
        with probe_lock:
            try:
                value = capability_snapshot((*MANDATORY_TOOLS, *RECOMMENDED_TOOLS))
            except Exception:  # a failed probe keeps the previous snapshot
                value = None
            with tool_lock:
                if value is not None:
                    tool_cache.update(value=value, at=time.monotonic())
                tool_cache["refreshing"] = False

    def _start_refresh() -> None:
        tool_cache["refreshing"] = True
        threading.Thread(target=_compute_tool_snapshot, daemon=True, name="tool-snapshot").start()

    def cached_tool_snapshot() -> dict[str, Any]:
        """The installed tools, probed at most every ten minutes.

        The first call waits for the (warm-up) probe; later calls return the
        last result at once and refresh a stale one in the background.
        """

        with tool_lock:
            value = tool_cache["value"]
            stale = time.monotonic() - tool_cache["at"] > TOOL_SNAPSHOT_TTL_SECONDS
            if value is not None and stale and not tool_cache["refreshing"]:
                _start_refresh()
        if value is None:
            with probe_lock:  # wait for a probe already running
                value = tool_cache["value"]
            if value is None:
                _compute_tool_snapshot()
                value = tool_cache["value"]
        return value if value is not None else capability_snapshot((*MANDATORY_TOOLS, *RECOMMENDED_TOOLS))

    if settings is not None:
        # Warm the cache while the API starts, so the System page opens fast.
        with tool_lock:
            _start_refresh()

    @application.get(f"{API_PREFIX}/runtime-capabilities")
    def runtime_capabilities() -> dict[str, object]:
        runtime_settings = settings or load_settings()
        return build_report(
            db, runtime_settings, prepare=False, tool_snapshot=cached_tool_snapshot()
        )

    @application.get(f"{API_PREFIX}/profiles/{{encoder}}/schema")
    def encoder_schema(
        encoder: VideoEncoder,
        detail_level: DetailLevel = DetailLevel.BEGINNER,
    ) -> dict[str, object]:
        return {
            "encoder": encoder.value,
            "detail_level": detail_level.value,
            "fields": profile_schema(encoder, detail_level),
        }

    @application.get(f"{API_PREFIX}/profiles/{{encoder}}/recommendation")
    def encoder_recommendation(
        encoder: VideoEncoder,
        detail_level: DetailLevel = DetailLevel.BEGINNER,
        content_type: str = "film",
    ) -> dict[str, object]:
        profile = recommended_profile(
            encoder,
            detail_level=detail_level,
            content_type=content_type,
        )
        return {
            "source": "deterministic_expert_rules",
            "requires_operator_confirmation": True,
            "settings": profile.to_dict(),
        }

    @application.get(f"{API_PREFIX}/profiles/{{encoder}}/aither-presets")
    def encoder_aither_presets(
        encoder: VideoEncoder, content_type: str = "film"
    ) -> dict[str, object]:
        """Built-in presets that follow Aither encoding practice."""

        return {
            "encoder": encoder.value,
            "requires_operator_confirmation": True,
            "presets": [
                {
                    **item.to_dict(),
                    "settings": aither_preset_settings(
                        encoder, item.id, content_type=content_type
                    ),
                }
                for item in aither_presets(encoder)
            ],
        }

    @application.get(f"{API_PREFIX}/profiles/{{encoder}}/noise-profiles")
    def encoder_noise_profiles(
        encoder: VideoEncoder, content_type: str = "film"
    ) -> dict[str, object]:
        """Grain/noise presets as concrete, editable encoder settings."""

        return {
            "encoder": encoder.value,
            "requires_operator_confirmation": True,
            "profiles": [
                {
                    **item.to_dict(),
                    "settings": preset_settings(
                        encoder, item.id, content_type=content_type
                    ),
                }
                for item in noise_profiles(encoder)
            ],
        }

    @application.get(f"{API_PREFIX}/ai-recommendation/status")
    def ai_recommendation_status() -> dict[str, Any]:
        return {**recommendation_service.status(), "key_management": key_management_view()}

    def _evaluation_paths(job_id: str) -> tuple[Path, Path | None]:
        runtime = configured_settings()
        job = db.get_job(job_id)
        if job.state is not JobState.COMPLETED:
            raise StateConflictError(
                "only a completed job has an evaluation", current=job.state
            )
        output = next(
            (
                item
                for item in db.list_artifacts(job_id=job_id, limit=500)
                if item.kind is ArtifactKind.OUTPUT
            ),
            None,
        )
        return runtime.job_root(job_id), Path(output.path).parent if output else None

    def _evaluation_document(
        job_id: str, *, refresh: bool, use_ai: bool
    ) -> dict[str, Any]:
        root, completed = _evaluation_paths(job_id)
        facts = collect_facts(root, completed)
        if facts is None:
            raise HTTPException(
                status_code=404,
                detail="the job has no comparison measurements to evaluate",
            )
        digest = facts_digest(facts)
        cache = root / "analysis" / EVALUATION_NAME
        ai_available = recommendation_service.evaluation_available()
        if not refresh:
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cached = None
            if isinstance(cached, dict) and cached.get("facts_sha256") == digest:
                return {**cached, "ai_available": ai_available}
        document = deterministic_evaluation(facts)
        ai_error: str | None = None
        if refresh and use_ai and ai_available:
            try:
                document = recommendation_service.evaluate_comparison(facts, document)
            except (AIRecommendationError, AIRecommendationUnavailable) as exc:
                ai_error = str(exc)[:400]
        document = {
            **document,
            "facts": facts,
            "facts_sha256": digest,
            "created_at": datetime.now(UTC).isoformat(),
            "ai_attempted": bool(refresh and use_ai and ai_available),
            "ai_error": ai_error,
        }
        cache.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(cache, document)
        return {**document, "ai_available": ai_available}

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}/encoder-log")
    def job_encoder_log(job_id: str) -> dict[str, Any]:
        """The video encoder's log without the progress noise (the settings at the
        start, the statistics at the end), with host paths masked."""

        db.get_job(job_id)
        return read_encoder_log(configured_settings().job_root(job_id))

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}/encoder-log.txt")
    def job_encoder_log_text(job_id: str) -> Response:
        db.get_job(job_id)
        document = read_encoder_log(configured_settings().job_root(job_id))
        if not document.get("available"):
            raise HTTPException(status_code=404, detail="the job has no encoder log yet")
        name = f"{document.get('encoder') or 'video'}-encode-log.txt"
        return Response(
            content=str(document["text"]),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}/evaluation")
    def job_evaluation(job_id: str) -> dict[str, Any]:
        """The saved evaluation of a finished encode (deterministic at first)."""

        return _evaluation_document(job_id, refresh=False, use_ai=False)

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/evaluation")
    def evaluate_job(job_id: str, request: EvaluationRequest | None = None) -> dict[str, Any]:
        """Evaluate again: by the configured AI when a key is set, else by the fixed rules."""

        action = request or EvaluationRequest()
        return _evaluation_document(job_id, refresh=True, use_ai=action.use_ai)

    @application.put(f"{API_PREFIX}/system/ai-settings")
    def update_ai_settings(preferences: AIPreferences) -> dict[str, Any]:
        """Save the adviser's provider and models; used from the next request."""

        if settings is None:
            raise ConfigurationError("the AI settings need the service configuration")
        save_preferences(ai_settings_path(settings.state_root), preferences)
        return ai_recommendation_status()

    def _submit_key_change(
        credential: str,
        action: Literal["set", "delete"],
        value: str | None,
        *,
        code: str,
        unavailable: tuple[str, str],
    ) -> str:
        directory = credential_request_directory()
        if directory is None:
            raise ConfigurationError(t(*unavailable), code=code)
        try:
            return submit_named_credential_request(directory, credential, action, value)
        except CredentialRequestUnavailable as exc:
            raise ConfigurationError(str(exc), code=code) from exc

    def _credential_request(
        provider: AIProvider, action: Literal["set", "delete"], value: str | None = None
    ) -> dict[str, Any]:
        request_id = _submit_key_change(
            PROVIDER_CREDENTIALS[provider],
            action,
            value,
            code="ai_key_management_unavailable",
            unavailable=(
                "Ezen a szerveren a kulcs a weboldalról nem állítható be; "
                "használd a README 5.2.1. pontjában leírt parancsot.",
                "The key cannot be set from the web page on this server; use the "
                "command described in README section 9 (docs/REFERENCE.md 5.2.1).",
            ),
        )
        return {"request_id": request_id, "provider": provider, "action": action}

    @application.put(
        f"{API_PREFIX}/system/ai-credentials/{{provider}}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def set_ai_credential(provider: AIProvider, body: AICredentialBody) -> dict[str, Any]:
        """Hand a new API key to the root helper; the API restarts to load it."""

        try:
            key = validate_api_key(provider, body.api_key)
        except ValueError as exc:
            raise ConfigurationError(str(exc), code="ai_key_invalid") from exc
        return _credential_request(provider, "set", key)

    @application.delete(
        f"{API_PREFIX}/system/ai-credentials/{{provider}}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def delete_ai_credential(provider: AIProvider) -> dict[str, Any]:
        return _credential_request(provider, "delete")

    @application.get(f"{API_PREFIX}/system/image-upload")
    def image_upload_status() -> dict[str, Any]:
        """The image hosts in upload order and whether each has a key; never a key."""

        return upload_status(settings.state_root if settings is not None else None)

    @application.put(f"{API_PREFIX}/system/image-upload-settings")
    def update_image_upload_settings(preferences: UploadPreferences) -> dict[str, Any]:
        """Save the host order; the worker uses it from its next upload step."""

        if settings is None:
            raise ConfigurationError("the image upload settings need the service configuration")
        save_upload_preferences(upload_settings_path(settings.state_root), preferences)
        return image_upload_status()

    def _upload_credential_request(
        host: UploadHost, action: Literal["set", "delete"], value: str | None = None
    ) -> dict[str, Any]:
        request_id = _submit_key_change(
            HOST_CREDENTIALS[host],
            action,
            value,
            code="upload_key_management_unavailable",
            unavailable=(
                "Ezen a szerveren a képfeltöltő kulcsa a weboldalról nem állítható be; "
                "használd a README 8. pontjában leírt parancsot.",
                "The image host key cannot be set from the web page on this server; "
                "use the command described in README section 8.",
            ),
        )
        return {"request_id": request_id, "host": host, "action": action}

    @application.put(
        f"{API_PREFIX}/system/image-upload-credentials/{{host}}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def set_upload_credential(host: UploadHost, body: UploadCredentialBody) -> dict[str, Any]:
        """Hand a new image host key to the root helper; the running worker
        uses it from its next upload, without a restart."""

        try:
            key = validate_upload_key(host, body.api_key)
        except ValueError as exc:
            raise ConfigurationError(str(exc), code="upload_key_invalid") from exc
        return _upload_credential_request(host, "set", key)

    @application.delete(
        f"{API_PREFIX}/system/image-upload-credentials/{{host}}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def delete_upload_credential(host: UploadHost) -> dict[str, Any]:
        return _upload_credential_request(host, "delete")

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/ai-recommendation",
        response_model=AIRecommendationResponse,
    )
    def recommend_job_settings(
        job_id: str, request: AIRecommendationRequest
    ) -> AIRecommendationResponse:
        job = db.get_job(job_id)
        if job.state not in {JobState.AWAITING_SELECTION, JobState.NEEDS_REVIEW}:
            raise StateConflictError(
                "AI recommendation is available only while configuring a job",
                current=job.state,
            )
        scan_row = next(
            (
                item
                for item in db.list_scans(job_id=job_id, limit=500)
                if item.status in {ScanState.AWAITING_SELECTION, ScanState.COMPLETED}
            ),
            None,
        )
        if scan_row is None:
            raise StateConflictError(
                "job has no successful scan for AI recommendation", current=job.state
            )
        raw_scan = scan_row.result
        playlists = raw_scan.get("playlists")
        if not isinstance(playlists, list):
            raise ConfigurationError("stored scan result has no playlists")
        playlist = next(
            (
                item
                for item in playlists
                if isinstance(item, Mapping)
                and str(item.get("playlist_id")) == request.playlist_id
            ),
            None,
        )
        if playlist is None:
            raise ConfigurationError("selected playlist is not present in the scan")
        streams = playlist.get("streams")
        stream_rows = [item for item in streams or [] if isinstance(item, Mapping)]
        video_row = next(
            (item for item in stream_rows if item.get("kind") == "video"), None
        )
        video = (
            video_row.get("video")
            if isinstance(video_row, Mapping)
            and isinstance(video_row.get("video"), Mapping)
            else {}
        )
        encoder = (
            VideoEncoder.X265
            if str(raw_scan.get("disc_kind", "bd")).lower() == "uhd"
            else VideoEncoder.X264
        )
        content_type = str(
            raw_scan.get("content_kind") or job.content_type.value
        ).lower()
        gop_overrides: dict[str, Any] = {}
        frame_rate = video.get("frame_rate")
        if frame_rate:
            try:
                keyint, min_keyint = gop_for_frame_rate(str(frame_rate))
            except ValueError:
                pass
            else:
                gop_overrides = {"keyint": keyint, "min_keyint": min_keyint}
        base = recommended_profile(
            encoder,
            detail_level=request.detail_level,
            content_type=content_type,
            overrides=gop_overrides,
        )
        scan_facts = {
            "disc_kind": str(raw_scan.get("disc_kind", "unknown")),
            "content_kind": content_type,
            "playlist": {
                "duration_seconds": playlist.get("duration_seconds"),
                "chapter_count": len(playlist.get("chapters") or []),
                "segment_count": len(playlist.get("segments") or []),
                "angle_count": playlist.get("angle_count", 1),
                "seamless_branching": bool(playlist.get("seamless_branching")),
            },
            "video": {
                key: video.get(key)
                for key in (
                    "codec",
                    "width",
                    "height",
                    "frame_rate",
                    "field_order",
                    "bit_depth",
                    "pixel_format",
                    "color_primaries",
                    "color_transfer",
                    "color_matrix",
                    "color_range",
                    "hdr10",
                    "dolby_vision",
                    "hdr10_base_layer",
                    "three_d",
                )
            },
            "audio": [
                {
                    "codec": item.get("codec"),
                    "codec_profile": item.get("codec_profile"),
                    "channels": item.get("channels"),
                    "sample_rate": item.get("sample_rate"),
                    "bit_depth": item.get("bit_depth"),
                    "object_audio": bool(item.get("object_audio")),
                }
                for item in stream_rows
                if item.get("kind") == "audio"
            ],
            "subtitle_track_count": sum(
                1 for item in stream_rows if item.get("kind") == "subtitle"
            ),
            # Do not forward free-form scanner warnings: older scanner builds
            # may include a source path in their prose.  The count retains a
            # useful uncertainty signal without disclosing filesystem data.
            "scan_warning_count": len(raw_scan.get("warnings") or []),
        }
        return recommendation_service.recommend(
            RecommendationContext(
                encoder=encoder,
                detail_level=request.detail_level,
                content_type=content_type,
                scan_facts=scan_facts,
                base_settings=base,
                quality_priority=request.quality_priority,
                target_size_gib=request.target_size_gib,
                genre=request.genre,
                prompt=request.prompt,
            ),
            request.provider,
        )

    @application.get(f"{API_PREFIX}/sources")
    def browse_sources(
        path: str | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        files: Literal["mkv", "external", "subtitle"] = "mkv",
    ) -> dict[str, object]:
        """One folder of the source storage: folders, discs and MKV files.

        ``q`` keeps the names that contain it (case-insensitive) and is
        applied to the whole folder before the entry limit, so a file deep in
        the alphabet of a large folder can still be found.  ``truncated`` says
        that more entries matched than were returned.  ``files`` says which
        files are listed beside the folders: disc-remux MKVs (the default), an
        external source's video files and DVD images, or SRT subtitles.
        """

        if settings is None:
            return {"roots": [], "path": None, "entries": [], "truncated": False, "total": 0}
        needle = (q or "").strip().casefold()
        selected = (
            settings.source_roots[0]
            if path is None
            else settings.authorize_source(path)
        )
        if not selected.is_dir():
            raise ConfigurationError("source browser path must be a directory")
        entries: list[dict[str, object]] = []
        try:
            # Folders first, then the disc-remux MKV files, each by name.
            children = sorted(
                selected.iterdir(),
                key=lambda value: (not value.is_dir(), value.name.casefold()),
            )
        except OSError as exc:
            raise ConfigurationError("source directory cannot be read") from exc
        total = 0
        for item in children:
            if needle and needle not in item.name.casefold():
                continue
            if item.is_symlink():
                try:
                    settings.authorize_source(item)
                except (ConfigurationError, OSError):
                    continue
            if item.is_dir():
                is_bluray = (item / "BDMV" / "PLAYLIST").is_dir()
                kind = "bluray" if is_bluray else "folder"
            elif not item.is_file():
                continue
            elif files == "mkv" and is_mkv_source(item):
                is_bluray, kind = False, "mkv"
            elif files == "external" and item.suffix.casefold() in EXTERNAL_BROWSE_SUFFIXES:
                is_bluray, kind = False, "mkv" if is_mkv_source(item) else "file"
            elif files == "subtitle" and item.suffix.casefold() in external_source.SUBTITLE_SUFFIXES:
                is_bluray, kind = False, "subtitle"
            else:
                continue
            total += 1
            if len(entries) >= SOURCE_BROWSER_ENTRY_LIMIT:
                continue
            entries.append(
                {
                    "name": item.name,
                    "path": str(item),
                    "is_bluray": is_bluray,
                    "kind": kind,
                }
            )
        return {
            "roots": [str(root) for root in settings.source_roots],
            "path": str(selected),
            "entries": entries,
            "truncated": total > len(entries),
            "total": total,
        }

    @application.get(f"{API_PREFIX}/analyze-mkv")
    def analyze_mkv(path: str) -> dict[str, object]:
        target = _resolve_existing(path, description="MKV file")
        if settings is not None and not (
            target.is_relative_to(settings.completed_root)
            or target.is_relative_to(settings.jobs_root)
        ):
            raise ConfigurationError("MKV analysis is limited to job/completed roots")
        try:
            return MkvAnalyzer().analyze(target).to_dict()
        except ValueError as exc:
            # Not an MKV, or a media tool produced an unusable document.
            raise ConfigurationError(f"MKV analysis rejected the file: {exc}") from exc
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise ConfigurationError(
                "MKV analysis failed; the file could not be inspected"
            ) from exc

    @application.post(
        f"{API_PREFIX}/jobs", response_model=Job, status_code=status.HTTP_201_CREATED
    )
    def create_job(request: JobCreate) -> Job:
        if settings is not None:
            source = settings.authorize_source(request.source_path)
            if source.is_file() and not is_mkv_source(source):
                raise ConfigurationError(
                    "a file source must be a disc-remux .mkv file"
                )
            if request.work_path is not None:
                work = Path(request.work_path).expanduser().resolve(strict=False)
                if not work.is_relative_to(settings.jobs_root):
                    raise ConfigurationError("work_path must be inside the jobs root")
            if request.output_path is not None:
                output = Path(request.output_path).expanduser().resolve(strict=False)
                if not output.is_relative_to(settings.completed_root):
                    raise ConfigurationError(
                        "output_path must be inside the completed root"
                    )
            request = request.model_copy(update={"source_path": str(source)})
        return queue.enqueue(request)

    @application.get(f"{API_PREFIX}/jobs", response_model=JobList)
    def list_jobs(
        states: Annotated[list[JobState] | None, Query(alias="state")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> JobList:
        items = db.list_jobs(states=states, limit=limit, offset=offset)
        return JobList(
            items=items,
            meta=ListMeta(limit=limit, offset=offset, count=len(items)),
        )

    @application.post(
        f"{API_PREFIX}/jobs/claim-next", response_model=QueueClaimResponse
    )
    def claim_next() -> QueueClaimResponse:
        return queue.claim_status()

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}", response_model=Job)
    def get_job(job_id: str) -> Job:
        return db.get_job(job_id)

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}/live")
    def job_live_progress(job_id: str) -> dict[str, Any]:
        """The step the worker is running now (with its percentage) and the
        steps already finished, written by the worker to ``<job>/.live``."""

        db.get_job(job_id)  # 404 for an unknown job
        # The server clock, so the page measures elapsed time without trusting
        # the browser's clock.
        now = time.time()
        if settings is None:
            return {"step": None, "timeline": [], "now": now}
        root = settings.job_root(job_id) / ".live"
        if not root.is_dir():
            return {"step": None, "timeline": [], "now": now}
        return {**read_live(root), "now": now}

    def _review_details(job: Job) -> dict[str, Any]:
        if job.state not in {JobState.NEEDS_REVIEW, JobState.UPLOAD_FAILED}:
            return {}
        event = db.latest_state_event(job.id, job.state)
        return dict(event.payload) if event is not None else {}

    def _scan_result(job_id: str) -> dict[str, Any] | None:
        for scan in db.list_scans(job_id=job_id, limit=10):
            if isinstance(scan.result, dict) and scan.result.get("playlists"):
                return scan.result
        return None

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}/review")
    def job_review(job_id: str) -> dict[str, Any]:
        """What a review or failed upload asks of the operator, with the data
        the web UI needs to resolve it."""

        job = db.get_job(job_id)
        details = _review_details(job)
        kind = review_kind(job, details)
        body: dict[str, Any] = {
            "state": job.state.value,
            "kind": kind,
            "message": job.status_message,
            "details": details,
            "resume_state": job.resume_state.value if job.resume_state else None,
            "language": None,
            "upload": None,
            "video_metrics": None,
        }
        if kind == "language":
            report: dict[str, Any] | None = None
            if settings is not None:
                try:
                    loaded = json.loads(
                        (
                            settings.job_root(job_id) / "analysis" / "language-inference.json"
                        ).read_text(encoding="utf-8")
                    )
                    report = loaded if isinstance(loaded, dict) else None
                except (OSError, ValueError):
                    report = None
            body["language"] = language_review(
                job.selection, _scan_result(job_id), report, details
            )
        if kind in {"upload", "upload_failed"} and settings is not None:
            body["upload"] = upload_overview(settings.job_root(job_id))
        if kind == "video_metrics" and settings is not None:
            body["video_metrics"] = video_metrics_overview(settings.job_root(job_id))
        return body

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/review/video-metrics", response_model=Job)
    def accept_job_video_metrics(
        job_id: str, request: VideoMetricsAcceptRequest | None = None
    ) -> Job:
        """The operator accepts the measured frames; the comparison runs again
        and finishes with the acceptance recorded in its report."""

        action = request or VideoMetricsAcceptRequest()
        job = db.get_job(job_id)
        if review_kind(job, _review_details(job)) != "video_metrics":
            raise StateConflictError(
                "the job is not waiting on a video metrics review", current=job.state
            )
        if action.expected_version is not None and job.version != action.expected_version:
            raise StateConflictError(
                f"job version is {job.version}, expected {action.expected_version}",
                current=job.state,
            )
        if settings is None:
            raise StateConflictError("job storage is not configured", current=job.state)
        acceptance = accept_video_metrics(settings.job_root(job_id))
        db.add_event(
            EventCreate(
                job_id=job_id,
                kind="job.video-metrics-accepted",
                message="sampled video metrics accepted by operator",
                payload={"errors": acceptance["errors"]},
            )
        )
        return queue.advance(
            job_id,
            JobState.COMPARISON,
            message="comparison resumed after the operator accepted the video metrics",
            expected_version=job.version,
        )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/review/languages", response_model=Job)
    def confirm_track_languages(job_id: str, request: TrackLanguagesRequest) -> Job:
        """Write the confirmed languages into the selection; the job returns to
        the encode queue, where finished checkpoints are reused."""

        job = db.get_job(job_id)
        if job.state is not JobState.NEEDS_REVIEW:
            raise StateConflictError(
                "track languages are confirmed only while the job awaits review",
                current=job.state,
            )
        if not isinstance(job.selection, dict):
            raise StateConflictError(
                "the job has no stored selection to revise", current=job.state
            )
        selection = apply_track_languages(job.selection, request.languages)
        return db.set_selection(
            job_id,
            selection,
            message="track languages confirmed by operator",
            expected_version=(
                request.expected_version
                if request.expected_version is not None
                else job.version
            ),
        )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/reset-upload", response_model=Job)
    def reset_job_upload(job_id: str, request: UploadResetRequest) -> Job:
        """Forget the job's upload checkpoint and upload again, optionally to
        another host, with another image set, or not at all."""

        job = db.get_job(job_id)
        if review_kind(job, _review_details(job)) not in {"upload", "upload_failed"}:
            raise StateConflictError(
                "the job is not waiting on an image upload problem", current=job.state
            )
        if request.expected_version is not None and job.version != request.expected_version:
            raise StateConflictError(
                f"job version is {job.version}, expected {request.expected_version}",
                current=job.state,
            )
        if settings is None:
            raise StateConflictError("job storage is not configured", current=job.state)
        summary = reset_upload(
            settings.job_root(job_id),
            provider=request.provider,
            image_set=request.image_set,
            upload_images=request.upload_images,
        )
        db.add_event(
            EventCreate(
                job_id=job_id,
                kind="job.upload-reset",
                message="image upload reset by operator",
                payload=summary,
            )
        )
        return queue.advance(
            job_id,
            JobState.UPLOADING,
            message=(
                "image upload restarted after a reset"
                if request.upload_images
                else "finishing without image upload"
            ),
            expected_version=job.version,
        )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/transition", response_model=Job)
    def transition_job(job_id: str, request: JobTransitionRequest) -> Job:
        return queue.advance(
            job_id,
            request.state,
            message=request.message,
            details=request.details,
            expected_version=request.expected_version,
        )

    def require_free_output_name(job_id: str, selection: Any) -> None:
        """Refuse a name whose completed folder already holds a release: the
        worker would stop there only after the whole encode."""

        if settings is None or not isinstance(selection, dict):
            return
        raw = selection.get("output_name")
        if not isinstance(raw, str) or not raw.strip():
            return
        name = raw.strip().removesuffix(".mkv")
        if name in {".", ".."} or "/" in name or "\\" in name:
            return  # parse_selection rejects it with its own message
        if output_name_taken(settings.completed_root, name, job_id):
            raise ConfigurationError(
                t(
                    f"A(z) „{name}” néven már van kész kiadás a completed mappában. "
                    "Adj meg másik kimeneti nevet (például a release-taggel), "
                    "vagy előbb helyezd át a régi kiadást.",
                    f"A finished release named “{name}” already exists in the completed "
                    "folder. Choose another output name (for example with the release "
                    "tag), or move the old release first.",
                ),
                code=OUTPUT_NAME_TAKEN,
                context={"output_name": name},
            )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/selection", response_model=Job)
    def select_job(job_id: str, request: JobSelectionRequest) -> Job:
        require_free_output_name(job_id, request.selection)
        return db.set_selection(
            job_id,
            request.selection,
            message=request.message,
            expected_version=request.expected_version,
        )

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/selection/validate",
        response_model=SelectionValidationResponse,
    )
    def validate_job_selection(
        job_id: str, request: JobSelectionRequest
    ) -> SelectionValidationResponse:
        job = db.get_job(job_id)
        if job.state not in {JobState.AWAITING_SELECTION, JobState.NEEDS_REVIEW}:
            raise StateConflictError(
                "selection is only validated while awaiting selection or review",
                current=job.state,
            )
        if (
            request.expected_version is not None
            and job.version != request.expected_version
        ):
            raise StateConflictError(
                f"job version is {job.version}, expected {request.expected_version}",
                current=job.state,
            )

        scans = db.list_scans(job_id=job_id, limit=500)
        scan_row = next(
            (
                item
                for item in scans
                if item.status in {ScanState.AWAITING_SELECTION, ScanState.COMPLETED}
            ),
            None,
        )
        if scan_row is None:
            raise StateConflictError(
                "job has no successful scan to validate against", current=job.state
            )

        require_free_output_name(job_id, request.selection)
        candidate = job.model_copy(update={"selection": request.selection})
        try:
            scan = _scan_from_dict(scan_row.result)
            selection = parse_selection(candidate, scan)
        except ReviewRequired as exc:
            details = dict(exc.details)
            code = details.pop("code", None)
            raise ConfigurationError(
                str(exc),
                code=str(code) if code else None,
                context=details,
            ) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigurationError(f"stored scan result is invalid: {exc}") from exc

        # The release-name rules are advice (4.2.1): the name is kept as typed.
        name_advice = [
            t(f"Névjavaslat (nem kötelező): {item}", f"Name suggestion (optional): {item}")
            for item in selection.name_warnings
        ]
        if selection.is_fit:
            return SelectionValidationResponse(
                valid=True,
                mode="fit",
                playlist_id=selection.playlist_id,
                encoder="fit",
                settings={},
                ffmpeg_video_args=[],
                crop=asdict(selection.crop),
                temporal_filter=selection.temporal_filter.value,
                tracker_profile=selection.tracker_profile.value,
                tracker_findings=[
                    item.to_dict()
                    for item in tracker_findings(
                        selection.tracker_profile,
                        encoder="fit",
                        playlist=scan.playlist(selection.playlist_id),
                        tracks=selection.tracks,
                        remux=True,
                        external=selection.external_sources,
                    )
                ],
                advisory_warnings=name_advice,
            )
        if selection.is_remux:
            support = remux_support()
            if not support["available"]:
                raise ConfigurationError(
                    t(
                        "Ezen a gépen nem készíthető remux: hiányzik az eac3to vagy a Wine "
                        "(lásd a Rendszer oldalt).",
                        "This host cannot make remuxes: eac3to or Wine is missing "
                        "(see the System page).",
                    ),
                    code="remux_unavailable",
                    context=dict(support),
                )
            return SelectionValidationResponse(
                valid=True,
                mode="remux",
                playlist_id=selection.playlist_id,
                encoder="remux",
                settings={},
                ffmpeg_video_args=[],
                crop=asdict(selection.crop),
                temporal_filter=selection.temporal_filter.value,
                tracker_profile=selection.tracker_profile.value,
                tracker_findings=[
                    item.to_dict()
                    for item in tracker_findings(
                        selection.tracker_profile,
                        encoder="remux",
                        playlist=scan.playlist(selection.playlist_id),
                        tracks=selection.tracks,
                        remux=True,
                        external=selection.external_sources,
                    )
                ],
                advisory_warnings=name_advice,
            )
        dynamic_plan = resolve_selection_dynamic_hdr(scan, selection)
        work_root = (
            settings.data_root if settings is not None else Path.cwd()
        ).resolve(strict=False)
        preview_root = work_root / ".selection-validation" / job.id
        try:
            plan = EncodePlanner(work_root=work_root).build(
                EncodeRequest(
                    scan=scan,
                    playlist_id=selection.playlist_id,
                    settings=selection.settings,
                    work_dir=preview_root / "work",
                    output_path=preview_root / "output.mkv",
                    track_selections=selection.tracks,
                    field_handling=_field_handling(selection.temporal_filter),
                    crop=_planner_crop(selection.crop),
                    angle=selection.angle,
                    overwrite=True,
                    dynamic_hdr=dynamic_plan.mode.value,
                    allow_dub_default=selection.dub_may_be_default,
                    tracker_profile=selection.tracker_profile.value,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigurationError(
                f"selection cannot be planned safely: {exc}"
            ) from exc
        hdr_warnings: list[str] = []
        if dynamic_plan.retained:
            support = dynamic_hdr_support()[
                "hdr10plus" if dynamic_plan.mode.value == "hdr10plus" else "dolby_vision"
            ]
            if not support["available"]:
                hdr_warnings.append(
                    f"Dynamic HDR retention ({dynamic_plan.mode.value}) is selected but "
                    f"this host cannot perform it yet: {support['tool']} installed="
                    f"{support['tool_available']}, x265 support={support['x265_supported']}."
                )
        elif selection.dynamic_hdr.value == "auto":
            hdr_warnings.append(
                f"Dynamic HDR: automatic mode will discard ({dynamic_plan.reason})."
            )

        return SelectionValidationResponse(
            valid=True,
            playlist_id=selection.playlist_id,
            encoder=selection.settings.encoder.value,
            settings=selection.settings.to_dict(),
            ffmpeg_video_args=list(selection.settings.ffmpeg_video_args()),
            crop=asdict(selection.crop),
            temporal_filter=selection.temporal_filter.value,
            tracker_profile=selection.tracker_profile.value,
            tracker_findings=[
                *(
                    item.to_dict()
                    for item in tracker_findings(
                        selection.tracker_profile,
                        encoder=selection.settings.encoder.value,
                        playlist=scan.playlist(selection.playlist_id),
                        tracks=selection.tracks,
                        content_type=job.content_type.value,
                        external=selection.external_sources,
                    )
                ),
                *plan.decisions.get("video_policy", {}).get("tracker", {}).get("findings", []),
            ],
            advisory_warnings=[
                *name_advice,
                *plan.warnings,
                *hdr_warnings,
                *(
                    [
                        "Automatic CRF search is enabled: the configured CRF is only "
                        "the starting point; the release CRF is chosen from sample "
                        + (
                            "encodes whose size, projected to the whole title, must "
                            f"stay within {selection.auto_crf.target_size_gb:g} GB."
                            if selection.auto_crf.target_size_gb is not None
                            else "encodes scored against VMAF "
                            f"{selection.auto_crf.target_vmaf:g}."
                        )
                    ]
                    if selection.auto_crf.enabled
                    else []
                ),
            ],
        )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/progress", response_model=Job)
    def job_progress(job_id: str, request: JobProgressRequest) -> Job:
        return db.record_progress(
            job_id,
            request.progress,
            message=request.message,
            details=request.details,
            expected_state=request.expected_state,
            emit_event=request.emit_event,
        )

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/pause",
        response_model=Job,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def pause_job(job_id: str, request: JobControlActionRequest | None = None) -> Job:
        action = request or JobControlActionRequest()
        return queue.request_pause(
            job_id,
            message=action.message or "pause requested by operator",
            expected_control_revision=action.expected_control_revision,
        )

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/continue",
        response_model=Job,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def continue_job(
        job_id: str, request: JobControlActionRequest | None = None
    ) -> Job:
        action = request or JobControlActionRequest()
        return queue.resume(
            job_id,
            message=action.message or "continued by operator",
            expected_control_revision=action.expected_control_revision,
        )

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/cancel",
        response_model=Job,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def request_job_cancellation(
        job_id: str, request: JobControlActionRequest | None = None
    ) -> Job:
        action = request or JobControlActionRequest()
        return queue.request_cancel(
            job_id,
            message=action.message or "cancellation requested by operator",
            expected_control_revision=action.expected_control_revision,
        )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/resume", response_model=Job)
    def resume_job(job_id: str) -> Job:
        return queue.resume_review(job_id)

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/retry-upload", response_model=Job)
    def retry_upload(job_id: str) -> Job:
        return queue.retry_upload(job_id)

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/retry", response_model=Job)
    def retry_failed_job(job_id: str, request: JobRetryRequest | None = None) -> Job:
        retry = request or JobRetryRequest()
        return queue.retry_failed(
            job_id,
            message=retry.message,
            expected_version=retry.expected_version,
        )

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/restart", response_model=Job)
    def restart_cancelled_job(
        job_id: str, request: JobRestartRequest | None = None
    ) -> Job:
        restart = request or JobRestartRequest()
        return queue.restart_cancelled(
            job_id,
            message=restart.message,
            expected_version=restart.expected_version,
            reconfigure=restart.reconfigure,
        )

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/reload",
        response_model=Job,
        status_code=status.HTTP_201_CREATED,
    )
    def reload_completed_job(job_id: str, request: JobReloadRequest) -> Job:
        """Load a finished job again as a new job of the same source.

        The finished job and its release stay as they are.  ``clean`` keeps
        only what identifies the job (source, name, disc and content type,
        job type); ``same`` also keeps its settings and puts its approved
        selection and the evaluation's suggestions under ``settings.reload``,
        where the wizard starts from the selection and lists the suggestions
        without applying them.
        """

        previous = db.get_job(job_id)
        if previous.state is not JobState.COMPLETED:
            raise StateConflictError(
                "only COMPLETED jobs can be loaded again", current=previous.state
            )
        if (
            request.expected_version is not None
            and previous.version != request.expected_version
        ):
            raise StateConflictError(
                f"job version is {previous.version}, expected {request.expected_version}",
                current=previous.state,
            )
        origin: dict[str, Any] = {
            "from_job_id": previous.id,
            "from_name": previous.name,
            "mode": request.mode,
        }
        if request.mode == "clean":
            kept = {
                key: previous.settings[key]
                for key in ("purpose",)
                if key in previous.settings
            }
        else:
            kept = {
                key: value for key, value in previous.settings.items() if key != "reload"
            }
            suggestions: list[Any] = []
            evaluation: dict[str, Any] | None = None
            try:
                document = _evaluation_document(job_id, refresh=False, use_ai=False)
            except (HTTPException, ConfigurationError, OSError, ValueError):
                document = None
            if document is not None:
                raw = document.get("suggestions")
                suggestions = list(raw) if isinstance(raw, list) else []
                evaluation = {
                    key: document.get(key)
                    for key in ("source", "model", "verdict", "summary", "created_at")
                }
            origin.update(
                {
                    "selection": previous.selection,
                    "suggestions": suggestions,
                    "evaluation": evaluation,
                }
            )
        kept["reload"] = origin
        return create_job(
            JobCreate(
                source_path=previous.source_path,
                name=previous.name,
                disc_type=previous.disc_type,
                content_type=previous.content_type,
                priority=previous.priority,
                settings=kept,
            )
        )

    def configured_settings() -> Settings:
        if settings is None:
            raise ConfigurationError(
                "this operation requires configured workspace roots"
            )
        return settings

    def completed_release_for(job_id: str) -> Path | None:
        runtime = configured_settings()
        outputs = [
            item
            for item in db.list_artifacts(job_id=job_id, limit=1000)
            if item.kind is ArtifactKind.OUTPUT
        ]
        if len(outputs) != 1:
            return None
        output = Path(outputs[0].path)
        if not os.path.lexists(output.parent):
            return None
        resolved = output.parent.resolve(strict=True)
        completed_root = runtime.completed_root.resolve(strict=True)
        if resolved.parent != completed_root:
            raise MaintenanceSafetyError(
                "completed release escaped the configured root"
            )
        return resolved

    @application.get(f"{API_PREFIX}/jobs/{{job_id}}/storage")
    def job_storage(job_id: str) -> dict[str, object]:
        runtime = configured_settings()
        job = db.get_job(job_id)
        completed = completed_release_for(job.id)
        report = inspect_job_storage(
            runtime.job_root(job.id),
            jobs_root=runtime.jobs_root,
            completed_release=completed,
            completed_root=runtime.completed_root if completed is not None else None,
        )
        work = next(item for item in report.categories if item.name == "work")
        return {
            **report.to_dict(),
            "workspace_status": "AVAILABLE" if work.present else "CLEANED",
            "cleanup_allowed": job.state is JobState.COMPLETED and work.present,
            "release_present": completed is not None,
        }

    @application.post(f"{API_PREFIX}/jobs/{{job_id}}/cleanup")
    def cleanup_job(job_id: str, request: CleanupRequest) -> dict[str, object]:
        runtime = configured_settings()
        job = db.get_job(job_id)
        if job.state is not JobState.COMPLETED:
            raise StateConflictError(
                "temporary cleanup is currently limited to completed jobs",
                current=job.state,
            )
        if (
            request.expected_version is not None
            and job.version != request.expected_version
        ):
            raise StateConflictError(
                f"job version is {job.version}, expected {request.expected_version}",
                current=job.state,
            )
        journal = configured_maintenance_journal()
        work_path = runtime.job_root(job.id) / "work"
        target_specs = (
            [
                MaintenanceTargetSpec(
                    work_path,
                    runtime.job_root(job.id),
                    "temporary work directory",
                )
            ]
            if os.path.lexists(work_path)
            else []
        )
        operation = (
            journal.begin(
                "completed-workspace-cleanup",
                job.id,
                target_specs,
                guard=MaintenanceDomainGuard(
                    job_id=job.id,
                    expected_job_version=job.version,
                    allowed_job_states=(JobState.COMPLETED.value,),
                ),
            )
            if target_specs
            else None
        )
        event_payload: dict[str, object] = {
            "scope": request.scope,
            "bytes_removed": sum(
                int(target["bytes_moved"])
                for target in (operation.targets if operation is not None else ())
            ),
        }

        try:
            if operation is not None:
                journal.stage(operation.id)
            db.record_completed_cleanup(
                job.id,
                expected_version=request.expected_version,
                cleanup=None,
                payload=event_payload,
                maintenance_operation_id=(
                    operation.id if operation is not None else None
                ),
            )
        except BaseException:
            if operation is not None:
                journal.rollback(operation.id)
            raise
        removed = int(event_payload["bytes_removed"])
        if operation is not None:
            try:
                journal.finalize(operation.id)
            except (MaintenanceSafetyError, OSError):
                # The committed journal remains discoverable by startup recovery.
                pass
        completed = completed_release_for(job.id)
        report = inspect_job_storage(
            runtime.job_root(job.id),
            jobs_root=runtime.jobs_root,
            completed_release=completed,
            completed_root=runtime.completed_root if completed is not None else None,
        )
        return {
            **report.to_dict(),
            "workspace_status": "CLEANED",
            "bytes_removed": removed,
            "release_present": completed is not None,
        }

    @application.delete(
        f"{API_PREFIX}/jobs/{{job_id}}/purge",
        status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
    )
    def purge_terminal_job(
        job_id: str,
        expected_version: Annotated[int | None, Query(ge=1)] = None,
        preserve_release: bool = True,
    ) -> Response:
        runtime = configured_settings()
        if not preserve_release:
            raise ConfigurationError(
                "job deletion never removes a completed release; use the separate "
                "release deletion action"
            )
        job = db.get_job(job_id)
        if job.state not in {
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.COMPLETED,
        }:
            raise StateConflictError(
                "only terminal jobs can be deleted", current=job.state
            )
        if expected_version is not None and job.version != expected_version:
            raise StateConflictError(
                f"job version is {job.version}, expected {expected_version}",
                current=job.state,
            )
        service = configured_release_service()
        preparations = service.store.list_for_job(job.id)
        for preparation in preparations:
            if (
                preparation.state
                in {
                    ReleasePreparationState.UNKNOWN,
                    ReleasePreparationState.PUBLISHED,
                }
                or (
                    preparation.qbittorrent_receipt is not None
                    and preparation.qbittorrent_receipt.get("outcome") != "REJECTED"
                )
                or (
                    preparation.publication_receipt is not None
                    and preparation.publication_receipt.get("outcome") != "REJECTED"
                )
            ):
                raise StateConflictError(
                    "release preparation has an external outcome; preserve its audit "
                    "or explicitly delete the completed release first",
                    current=job.state,
                )
        preparation_versions = {
            preparation.id: preparation.version for preparation in preparations
        }
        targets: list[MaintenanceTargetSpec] = []
        for preparation in preparations:
            kit = service._verified_maintenance_kit(preparation)
            if kit is not None:
                targets.append(
                    MaintenanceTargetSpec(
                        kit,
                        runtime.release_kits_root,
                        "private release kit",
                    )
                )
        workspace = runtime.job_root(job.id)
        if os.path.lexists(workspace):
            targets.append(
                MaintenanceTargetSpec(
                    workspace,
                    runtime.jobs_root,
                    "job workspace",
                )
            )
        journal = configured_maintenance_journal()
        operation = (
            journal.begin(
                "terminal-job-purge",
                job.id,
                targets,
                guard=MaintenanceDomainGuard(
                    job_id=job.id,
                    expected_job_version=job.version,
                    allowed_job_states=(
                        JobState.FAILED.value,
                        JobState.CANCELLED.value,
                        JobState.COMPLETED.value,
                    ),
                    expected_preparation_versions=preparation_versions,
                    forbid_active_preparations=True,
                ),
            )
            if targets
            else None
        )

        try:
            if operation is not None:
                journal.stage(operation.id)
            db.delete_terminal_job(
                job.id,
                expected_version=expected_version,
                allow_completed=True,
                expected_release_versions=preparation_versions,
                maintenance_operation_id=(
                    operation.id if operation is not None else None
                ),
            )
        except BaseException:
            if operation is not None:
                journal.rollback(operation.id)
            raise
        if operation is not None:
            try:
                journal.finalize(operation.id)
            except (MaintenanceSafetyError, OSError):
                # The target is detached and the durable committed journal lets a
                # startup sweep safely retry removal without touching the release.
                pass
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @application.delete(
        f"{API_PREFIX}/jobs/{{job_id}}/release",
        status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
    )
    def delete_completed_release(
        job_id: str, request: CompletedReleaseDeleteRequest
    ) -> Response:
        runtime = configured_settings()
        service = configured_release_service()
        job = db.get_job(job_id)
        if job.state is not JobState.COMPLETED:
            raise StateConflictError(
                "only completed jobs can delete their public release",
                current=job.state,
            )
        payload, _size, digest = service._payload_artifact(job.id)
        if request.confirmation != payload.stem:
            raise StateConflictError("release-name confirmation does not match")
        if request.expected_sha256 != digest:
            raise StateConflictError("release hash confirmation does not match")
        preparations = service.store.list_for_job(job.id)
        current_versions = {item.id: item.version for item in preparations}
        if request.preparation_versions != current_versions:
            raise StateConflictError(
                "release preparation snapshot changed after confirmation"
            )
        if not request.force_if_seeded and any(
            item.state
            in {
                ReleasePreparationState.UNKNOWN,
                ReleasePreparationState.PUBLISHED,
            }
            or (
                item.qbittorrent_receipt is not None
                and item.qbittorrent_receipt.get("outcome") != "REJECTED"
            )
            or (
                item.publication_receipt is not None
                and item.publication_receipt.get("outcome") != "REJECTED"
            )
            for item in preparations
        ):
            raise StateConflictError(
                "release has a remote or uncertain outcome; explicit force is required"
            )
        targets: list[MaintenanceTargetSpec] = []
        for preparation in preparations:
            kit = service._verified_maintenance_kit(preparation)
            if kit is not None:
                targets.append(
                    MaintenanceTargetSpec(
                        kit,
                        runtime.release_kits_root,
                        "private release kit",
                    )
                )
        targets.append(
            MaintenanceTargetSpec(
                payload.parent,
                runtime.completed_root,
                "completed release",
            )
        )
        journal = configured_maintenance_journal()
        operation = journal.begin(
            "completed-release-delete",
            job.id,
            targets,
            guard=MaintenanceDomainGuard(
                job_id=job.id,
                expected_job_version=job.version,
                allowed_job_states=(JobState.COMPLETED.value,),
                expected_preparation_versions=request.preparation_versions,
                forbid_active_preparations=True,
            ),
        )
        release_path = os.path.normcase(os.path.abspath(payload.parent))
        release_target = next(
            target
            for target in operation.targets
            if os.path.normcase(os.path.abspath(target["original_path"]))
            == release_path
        )

        event_payload: dict[str, object] = {
            "output_name": payload.stem,
            "sha256": digest,
            "bytes_removed": int(release_target["bytes_moved"]),
        }

        try:
            journal.stage(operation.id)
            service.store.delete_completed_release(
                job.id,
                expected_versions=request.preparation_versions,
                maintenance_operation_id=operation.id,
                payload=event_payload,
            )
        except BaseException:
            journal.rollback(operation.id)
            raise
        try:
            journal.finalize(operation.id)
        except (MaintenanceSafetyError, OSError):
            # Domain deletion and the COMMITTED journal phase are already
            # durable. Startup recovery can retry fail-closed finalization.
            pass
        # The seeding hardlinks (tens of GB) and the torrents holding the
        # passkey belong to the deleted preparations: remove them as the
        # single-preparation delete does, also when the delete was forced.
        for preparation in preparations:
            service.publisher.discard(preparation)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @application.delete(f"{API_PREFIX}/jobs/{{job_id}}", response_model=Job)
    def cancel_job(job_id: str) -> Job:
        # Compatibility alias from API v1.  New clients use POST /cancel;
        # permanent deletion is the explicit /purge operation.
        return queue.cancel(job_id)

    @application.get(f"{API_PREFIX}/release-profiles")
    def list_release_profiles() -> dict[str, object]:
        service = configured_release_service()
        items = service.profiles()
        return {"items": items, "count": len(items)}

    @application.post(
        f"{API_PREFIX}/jobs/{{job_id}}/release-preparations",
        response_model=ReleasePreparationView,
        status_code=status.HTTP_201_CREATED,
    )
    def create_release_preparation(
        job_id: str, request: ReleasePreparationCreateRequest
    ) -> ReleasePreparationView:
        service = configured_release_service()
        return service.create(
            job_id,
            profile_id=request.profile_id,
            metadata=request.metadata,
        )

    @application.get(
        f"{API_PREFIX}/jobs/{{job_id}}/release-preparations",
        response_model=list[ReleasePreparationView],
    )
    def list_release_preparations(job_id: str) -> list[ReleasePreparationView]:
        service = configured_release_service()
        return list(service.list_for_job(job_id))

    @application.get(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}",
        response_model=ReleasePreparationView,
    )
    def get_release_preparation(preparation_id: str) -> ReleasePreparationView:
        service = configured_release_service()
        return service.get(preparation_id)

    @application.post(f"{API_PREFIX}/release-preparations/{{preparation_id}}/validate")
    def validate_release_preparation(
        preparation_id: str, request: ReleaseActionRequest
    ) -> dict[str, object]:
        service = configured_release_service()
        record = service.store.get(preparation_id)
        if record.version != request.expected_version:
            raise StateConflictError(
                f"release preparation version is {record.version}, "
                f"expected {request.expected_version}"
            )
        return service.validate(preparation_id)

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/build",
        response_model=ReleasePreparationView,
    )
    def build_release_preparation(
        preparation_id: str, request: ReleaseActionRequest
    ) -> ReleasePreparationView:
        service = configured_release_service()
        return service.build(preparation_id, expected_version=request.expected_version)

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/dupe-check",
        response_model=ReleasePreparationView,
    )
    def dupe_check_release(
        preparation_id: str, request: ReleaseActionRequest
    ) -> ReleasePreparationView:
        service = configured_release_service()
        return service.dupe_check(
            preparation_id, expected_version=request.expected_version
        )

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/torrent",
        response_model=ReleasePreparationView,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def build_release_torrent(
        preparation_id: str, request: ReleaseActionRequest
    ) -> ReleasePreparationView:
        """Hard link the payload and hash it in the background."""

        service = configured_release_service()
        return service.view(
            service.publisher.start_torrent(
                preparation_id, expected_version=request.expected_version
            )
        )

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/acknowledge-duplicates",
        response_model=ReleasePreparationView,
    )
    def acknowledge_release_duplicates(
        preparation_id: str, request: DuplicateAcknowledgementRequest
    ) -> ReleasePreparationView:
        service = configured_release_service()
        return service.view(
            service.publisher.acknowledge_duplicates(
                preparation_id,
                expected_version=request.expected_version,
                reason=request.reason,
            )
        )

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/adopt-upload",
        response_model=ReleasePreparationView,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def adopt_release_upload(
        preparation_id: str, request: AdoptUploadRequest
    ) -> ReleasePreparationView:
        """The unclear upload is on the tracker: record it and seed; uploads nothing."""

        service = configured_release_service()
        return service.view(
            service.publisher.adopt_upload(
                preparation_id,
                expected_version=request.expected_version,
                url=request.url,
            )
        )

    @application.get(f"{API_PREFIX}/release-preparations/{{preparation_id}}/upload-plan")
    def release_upload_plan(preparation_id: str) -> dict[str, Any]:
        """What would go up, for the operator to read and correct; sends nothing."""

        service = configured_release_service()
        return service.publisher.upload_plan(preparation_id)

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/upload/aither",
        response_model=ReleasePreparationView,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def upload_release_to_aither(
        preparation_id: str, request: AitherUploadRequest
    ) -> ReleasePreparationView:
        service = configured_release_service()
        return service.view(service.publisher.upload(preparation_id, request))

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/upload/ncore",
        response_model=ReleasePreparationView,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def upload_release_to_ncore(
        preparation_id: str, request: NcoreUploadRequest
    ) -> ReleasePreparationView:
        service = configured_release_service()
        return service.view(service.publisher.upload(preparation_id, request))

    @application.post(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}/seed",
        response_model=ReleasePreparationView,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def seed_release(
        preparation_id: str, request: ReleaseActionRequest
    ) -> ReleasePreparationView:
        """Try the seed again, after qBittorrent was down."""

        service = configured_release_service()
        return service.view(
            service.publisher.start_seed(
                preparation_id, expected_version=request.expected_version
            )
        )

    @application.get(f"{API_PREFIX}/release-preparations/{{preparation_id}}/site-torrent")
    def release_site_torrent(preparation_id: str) -> Response:
        """The tracker's torrent for seeding by hand; it holds the account's passkey."""

        service = configured_release_service()
        _name, data = service.publisher.site_torrent(preparation_id)
        return Response(
            content=data,
            media_type="application/x-bittorrent",
            headers={
                "Content-Disposition": 'attachment; filename="release.torrent"',
                "Cache-Control": "no-store",
            },
        )

    @application.get(f"{API_PREFIX}/system/trackers")
    def trackers_status() -> dict[str, Any]:
        """Whether the logins are set and where qBittorrent is; never a secret."""

        return tracker_status(settings.state_root if settings is not None else None)

    @application.put(f"{API_PREFIX}/system/tracker-settings")
    def update_tracker_settings(body: TrackerSettings) -> dict[str, Any]:
        if settings is None:
            raise ConfigurationError("the tracker settings need the service configuration")
        current = tracker_status(settings.state_root)["qbittorrent"]
        if body.qbittorrent_password is not None:
            try:
                value = validate_tracker_secret("qbittorrent", body.qbittorrent_password)
            except ValueError as exc:
                raise ConfigurationError(str(exc), code="tracker_secret_invalid") from exc
            _tracker_secret_request("qbittorrent", "set", value)
            body = body.model_copy(update={"qbittorrent_password_for": body.qbittorrent_url})
        elif (
            current["password_set"]
            and current["url"]
            # Both are scheme://host:port as validate_url gives them.
            and current["url"].casefold() != body.qbittorrent_url.casefold()
        ):
            # The stored password belongs to the old host: never send it to a
            # new one.  Submitted before saving, so if the helper is not there
            # the address stays as it was; the binding below stops its use at
            # once, before the helper has deleted it.
            _tracker_secret_request("qbittorrent", "delete")
            body = body.model_copy(update={"qbittorrent_password_for": current["url"]})
        else:
            stored = load_tracker_settings(tracker_settings_path(settings.state_root))
            body = body.model_copy(
                update={"qbittorrent_password_for": stored.qbittorrent_password_for}
            )
        save_tracker_settings(tracker_settings_path(settings.state_root), body)
        return trackers_status()

    def _tracker_secret_request(
        kind: TrackerSecret, action: Literal["set", "delete"], value: str | None = None
    ) -> dict[str, Any]:
        request_id = _submit_key_change(
            SECRET_CREDENTIALS[kind],
            action,
            value,
            code="tracker_secret_management_unavailable",
            unavailable=(
                "Ezen a szerveren a tracker-belépés a weboldalról nem állítható be.",
                "The tracker login cannot be set from the web page on this server.",
            ),
        )
        return {"request_id": request_id, "kind": kind, "action": action}

    @application.put(
        f"{API_PREFIX}/system/tracker-credentials/{{kind}}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def set_tracker_secret(kind: TrackerSecret, body: TrackerSecretBody) -> dict[str, Any]:
        """Hand a new login to the root helper; the API restarts to load it."""

        try:
            value = validate_tracker_secret(kind, body.value)
        except ValueError as exc:
            raise ConfigurationError(str(exc), code="tracker_secret_invalid") from exc
        result = _tracker_secret_request(kind, "set", value)
        if kind == "qbittorrent" and settings is not None:
            # A new password is given for the address shown beside it.
            path = tracker_settings_path(settings.state_root)
            stored = load_tracker_settings(path)
            save_tracker_settings(
                path, stored.model_copy(update={"qbittorrent_password_for": stored.qbittorrent_url})
            )
        return result

    @application.delete(
        f"{API_PREFIX}/system/tracker-credentials/{{kind}}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def delete_tracker_secret(kind: TrackerSecret) -> dict[str, Any]:
        return _tracker_secret_request(kind, "delete")

    @application.post(f"{API_PREFIX}/system/trackers/{{kind}}/check")
    def check_tracker_connection(kind: TrackerSecret) -> dict[str, str]:
        """A read-only look at the tracker or at qBittorrent with the stored login."""

        service = configured_release_service()
        return {"result": service.publisher.check_connection(kind)}

    @application.delete(
        f"{API_PREFIX}/release-preparations/{{preparation_id}}",
        status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
    )
    def delete_release_preparation(
        preparation_id: str,
        expected_version: Annotated[int, Query(ge=1)],
    ) -> Response:
        service = configured_release_service()
        service.delete(preparation_id, expected_version=expected_version)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @application.post(
        f"{API_PREFIX}/scans", response_model=Scan, status_code=status.HTTP_201_CREATED
    )
    def create_scan(request: ScanCreate) -> Scan:
        return db.create_scan(request)

    @application.get(f"{API_PREFIX}/scans", response_model=ScanList)
    def list_scans(
        job_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ScanList:
        items = db.list_scans(job_id=job_id, limit=limit, offset=offset)
        return ScanList(
            items=items,
            meta=ListMeta(limit=limit, offset=offset, count=len(items)),
        )

    @application.get(f"{API_PREFIX}/scans/{{scan_id}}", response_model=Scan)
    def get_scan(scan_id: str) -> Scan:
        return db.get_scan(scan_id)

    @application.patch(f"{API_PREFIX}/scans/{{scan_id}}", response_model=Scan)
    def update_scan(scan_id: str, request: ScanUpdate) -> Scan:
        return db.update_scan(scan_id, request)

    @application.post(
        f"{API_PREFIX}/artifacts",
        response_model=Artifact,
        status_code=status.HTTP_201_CREATED,
    )
    def create_artifact(request: ArtifactCreate) -> Artifact:
        return db.create_artifact(request)

    @application.get(f"{API_PREFIX}/artifacts", response_model=ArtifactList)
    def list_artifacts(
        job_id: str | None = None,
        scan_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ArtifactList:
        items = db.list_artifacts(
            job_id=job_id, scan_id=scan_id, limit=limit, offset=offset
        )
        return ArtifactList(
            items=items,
            meta=ListMeta(limit=limit, offset=offset, count=len(items)),
        )

    @application.get(f"{API_PREFIX}/artifacts/{{artifact_id}}", response_model=Artifact)
    def get_artifact(artifact_id: str) -> Artifact:
        return db.get_artifact(artifact_id)

    @application.get(
        f"{API_PREFIX}/artifacts/{{artifact_id}}/content", response_class=FileResponse
    )
    def artifact_content(artifact_id: str) -> FileResponse:
        artifact = db.get_artifact(artifact_id)
        try:
            target = _resolve_existing(artifact.path, description="artifact file")
        except NotFoundError as exc:
            raise NotFoundError(f"artifact file is missing: {artifact_id}") from exc
        if settings is not None and not (
            target.is_relative_to(settings.jobs_root)
            or target.is_relative_to(settings.completed_root)
        ):
            raise ConfigurationError("artifact path is outside job/completed roots")
        if not target.is_file():
            raise NotFoundError(f"artifact file is missing: {artifact_id}")
        if artifact.sha256 and sha256_file(target) != artifact.sha256.lower():
            raise StateConflictError("artifact hash verification failed")
        return FileResponse(
            target,
            media_type=artifact.mime_type or "application/octet-stream",
            filename=artifact.name,
            # Comparison and spectrum PNGs are consumed directly by the
            # authenticated web UI.  Keep every other artifact downloadable.
            content_disposition_type=(
                "inline" if artifact.mime_type == "image/png" else "attachment"
            ),
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @application.post(
        f"{API_PREFIX}/events",
        response_model=Event,
        status_code=status.HTTP_201_CREATED,
    )
    def create_event(request: EventCreate) -> Event:
        return db.add_event(request)

    @application.get(f"{API_PREFIX}/events", response_model=EventList)
    def list_events(
        job_id: str | None = None,
        scan_id: str | None = None,
        after_id: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> EventList:
        items = db.list_events(
            job_id=job_id, scan_id=scan_id, after_id=after_id, limit=limit
        )
        cursor = items[-1].id if items else after_id
        return EventList(items=items, after_id=cursor)

    register_extra_routes(
        application, db=db, settings=settings, prefix=API_PREFIX
    )
    return application


# Keeps ``uvicorn bdencode.api:app`` useful; no database is opened until a route
# actually accesses it, so importing the module has no filesystem side effects.
app = create_app()
