import { describe, expect, it } from "vitest";
import type { MediaStream, Playlist, TrackSelection } from "./api/types";
import { aitherEncodeAudio, arrangeForTracker, plannedOrder } from "./trackerArrangement";

const stream = (id: string, kind: "audio" | "subtitle", codec: string, extra: Partial<MediaStream> = {}): MediaStream => ({
  id, index: 0, pid: null, kind, codec, codec_profile: null, language: null, title: null, channels: null,
  channel_layout: null, sample_rate: null, bit_depth: null, default: false, forced: false, roles: [],
  object_audio: false, video: null, ...extra,
});

const playlist = {
  streams: [
    stream("en", "audio", "truehd", { channels: 8, roles: ["main"], object_audio: true }),
    stream("hu", "audio", "dts", { channels: 6, codec_profile: "DTS", roles: ["dub"] }),
    stream("fr", "audio", "ac3", { channels: 6, roles: ["dub"] }),
    stream("comm", "audio", "ac3", { channels: 2, roles: ["commentary"] }),
    stream("de-forced", "subtitle", "hdmv_pgs_subtitle"),
    stream("en-full", "subtitle", "hdmv_pgs_subtitle"),
    stream("hu-full", "subtitle", "hdmv_pgs_subtitle"),
    stream("hu-forced", "subtitle", "hdmv_pgs_subtitle"),
  ],
} as unknown as Playlist;

const track = (stream_id: string, language: string, order: number, extra: Partial<TrackSelection> = {}): TrackSelection => ({
  stream_id, action: "copy", language, name: null, default: order === 0, order, ...extra,
});

const tracks: TrackSelection[] = [
  track("en", "eng", 0),
  track("hu", "hun", 1),
  track("fr", "fre", 2),
  track("comm", "eng", 3),
  track("de-forced", "ger", 4, { subtitle_kind: "forced" }),
  track("en-full", "eng", 5, { subtitle_kind: "full" }),
  track("hu-full", "hun", 6, { subtitle_kind: "full" }),
  track("hu-forced", "hun", 7, { subtitle_kind: "forced" }),
];

/** The same streams behind a video of the given height (2160: nCore's UHD rules). */
const withVideo = (source: Playlist, height: number): Playlist => ({
  ...source,
  streams: [{ ...stream("v", "audio", "hevc"), kind: "video", video: { height } } as unknown as MediaStream, ...source.streams],
});

const byId = (list: TrackSelection[]) => Object.fromEntries(list.map((item) => [item.stream_id, item]));

describe("arrangeForTracker", () => {
  it("puts the Hungarian dub first for nCore and converts lossless audio at 1080p", () => {
    const result = arrangeForTracker("ncore", tracks, playlist);
    const arranged = byId(result.tracks);
    expect(arranged.fr.action).toBe("omit");
    expect(arranged.en.action).toBe("eac3");
    expect(arranged["de-forced"].action).toBe("omit");
    expect(plannedOrder(result.tracks, playlist).map((item) => item.stream.id)).toEqual([
      "hu", "en", "comm", "hu-forced", "hu-full", "en-full",
    ]);
    expect([arranged.hu.default, arranged.en.default, arranged.comm.default]).toEqual([true, false, false]);
    expect(result.notes.join(" ")).toMatch(/francia hang kimarad/);
    expect(result.notes.join(" ")).toMatch(/7\.1 5\.1-re keveredik/);
    expect(result.notes.join(" ")).toMatch(/német forced felirat kimarad/);
  });

  it("keeps lossless audio at 2160p for nCore", () => {
    expect(byId(arrangeForTracker("ncore", tracks, withVideo(playlist, 2160)).tracks).en.action).toBe("copy");
  });

  it("keeps only the original and English audio for Aither", () => {
    const result = arrangeForTracker("aither", tracks, playlist);
    const arranged = byId(result.tracks);
    expect([arranged.hu.action, arranged.fr.action, arranged.en.action]).toEqual(["omit", "omit", "copy"]);
    expect(plannedOrder(result.tracks, playlist).slice(0, 2).map((item) => item.stream.id)).toEqual(["en", "comm"]);
    expect(arranged.en.default).toBe(true);
  });

  it("brings back an omitted Hungarian dub and the original track", () => {
    const omitted = tracks.map((item) => (item.stream_id === "hu" || item.stream_id === "en" ? { ...item, action: "omit" as const } : item));
    const result = arrangeForTracker("ncore", omitted, withVideo(playlist, 2160));
    const arranged = byId(result.tracks);
    expect([arranged.hu.action, arranged.en.action]).toEqual(["copy", "copy"]);
    expect(result.notes.join(" ")).toMatch(/magyar hang bekerült/);
    expect(result.notes.join(" ")).toMatch(/angol hang bekerült a tervbe \(az eredeti nyelvű hang kötelező\)/);
  });

  it("keeps the TrueHD's own AC-3 core right after it as the compatibility track", () => {
    const withCore = {
      streams: [
        stream("thd", "audio", "truehd", { pid: 4352, channels: 8, roles: ["main"] }),
        stream("thd-core", "audio", "ac3", { pid: 4352, channels: 6, roles: ["main"] }),
        stream("hu", "audio", "ac3", { pid: 4353, channels: 6, roles: ["dub"] }),
      ],
    } as unknown as Playlist;
    const plan = [track("thd", "eng", 0), track("thd-core", "eng", 1, { action: "omit" }), track("hu", "hun", 2)];
    const result = arrangeForTracker("ncore", plan, withVideo(withCore, 2160));
    expect(plannedOrder(result.tracks, withCore).map((item) => item.stream.id)).toEqual(["hu", "thd", "thd-core"]);
    expect(result.notes.join(" ")).toMatch(/AC3-magja kompatibilitási sávként megmarad/);
    // At 1080p the TrueHD becomes E-AC3 itself, so its core is not added.
    const converted = arrangeForTracker("ncore", plan, withCore);
    expect(byId(converted.tracks)["thd-core"].action).toBe("omit");
  });

  it("changes nothing without a tracker profile", () => {
    expect(arrangeForTracker("none", tracks, playlist)).toEqual({ tracks, notes: [] });
  });

  it("gives every track a unique order", () => {
    const orders = arrangeForTracker("ncore", tracks, playlist).tracks.map((item) => item.order);
    expect(new Set(orders).size).toBe(orders.length);
  });
});

describe("nCore's rules by video height, LPCM and external dubs", () => {
  const lpcm = {
    streams: [
      stream("en71", "audio", "pcm_bluray", { channels: 8, roles: ["main"] }),
      stream("en20", "audio", "pcm_bluray", { channels: 2, roles: ["main"] }),
      stream("hu-forced", "subtitle", "hdmv_pgs_subtitle"),
    ],
  } as unknown as Playlist;
  const plan = [
    track("en71", "eng", 0),
    track("en20", "eng", 1),
    track("hu-forced", "hun", 2, { subtitle_kind: "forced" }),
  ];

  it("treats a 1080p source as 1080p whatever the encoder, and a 2160p one as UHD", () => {
    expect(byId(arrangeForTracker("ncore", tracks, withVideo(playlist, 1080)).tracks).en.action).toBe("eac3");
    expect(byId(arrangeForTracker("ncore", tracks, withVideo(playlist, 2160)).tracks).en.action).toBe("copy");
  });

  it("converts LPCM at 2160p: multichannel to E-AC3, stereo to FLAC", () => {
    const result = arrangeForTracker("ncore", plan, withVideo(lpcm, 2160));
    const after = byId(result.tracks);
    expect([after.en71.action, after.en20.action]).toEqual(["eac3", "flac"]);
    expect(result.notes.join(" ")).toMatch(/többcsatornás LPCM-et nem engedi/);
  });

  it("makes stereo lossless audio FLAC at 1080p, as the backend allows", () => {
    const after = byId(arrangeForTracker("ncore", plan, withVideo(lpcm, 1080)).tracks);
    expect([after.en71.action, after.en20.action]).toEqual(["eac3", "flac"]);
  });

  it("counts an external Hungarian dub: the Hungarian forced subtitle stays", () => {
    expect(byId(arrangeForTracker("ncore", plan, lpcm).tracks)["hu-forced"].action).toBe("omit");
    const result = arrangeForTracker("ncore", plan, lpcm, { externalLanguages: ["hun"] });
    expect(byId(result.tracks)["hu-forced"].action).toBe("copy");
    expect(result.notes.join(" ")).not.toMatch(/forced felirat kimarad/);
  });
});

describe("Aither's audio at 1080p", () => {
  const video = { ...stream("v", "audio", "h264"), kind: "video", video: { height: 1080 } } as unknown as MediaStream;
  const sources = [
    stream("en51", "audio", "dts", { channels: 6, codec_profile: "DTS-HD MA", roles: ["main"] }),
    stream("en71", "audio", "truehd", { channels: 8, roles: ["main"] }),
    stream("it20", "audio", "dts", { channels: 2, codec_profile: "DTS-HD MA", roles: ["main"] }),
    stream("dd", "audio", "ac3", { channels: 6, roles: ["main"] }),
  ];
  const film = { ...playlist, streams: [video, ...sources] } as Playlist;
  const plan = sources.map((item, order) => ({ stream_id: item.id, action: "copy", language: null, name: null, default: false, forced: false, subtitle_kind: null, order })) as TrackSelection[];
  const uhd = { ...film, streams: [{ ...video, video: { height: 2160 } }, ...sources] } as Playlist;

  it("makes surround E-AC3 and stereo 16-bit FLAC, and leaves lossy tracks alone", () => {
    const result = aitherEncodeAudio("aither", plan, film, "FILM");
    const after = byId(result.tracks);
    expect([after.en51.action, after.en71.action, after.it20.action, after.dd.action]).toEqual(["eac3", "eac3", "flac16", "copy"]);
    expect(result.notes.join(" ")).toMatch(/8 csatorna 5\.1-re keveredik/);
    expect(result.notes).toHaveLength(3);
  });

  it("changes nothing for other profiles, 2160p or anime", () => {
    expect(aitherEncodeAudio("ncore", plan, film, "FILM").tracks).toBe(plan);
    expect(aitherEncodeAudio("none", plan, film, "FILM").tracks).toBe(plan);
    expect(aitherEncodeAudio("aither", plan, uhd, "FILM").tracks).toBe(plan);
    expect(aitherEncodeAudio("aither", plan, film, "ANIME").tracks).toBe(plan);
  });

  it("is what the arrangement button does too, and an omitted track stays omitted", () => {
    const omitted = plan.map((item) => (item.stream_id === "en71" ? { ...item, action: "omit" } : item)) as TrackSelection[];
    const after = byId(arrangeForTracker("aither", omitted, film, { contentType: "FILM" }).tracks);
    expect(after.en51.action).toBe("eac3");
    expect(after.en71.action).toBe("omit");
  });
});
