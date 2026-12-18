import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useNavigate } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../api/client";
import { setLanguage } from "../i18n";
import { makeJob } from "../test/fixtures";
import { renderApp } from "../test/render";
import { JobDetailPage, JobDetailRoute } from "./JobDetailPage";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      job: vi.fn(),
      scans: vi.fn(),
      artifacts: vi.fn(),
      events: vi.fn(),
      cancelJob: vi.fn(),
      pauseJob: vi.fn(),
      continueJob: vi.fn(),
      requestCancelJob: vi.fn(),
      retryJob: vi.fn(),
      restartJob: vi.fn(),
      reloadJob: vi.fn(),
      purgeJob: vi.fn(),
      jobStorage: vi.fn(),
      jobLive: vi.fn(),
      jobReview: vi.fn(),
      runtimeCapabilities: vi.fn(),
      confirmTrackLanguages: vi.fn(),
      resetUpload: vi.fn(),
      cleanupJob: vi.fn(),
      deleteJobRelease: vi.fn(),
      releasePreparations: vi.fn(),
      retryUpload: vi.fn(),
      resumeJob: vi.fn(),
      playerInfo: vi.fn(),
      jobStatistics: vi.fn(),
    },
  };
});

const failedJob = makeJob({
  state: "FAILED",
  progress: 0.55,
  status_message: "A muxolás sikertelen",
  error: "FileNotFoundError: /job/work/chapters.xml",
  resume_state: "MUXING",
});

const retriedJob = makeJob({
  state: "MUXING",
  progress: 0.78,
  status_message: "Folytatás az érvényes checkpointoktól",
  error: null,
  resume_state: null,
  version: 2,
});

function renderFailedJob() {
  return renderApp(
    <Routes>
      <Route path="/jobs/:jobId" element={<JobDetailPage />} />
    </Routes>,
    "/jobs/job-1",
  );
}

describe("JobDetailPage failed-job retry", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.job).mockResolvedValue(failedJob);
    vi.mocked(api.scans).mockResolvedValue({ items: [], meta: { limit: 100, offset: 0, count: 0 } });
    vi.mocked(api.artifacts).mockResolvedValue({ items: [], meta: { limit: 500, offset: 0, count: 0 } });
    vi.mocked(api.events).mockResolvedValue({ items: [], after_id: 0 });
    vi.mocked(api.jobStorage).mockResolvedValue({ workspace_bytes: 1024, reclaimable_bytes: 512, completed_release_bytes: 0, categories: [] });
    vi.mocked(api.jobLive).mockResolvedValue({ step: null, timeline: [], now: 2_000 });
    vi.mocked(api.jobReview).mockResolvedValue({ state: "NEEDS_REVIEW", kind: "other", message: null, details: {}, resume_state: null, language: null, upload: null });
    vi.mocked(api.runtimeCapabilities).mockResolvedValue({});
    vi.mocked(api.releasePreparations).mockResolvedValue([]);
  });

  it("opens another job with a fresh page: the tab chosen on the previous job does not carry over", async () => {
    const user = userEvent.setup();
    vi.mocked(api.job).mockImplementation(async (id: string) => ({ ...failedJob, id }));
    function OtherJobLink() {
      const navigate = useNavigate();
      return <button type="button" onClick={() => navigate("/jobs/job-2")}>job-2</button>;
    }
    renderApp(
      <Routes>
        <Route path="/jobs/:jobId" element={<><JobDetailRoute /><OtherJobLink /></>} />
      </Routes>,
      "/jobs/job-1",
    );

    await user.click(await screen.findByRole("tab", { name: "Beállítások" }));
    expect(screen.getByRole("tab", { name: "Beállítások" })).toHaveAttribute("aria-selected", "true");

    await user.click(screen.getByRole("button", { name: "job-2" }));
    await waitFor(() => expect(api.job).toHaveBeenCalledWith("job-2"));
    expect(await screen.findByRole("tab", { name: "Áttekintés" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Beállítások" })).toHaveAttribute("aria-selected", "false");
  });

  it("confirms retry, reuses checkpoints and refreshes the job navigation state", async () => {
    const user = userEvent.setup();
    vi.mocked(api.job).mockResolvedValueOnce(failedJob).mockResolvedValue(retriedJob);
    vi.mocked(api.retryJob).mockResolvedValue(retriedJob);
    const { queryClient } = renderFailedJob();
    const invalidateQueries = vi.spyOn(queryClient, "invalidateQueries");

    expect(await screen.findByText(/A fejezetlista létrehozása sikertelen volt/)).toBeInTheDocument();
    expect(screen.getByText("A munkafájlok a biztonságos folytatáshoz megmaradtak")).toBeInTheDocument();
    expect(screen.getByText(/A takarítás szándékosan vár/)).toBeInTheDocument();

    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Folytatás a hibától" }));

    const dialog = screen.getByRole("dialog", { name: "Folytatod a hibától?" });
    expect(within(dialog).getByText("A kész munka nem vész el")).toBeInTheDocument();
    expect(within(dialog).getByText(/érvényes szakasz-checkpointokat/)).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Folytatás a hibától" }));

    await waitFor(() =>
      expect(api.retryJob).toHaveBeenCalledWith("job-1", failedJob.version),
    );
    expect(await screen.findByText("A munka folytatása elindult")).toBeInTheDocument();
    expect(screen.getByText("78%")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "Folytatod a hibától?" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Vissza a várólistához/ })).toBeInTheDocument();
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["job", "job-1"] });
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["jobs"] });
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["events", "job-1"] });
  });

  it("keeps the confirmation open and shows the backend error", async () => {
    const user = userEvent.setup();
    vi.mocked(api.retryJob).mockRejectedValue(
      new ApiError(409, "Egy másik munka jelenleg blokkolja a várólistát", {
        detail: "Egy másik munka jelenleg blokkolja a várólistát",
      }),
    );
    renderFailedJob();

    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Folytatás a hibától" }));
    const dialog = screen.getByRole("dialog", { name: "Folytatod a hibától?" });
    await user.click(within(dialog).getByRole("button", { name: "Folytatás a hibától" }));

    expect(await within(dialog).findByText("A folytatás nem indítható")).toBeInTheDocument();
    expect(within(dialog).getByText("Egy másik munka jelenleg blokkolja a várólistát")).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Folytatod a hibától?" })).toBeInTheDocument();
  });

  it("does not offer checkpoint retry for a non-retryable scan failure", async () => {
    vi.mocked(api.job).mockResolvedValue(
      makeJob({
        state: "FAILED",
        error: "RuntimeError: unreadable disc",
        resume_state: "SCANNING",
      }),
    );
    renderFailedJob();

    expect(await screen.findByRole("link", { name: /Vissza az archívumhoz/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Folytatás a hibától" })).not.toBeInTheDocument();
    expect(screen.queryByText("A munkafájlok a biztonságos folytatáshoz megmaradtak")).not.toBeInTheDocument();
  });

  it("restarts a configured job unchanged or reopens its settings for changes", async () => {
    const user = userEvent.setup();
    const selection = { playlist_id: "00001", tracks: [], video: { settings: { crf: 19 } } };
    const cancelled = makeJob({ state: "CANCELLED", status_message: "cancelled", error: null, resume_state: null, version: 6, selection });
    vi.mocked(api.job).mockResolvedValue(cancelled);
    vi.mocked(api.restartJob).mockResolvedValue(makeJob({ state: "READY", version: 7, selection }));
    const first = renderFailedJob();

    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Újraindítás" }));
    let dialog = screen.getByRole("dialog", { name: "Újraindítod a megszakított munkát?" });
    expect(within(dialog).getByText("Ugyanígy vagy módosított beállításokkal")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Újraindítás ugyanígy" }));
    await waitFor(() => expect(api.restartJob).toHaveBeenCalledWith("job-1", 6, false));
    first.unmount();

    vi.mocked(api.restartJob).mockClear();
    vi.mocked(api.job).mockResolvedValue(cancelled);
    vi.mocked(api.restartJob).mockResolvedValue(makeJob({ state: "AWAITING_SELECTION", version: 7, selection }));
    renderFailedJob();
    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Újraindítás" }));
    dialog = screen.getByRole("dialog", { name: "Újraindítod a megszakított munkát?" });
    await user.click(within(dialog).getByRole("button", { name: "Beállítások módosítása" }));
    await waitFor(() => expect(api.restartJob).toHaveBeenCalledWith("job-1", 6, true));
    await waitFor(() => expect(screen.getByRole("tab", { name: /Beállítások/ })).toHaveAttribute("aria-selected", "true"));
  });

  it("offers restart and destructive workspace deletion for a cancelled job", async () => {
    const user = userEvent.setup();
    const cancelled = makeJob({
      state: "CANCELLED",
      status_message: "cancelled",
      error: null,
      resume_state: null,
      version: 6,
    });
    const restarted = makeJob({
      state: "READY",
      status_message: "cancelled job restored to the configured queue",
      error: null,
      resume_state: null,
      version: 7,
    });
    vi.mocked(api.job).mockResolvedValue(cancelled);
    vi.mocked(api.restartJob).mockResolvedValue(restarted);
    vi.mocked(api.purgeJob).mockResolvedValue(undefined);
    const first = renderFailedJob();

    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Újraindítás" }));
    const restartDialog = screen.getByRole("dialog", { name: "Újraindítod a megszakított munkát?" });
    expect(within(restartDialog).getByText("A korábbi eredmények megmaradnak")).toBeInTheDocument();
    // Without saved settings there is nothing to change yet.
    expect(within(restartDialog).queryByRole("button", { name: "Beállítások módosítása" })).not.toBeInTheDocument();
    await user.click(within(restartDialog).getByRole("button", { name: "Újraindítás" }));
    await waitFor(() => expect(api.restartJob).toHaveBeenCalledWith("job-1", 6, false));
    first.unmount();

    vi.mocked(api.job).mockResolvedValue(cancelled);
    const second = renderFailedJob();
    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Munka törlése" }));
    const purgeDialog = screen.getByRole("dialog", { name: "Végleg törlöd ezt a munkát?" });
    expect(within(purgeDialog).getByText(/completed release-hez a rendszer nem nyúl/)).toBeInTheDocument();
    await user.type(within(purgeDialog).getByRole("textbox"), cancelled.name);
    await user.click(within(purgeDialog).getByRole("button", { name: "Munka végleges törlése" }));
    await waitFor(() => expect(api.purgeJob).toHaveBeenCalledWith("job-1", 6));
    second.unmount();
  });

  it("shows the tabs, the Actions menu and the restart dialog in English", async () => {
    setLanguage("en", { persist: false });
    const user = userEvent.setup();
    vi.mocked(api.job).mockResolvedValue(makeJob({
      state: "CANCELLED",
      status_message: "cancelled",
      error: null,
      resume_state: null,
      version: 6,
    }));
    renderFailedJob();

    await user.click(await screen.findByText("Actions"));
    expect(screen.getByRole("tab", { name: "Overview" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Settings" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Files and logs" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete job" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Restart" }));
    const dialog = screen.getByRole("dialog", { name: "Restart the cancelled job?" });
    expect(within(dialog).getByText("Earlier results are kept")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Restart" })).toBeInTheDocument();
    expect(screen.queryByText("Műveletek")).not.toBeInTheDocument();
  });

  it("offers a dedicated comparison continuation instead of the selection wizard", async () => {
    const user = userEvent.setup();
    const paused = makeJob({
      state: "NEEDS_REVIEW",
      resume_state: "COMPARISON",
      progress: 0.95,
      status_message: "fast comparison exceeded its bounded command/time budget",
      selection: {
        playlist_id: "00001",
        angle: 1,
        output_name: "Mintafilm.BluRay.x264",
        video: {
          detail_level: "beginner",
          temporal_filter: "progressive",
          crop: { left: 0, top: 0, right: 0, bottom: 0 },
          settings: {},
        },
        tracks: [],
        upload_images: false,
        dual_type_match: false,
      },
    });
    const resumed = makeJob({
      state: "COMPARISON",
      progress: 0.95,
      status_message: "fast comparison: preparing bounded samples",
      selection: paused.selection,
      version: 2,
    });
    vi.mocked(api.job).mockResolvedValue(paused);
    vi.mocked(api.resumeJob).mockResolvedValue(resumed);
    renderFailedJob();

    expect(await screen.findByText("A gyors comparison időkorlátja lejárt")).toBeInTheDocument();
    expect(screen.queryByText("Vizsgáld felül a beállításokat")).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Beállítások" }));
    expect(screen.getByText("A jóváhagyott terv változatlan")).toBeInTheDocument();
    expect(screen.getByText("Kötelező · régi mentés felülbírálva")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Terv ellenőrzése" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Áttekintés" }));
    await user.click(screen.getByRole("button", { name: "Folytatás a comparisontól" }));

    await waitFor(() => expect(api.resumeJob).toHaveBeenCalledWith("job-1"));
    expect(await screen.findByText("A munka folytatása elindult")).toBeInTheDocument();
  });

  it("resolves a language review on its own card instead of the generic notice", async () => {
    const reviewing = makeJob({
      state: "NEEDS_REVIEW",
      resume_state: "ENCODING",
      status_message: "one or more retained tracks need a confirmed language before encoding",
      version: 7,
    });
    vi.mocked(api.job).mockResolvedValue(reviewing);
    vi.mocked(api.jobReview).mockResolvedValue({
      state: "NEEDS_REVIEW",
      kind: "language",
      message: reviewing.status_message,
      details: {},
      resume_state: "ENCODING",
      upload: null,
      language: {
        languages: [{ code: "hun", bcp47: "hu" }],
        tracks: [{
          stream_id: "audio:4353", kind: "audio", codec: "dts", channels: 6, title: null,
          declared: "eng", detected: "hun", detected_confidence: 0.9, resolved: null, current: null,
          needs_confirmation: true, reason: "language_conflict_or_low_confidence", suggested: "hun",
        }],
      },
    });
    renderFailedJob();

    expect(await screen.findByText("Erősítsd meg a sávok nyelvét")).toBeInTheDocument();
    expect(screen.queryByText("Operátori ellenőrzés szükséges")).not.toBeInTheDocument();
    expect(api.jobReview).toHaveBeenCalledWith("job-1");
  });

  it("offers the upload reset card for a failed upload and reports a failed retry", async () => {
    const user = userEvent.setup();
    const failedUpload = {
      ...makeJob({ state: "UPLOAD_FAILED", status_message: "image upload failed; retry is safe", version: 3 }),
      allowed_operations: ["delete"],
    };
    vi.mocked(api.job).mockResolvedValue(failedUpload);
    vi.mocked(api.jobReview).mockResolvedValue({
      state: "UPLOAD_FAILED",
      kind: "upload_failed",
      message: failedUpload.status_message,
      details: {},
      resume_state: null,
      language: null,
      upload: {
        provider: "imgbb",
        uploaded_images: 3,
        largest_image_bytes: 1024,
        override: { provider: null, image_set: null, upload_images: null },
        hosts: [{ provider: "imgbb", max_upload_bytes: 32 * 1024 * 1024 }],
      },
    });
    vi.mocked(api.retryUpload).mockRejectedValue(new ApiError(409, "only UPLOAD_FAILED jobs can retry upload", null));
    renderFailedJob();

    expect(await screen.findByText("A képfeltöltés megszakadt")).toBeInTheDocument();
    await user.click(screen.getByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Feltöltés újra" }));
    expect(await screen.findByText("A feltöltés nem indítható újra")).toBeInTheDocument();
  });

  it("pins a durable pause request to the current control revision", async () => {
    const user = userEvent.setup();
    const running = {
      ...makeJob({ state: "ENCODING", progress: 0.34 }),
      control_state: "RUNNING" as const,
      control_revision: 4,
      allowed_operations: ["pause", "cancel"],
    };
    const pauseRequested = {
      ...running,
      control_state: "PAUSE_REQUESTED" as const,
      control_revision: 5,
      control_requested_at: "2026-08-16T12:00:00Z",
      allowed_operations: ["cancel"],
    };
    vi.mocked(api.job).mockResolvedValueOnce(running).mockResolvedValue(pauseRequested);
    vi.mocked(api.pauseJob).mockResolvedValue(pauseRequested);
    renderFailedJob();

    await user.click(await screen.findByRole("button", { name: "Szüneteltetés" }));

    await waitFor(() => expect(api.pauseJob).toHaveBeenCalledWith("job-1", 4));
    expect(await screen.findByText("A szüneteltetés kérése rögzítve")).toBeInTheDocument();
  });

  it("keeps completed cleanup and seeded release deletion as separate guarded actions", async () => {
    const user = userEvent.setup();
    const completed = {
      ...makeJob({
        state: "COMPLETED",
        output_path: "/completed/Release.Name/Release.Name.mkv",
        selection: { output_name: "Release.Name" },
        version: 8,
      }),
      allowed_operations: ["cleanup", "delete", "prepare_release", "delete_release"],
    };
    const outputSha = "a".repeat(64);
    vi.mocked(api.job).mockResolvedValue(completed);
    vi.mocked(api.jobStorage).mockResolvedValue({
      workspace_bytes: 4096,
      reclaimable_bytes: 2048,
      completed_release_bytes: 8192,
      release_present: true,
      cleanup_allowed: true,
      categories: [{ name: "work", bytes: 2048, file_count: 3, reclaimable: true, present: true }],
    });
    vi.mocked(api.artifacts).mockResolvedValue({
      items: [{
        id: "output-1",
        job_id: "job-1",
        scan_id: null,
        kind: "OUTPUT",
        name: "Release.Name.mkv",
        path: "/completed/Release.Name/Release.Name.mkv",
        mime_type: "video/x-matroska",
        sha256: outputSha,
        size_bytes: 8192,
        metadata: {},
        created_at: "2026-08-16T10:00:00Z",
      }],
      meta: { limit: 500, offset: 0, count: 1 },
    });
    vi.mocked(api.cleanupJob).mockResolvedValue(undefined);
    vi.mocked(api.deleteJobRelease).mockResolvedValue(undefined);
    vi.mocked(api.releasePreparations).mockResolvedValue([
      { id: "prep-2", job_id: "job-1", state: "READY", version: 12 },
      { id: "prep-1", job_id: "job-1", state: "FAILED", version: 4 },
    ]);
    const { queryClient } = renderFailedJob();

    const storageCard = (await screen.findByRole("heading", { name: "Tárhely és takarítás" })).closest("section");
    if (!storageCard) throw new Error("A tárhelykártya nem található");
    await user.click(within(storageCard).getByRole("button", { name: "Ideiglenes fájlok takarítása" }));
    const cleanupDialog = screen.getByRole("dialog", { name: "Kitakarítod az ideiglenes fájlokat?" });
    await user.click(within(cleanupDialog).getByRole("button", { name: "Takarítás" }));
    await waitFor(() => expect(api.cleanupJob).toHaveBeenCalledWith("job-1", 8));

    await user.click(screen.getByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: "Completed release törlése" }));
    const releaseDialog = screen.getByRole("dialog", { name: "Végleg törlöd a completed release-t?" });
    expect(within(releaseDialog).getByText(outputSha)).toBeInTheDocument();
    expect(within(releaseDialog).getByText('{"prep-1":4,"prep-2":12}')).toBeInTheDocument();
    queryClient.setQueryData(["release-preparations", "job-1"], [
      { id: "prep-1", job_id: "job-1", state: "READY", version: 99 },
    ]);
    await user.type(within(releaseDialog).getByRole("textbox"), "Release.Name");
    await user.click(within(releaseDialog).getByRole("checkbox", { name: /Kényszerített törlés külső vagy seedelt eredmény ellenére/ }));
    await user.click(within(releaseDialog).getByRole("button", { name: "Release végleges törlése" }));

    await waitFor(() => expect(api.deleteJobRelease).toHaveBeenCalledWith("job-1", {
      confirmation: "Release.Name",
      expected_sha256: outputSha,
      force_if_seeded: true,
      preparation_versions: { "prep-1": 4, "prep-2": 12 },
    }));
  });
});

describe("JobDetailPage player and statistics", () => {
  const completed = makeJob({ state: "COMPLETED", progress: 1, finished_at: "2026-08-02T18:00:00Z", output_path: "/completed/Mintafilm.mkv" });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.scans).mockResolvedValue({ items: [], meta: { limit: 100, offset: 0, count: 0 } });
    vi.mocked(api.artifacts).mockResolvedValue({ items: [], meta: { limit: 500, offset: 0, count: 0 } });
    vi.mocked(api.events).mockResolvedValue({ items: [], after_id: 0 });
    vi.mocked(api.jobStorage).mockResolvedValue({ workspace_bytes: 0, reclaimable_bytes: 0, completed_release_bytes: 0, categories: [] });
    vi.mocked(api.jobLive).mockResolvedValue({ step: null, timeline: [], now: 2_000 });
    vi.mocked(api.releasePreparations).mockResolvedValue([]);
    vi.mocked(api.jobStatistics).mockResolvedValue({
      job_id: "job-1",
      name: "Mintafilm",
      state: "COMPLETED",
      disc_type: "BD",
      content_type: "FILM",
      finished_at: "2026-08-02T18:00:00Z",
      encoder: "x264",
      crf: 17.75,
      preset: "slow",
      source_bytes: 30 * 1024 ** 3,
      output_bytes: 9 * 1024 ** 3,
      saved_bytes: 21 * 1024 ** 3,
      saved_percent: 70,
      media_seconds: 7200,
      frames: 172627,
      bitrate_kbps: 10200,
      encode_seconds: 3600,
      encode_fps: 47.95,
      realtime_factor: 2,
      total_seconds: 7000,
      quality: { vmaf_sample: 95.1, vmaf_target: 95, vmaf_scope: "auto-crf sample encodes", ssim_mean: 0.9812, psnr_mean_db: 43.2, comparison_samples: 24 },
      auto_crf: { status: "converged", chosen_crf: 17.75, probes: 3 },
    });
    vi.mocked(api.playerInfo).mockResolvedValue({
      duration_seconds: 7200,
      video: { codec: "h264", width: 1920, height: 1080, pix_fmt: "yuv420p", hdr: false, color_transfer: "bt709" },
      audio: [],
      subtitles: 0,
      chapters: [],
      previews: [],
      limits: { min_duration_seconds: 5, max_duration_seconds: 30, heights: [360, 480, 720] },
    });
  });

  function renderJob(job: ReturnType<typeof makeJob>) {
    vi.mocked(api.job).mockResolvedValue(job);
    return renderApp(
      <Routes>
        <Route path="/jobs/:jobId" element={<JobDetailPage />} />
      </Routes>,
      "/jobs/job-1",
    );
  }

  it("loads a finished job again as a new job, cleanly or with its settings", async () => {
    const user = userEvent.setup();
    vi.mocked(api.reloadJob).mockResolvedValue(makeJob({ id: "job-2", state: "QUEUED" }));
    renderJob({ ...completed, selection: { playlist_id: "00001", tracks: [] } });

    await user.click(await screen.findByText("Műveletek"));
    await user.click(screen.getByRole("button", { name: /Újrakezdés új munkaként/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/A kész munka és a kiadása változatlan marad/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: /Tiszta lappal/ })).toBeEnabled();
    await user.click(within(dialog).getByRole("button", { name: /Ugyanazokkal a beállításokkal/ }));

    await waitFor(() => expect(api.reloadJob).toHaveBeenCalledWith("job-1", completed.version, "same"));
  });

  it("offers the player tab and a statistics card for a completed job", async () => {
    const user = userEvent.setup();
    renderJob(completed);

    expect(await screen.findByText("Statisztika")).toBeInTheDocument();
    expect(await screen.findByText(/70,0%|70\.0%/)).toBeInTheDocument();
    expect(screen.getByText(/47\.95 fps/)).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: /Lejátszó/ }));
    expect(await screen.findByText("Beépített lejátszó")).toBeInTheDocument();
    expect(api.playerInfo).toHaveBeenCalledWith("job-1");
  });

  it("shows the running step with its percentage and the finished steps with their durations", async () => {
    vi.mocked(api.jobLive).mockResolvedValue({
      step: {
        schema_version: 1,
        key: "crop-scan",
        label: "Crop-keresés (GPU)",
        fraction: 0.42,
        detail: "49 / 117 perc",
        started_at: 1_000,
        updated_at: 1_100,
        eta_seconds: 140,
        metrics: {},
        side: { index: { label: "Forrásindex", fraction: null, done: true } },
      },
      timeline: [
        { key: "staging", label: "Lemezfájlok helyi másolata", started_at: 700, finished_at: 940, seconds: 240, outcome: "done" },
      ],
      now: 1_100,
    });
    renderJob(makeJob({ state: "ENCODING", progress: 0.16 }));

    expect(await screen.findByText("42.0%")).toBeInTheDocument();
    expect(screen.getByText("49 / 117 perc")).toBeInTheDocument();
    expect(screen.getByText("kész")).toBeInTheDocument();
    expect(screen.getByText("Lépések időtartama")).toBeInTheDocument();
    expect(screen.getByText("4:00")).toBeInTheDocument();
    expect(api.jobLive).toHaveBeenCalledWith("job-1");
  });

  it("hides a leftover step once the job no longer runs", async () => {
    vi.mocked(api.jobLive).mockResolvedValue({
      step: {
        schema_version: 1,
        key: "upload",
        label: "Képfeltöltés és lezárás",
        fraction: 0.5,
        detail: null,
        started_at: 1_000,
        updated_at: 1_000,
        eta_seconds: null,
        metrics: {},
        side: {},
      },
      timeline: [
        { key: "qc", label: "Minőségellenőrzés (QC)", started_at: 700, finished_at: 940, seconds: 240, outcome: "done" },
      ],
      now: 1_100,
    });
    renderJob(makeJob({ state: "UPLOAD_FAILED", progress: 0.98 }));

    expect(await screen.findByText("Minőségellenőrzés (QC)")).toBeInTheDocument();
    expect(screen.queryByText("Most fut")).not.toBeInTheDocument();
    expect(screen.queryByText("Képfeltöltés és lezárás")).not.toBeInTheDocument();
  });

  it("does not show the player or request statistics for an unfinished job", async () => {
    renderJob(makeJob({ state: "ENCODING", progress: 0.4 }));

    await screen.findByRole("tab", { name: /Áttekintés/ });
    expect(screen.queryByRole("tab", { name: /Lejátszó/ })).not.toBeInTheDocument();
    expect(api.jobStatistics).not.toHaveBeenCalled();
    expect(api.playerInfo).not.toHaveBeenCalled();
  });
});
