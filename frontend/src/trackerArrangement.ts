import type { MediaStream, Playlist, TrackSelection } from "./api/types";
import { t } from "./i18n";
import { audioCodecFamily, type TrackerProfile } from "./releaseName";

/** Formats an nCore 1080p encode may not carry (backend NCORE_1080P_AUDIO): FLAC from a lossless source of at most 2.0, E-AC3 (DD+) 5.1, 1024 kbps otherwise. */
const NCORE_1080P_FORBIDDEN = new Set(["TRUEHD", "DTSHDMA", "DTSHDHRA", "DTSX", "LPCM"]);
/** What nCore 2160p does not allow among the disc's formats (backend NCORE_2160P_AUDIO): LPCM. */
const NCORE_2160P_FORBIDDEN = new Set(["LPCM"]);
/** The backend's lossless families: a FLAC made from one of these, up to 2.0, is allowed at 1080p. */
const LOSSLESS = new Set(["TRUEHD", "DTSHDMA", "DTSX", "FLAC", "LPCM"]);

/** What Aither's trumping rule calls lossless, for a live action encode up to 1080p. */
const AITHER_LOSSLESS = new Set(["TRUEHD", "DTSHDMA", "DTSX", "LPCM", "FLAC"]);

const ISO639_2_TO_BCP47: Record<string, string> = {
  hun: "hu", eng: "en", ger: "de", deu: "de", fre: "fr", fra: "fr", ita: "it", spa: "es",
  jpn: "ja", kor: "ko", chi: "zh", zho: "zh", rus: "ru", pol: "pl", cze: "cs", ces: "cs",
};

interface Entry {
  track: TrackSelection;
  stream: MediaStream;
  position: number;
  language: string;
  commentary: boolean;
  dub: boolean;
}

export interface TrackerArrangement {
  tracks: TrackSelection[];
  /** Notes on what changed, for the wizard, in the current interface language. */
  notes: string[];
}

function languageOf(track: TrackSelection, stream: MediaStream): string {
  const code = (track.language ?? "").toLowerCase();
  if (code) return ISO639_2_TO_BCP47[code] ?? code.split("-")[0];
  const bcp47 = stream.language?.bcp47 ?? "";
  return bcp47 ? bcp47.split("-")[0].toLowerCase() : "und";
}

function entries(tracks: TrackSelection[], playlist: Playlist, kind: "audio" | "subtitle"): Entry[] {
  const position = new Map(playlist.streams.map((stream, index) => [stream.id, index]));
  return tracks.flatMap((track) => {
    const stream = playlist.streams.find((item) => item.id === track.stream_id);
    if (!stream || stream.kind !== kind) return [];
    return [{
      track,
      stream,
      position: position.get(stream.id) ?? 0,
      language: languageOf(track, stream),
      commentary: stream.roles.includes("commentary"),
      dub: stream.roles.includes("dub"),
    }];
  }).sort((left, right) => left.position - right.position);
}

function originalLanguage(audio: Entry[]): string | null {
  const spoken = audio.filter((item) => !item.commentary);
  return (spoken.find((item) => !item.dub && item.language !== "und")
    ?? spoken.find((item) => item.language !== "hu" && item.language !== "und")
    ?? spoken[0])?.language ?? null;
}

const LANGUAGE_NAMES: Record<string, { hu: string; en: string }> = {
  hu: { hu: "magyar", en: "Hungarian" },
  en: { hu: "angol", en: "English" },
  de: { hu: "német", en: "German" },
  fr: { hu: "francia", en: "French" },
  it: { hu: "olasz", en: "Italian" },
  es: { hu: "spanyol", en: "Spanish" },
  ja: { hu: "japán", en: "Japanese" },
};
const languageName = (code: string) => {
  const name = LANGUAGE_NAMES[code];
  return name ? t(name.hu, name.en) : code;
};

function videoHeight(playlist: Playlist): number {
  return playlist.streams.find((stream) => stream.kind === "video")?.video?.height ?? 0;
}

/** A 2160p source: the output keeps the source's size, whichever encoder makes it. */
function isUhd(playlist: Playlist): boolean {
  return videoHeight(playlist) > 1088;
}

function isAitherLiveAction1080p(playlist: Playlist, contentType: string | undefined): boolean {
  const height = videoHeight(playlist);
  return height > 0 && height <= 1080 && (contentType ?? "").toUpperCase() !== "ANIME";
}

/** An external (fitted) track's language, as the plan's languages are written. */
function externalLanguage(code: string): string {
  const lower = code.toLowerCase();
  return ISO639_2_TO_BCP47[lower] ?? lower.split("-")[0];
}

function aitherAudioChange(stream: MediaStream, action: TrackSelection["action"]): "eac3" | "flac16" | null {
  if (action !== "copy" && action !== "flac") return null;
  if (!AITHER_LOSSLESS.has(audioCodecFamily(stream.codec, stream.codec_profile))) return null;
  if ((stream.channels ?? 0) > 2) return "eac3";
  return "flac16";
}

function aitherAudioNote(language: string, stream: MediaStream, change: "eac3" | "flac16"): string {
  const name = languageName(language);
  const source = stream.codec_profile || stream.codec;
  if (change === "flac16") {
    return t(
      `A(z) ${name} ${source} sáv 16 bites FLAC lesz: az Aither 1080p encode-on a veszteségmentes hangot legfeljebb 2 csatornánál és így engedi.`,
      `The ${name} ${source} track becomes 16-bit FLAC: at 1080p Aither allows lossless audio only up to 2 channels and in this form.`,
    );
  }
  const downmix = (stream.channels ?? 0) > 6;
  return t(
    `A(z) ${name} ${source} sáv E-AC3 (DD+) 5.1, 1024 kbps lesz, mert a veszteségmentes többcsatornás hang miatt az Aitheren az 1080p encode trumpolható${downmix ? `; a(z) ${stream.channels} csatorna 5.1-re keveredik` : ""}.`,
    `The ${name} ${source} track becomes E-AC3 (DD+) 5.1, 1024 kbps, because lossless multichannel audio makes a 1080p encode trumpable on Aither${downmix ? `; the ${stream.channels} channels are downmixed to 5.1` : ""}.`,
  );
}

/**
 * The audio default when Aither is chosen for an encode: only lossless tracks
 * the operator kept change, and the plan's other choices stay as they are.
 */
export function aitherEncodeAudio(
  profile: TrackerProfile,
  tracks: TrackSelection[],
  playlist: Playlist,
  contentType?: string,
): TrackerArrangement {
  if (profile !== "aither" || !isAitherLiveAction1080p(playlist, contentType)) return { tracks, notes: [] };
  const notes: string[] = [];
  const changed = tracks.map((track) => {
    const stream = playlist.streams.find((item) => item.id === track.stream_id);
    if (!stream || stream.kind !== "audio") return track;
    const change = aitherAudioChange(stream, track.action);
    if (!change) return track;
    notes.push(aitherAudioNote(languageOf(track, stream), stream, change));
    return { ...track, action: change };
  });
  return { tracks: changed, notes };
}

/**
 * Rearrange a track plan for a tracker's rules: allowed languages and formats,
 * output order and the default audio.  Choices the operator already made to
 * omit a track are kept; everything changed is explained in ``notes``.
 * Whether nCore's 2160p rules apply follows the video's height.
 * ``externalLanguages``: the fitted external audio tracks' languages (ISO 639-2);
 * like the backend, they count as dubs.
 */
export function arrangeForTracker(
  profile: TrackerProfile,
  tracks: TrackSelection[],
  playlist: Playlist,
  options: { contentType?: string; externalLanguages?: string[] } = {},
): TrackerArrangement {
  if (profile === "none") return { tracks, notes: [] };
  const { contentType } = options;
  const external = new Set((options.externalLanguages ?? []).map(externalLanguage));
  const uhd = isUhd(playlist);
  const notes: string[] = [];
  const updates = new Map<string, Partial<TrackSelection>>();
  const update = (id: string, change: Partial<TrackSelection>) => updates.set(id, { ...updates.get(id), ...change });

  const audio = entries(tracks, playlist, "audio");
  const original = originalLanguage(audio);
  const permitted = profile === "ncore"
    ? new Set(["hu", "en", "de", ...(original ? [original] : [])])
    : new Set(["en", ...(original ? [original] : [])]);
  const actionOf = (item: Entry) => updates.get(item.track.stream_id)?.action ?? item.track.action;

  // The original-language track is mandatory; nCore is about the Hungarian dub as well.
  // A fitted external Hungarian dub already is that Hungarian track.
  for (const language of profile === "ncore" && !external.has("hu") ? ["hu", original] : [original]) {
    if (!language || audio.some((item) => !item.commentary && item.language === language && actionOf(item) !== "omit")) continue;
    const candidate = audio.find((item) => !item.commentary && item.language === language && (language === "hu" || !item.dub))
      ?? audio.find((item) => !item.commentary && item.language === language);
    if (!candidate) continue;
    update(candidate.track.stream_id, { action: "copy" });
    notes.push(t(
      `A(z) ${languageName(language)} hang bekerült a tervbe${language === original ? " (az eredeti nyelvű hang kötelező)" : ""}.`,
      `The ${languageName(language)} audio was added to the plan${language === original ? " (the original-language audio is mandatory)" : ""}.`,
    ));
  }

  for (const item of audio) {
    if (actionOf(item) === "omit") continue;
    if (!item.commentary && !permitted.has(item.language)) {
      update(item.track.stream_id, { action: "omit" });
      notes.push(t(
        `A(z) ${languageName(item.language)} hang kimarad: ${profile === "ncore" ? "az nCore csak magyar, angol, német és eredeti nyelvű hangot enged" : "Aitheren csak az eredeti és az angol hang mehet"}.`,
        `The ${languageName(item.language)} audio is omitted: ${profile === "ncore" ? "nCore only allows Hungarian, English, German and original-language audio" : "Aither only allows the original and English audio"}.`,
      ));
      continue;
    }
    const family = audioCodecFamily(item.stream.codec, item.stream.codec_profile);
    if (profile === "aither" && isAitherLiveAction1080p(playlist, contentType)) {
      const change = aitherAudioChange(item.stream, actionOf(item));
      if (change) {
        update(item.track.stream_id, { action: change });
        notes.push(aitherAudioNote(item.language, item.stream, change));
      }
    }
    if (profile === "ncore" && actionOf(item) === "copy" && (uhd ? NCORE_2160P_FORBIDDEN : NCORE_1080P_FORBIDDEN).has(family)) {
      const source = item.stream.codec_profile || item.stream.codec;
      const name = languageName(item.language);
      const resolution = uhd ? "2160p" : "1080p";
      if (LOSSLESS.has(family) && (item.stream.channels ?? 0) > 0 && (item.stream.channels ?? 0) <= 2) {
        update(item.track.stream_id, { action: "flac" });
        notes.push(t(
          `A(z) ${name} ${source} sáv FLAC lesz: ${resolution}-n az nCore ezt a formátumot nem engedi, a legfeljebb 2.0-s veszteségmentes hangot FLAC-ként igen.`,
          `The ${name} ${source} track becomes FLAC: nCore does not allow this format at ${resolution}, but allows lossless audio of at most 2.0 as FLAC.`,
        ));
        continue;
      }
      update(item.track.stream_id, { action: "eac3" });
      const downmix = (item.stream.channels ?? 0) > 6;
      if (uhd) {
        notes.push(t(
          `A(z) ${name} ${source} sáv E-AC3 (DD+) 5.1, 1024 kbps lesz: az nCore a többcsatornás LPCM-et nem engedi.${downmix ? " A 7.1 5.1-re keveredik (FFmpeg-gel 7.1-es E-AC3 nem készíthető)." : ""}`,
          `The ${name} ${source} track becomes E-AC3 (DD+) 5.1, 1024 kbps: nCore does not allow multichannel LPCM.${downmix ? " The 7.1 is downmixed to 5.1 (FFmpeg cannot make 7.1 E-AC3)." : ""}`,
        ));
        continue;
      }
      notes.push(t(
        `A(z) ${languageName(item.language)} ${item.stream.codec_profile || item.stream.codec} sáv E-AC3 (DD+) 5.1, 1024 kbps lesz: 1080p-n az nCore nem engedi a veszteségmentes hangot.${downmix ? " A 7.1 5.1-re keveredik (FFmpeg-gel 7.1-es E-AC3 nem készíthető)." : ""}`,
        `The ${languageName(item.language)} ${item.stream.codec_profile || item.stream.codec} track becomes E-AC3 (DD+) 5.1, 1024 kbps: nCore does not allow lossless audio at 1080p.${downmix ? " The 7.1 is downmixed to 5.1 (FFmpeg cannot make 7.1 E-AC3)." : ""}`,
      ));
    }
  }

  // TrueHD on Blu-ray carries its own AC-3 core (same PID): it is the compatibility track
  // both trackers want (nCore: DD@640, Aither: DD/DD+), kept as it is.
  const compatFor = new Map<string, Entry>();
  for (const item of audio) {
    if (actionOf(item) !== "copy" || audioCodecFamily(item.stream.codec, item.stream.codec_profile) !== "TRUEHD" || item.stream.pid === null) continue;
    const core = audio.find((other) => other !== item && other.stream.pid === item.stream.pid && other.stream.codec.toLowerCase() === "ac3");
    if (!core) continue;
    compatFor.set(item.track.stream_id, core);
    if (actionOf(core) !== "copy") {
      update(core.track.stream_id, { action: "copy" });
      notes.push(t(
        `A(z) ${languageName(item.language)} TrueHD AC3-magja kompatibilitási sávként megmarad (újrakódolás nélkül).`,
        `The AC3 core of the ${languageName(item.language)} TrueHD is kept as the compatibility track (without re-encoding).`,
      ));
    }
  }
  const cores = new Set([...compatFor.values()].map((item) => item.track.stream_id));

  const kept = audio.filter((item) => actionOf(item) !== "omit" && !cores.has(item.track.stream_id));
  const rank = (item: Entry): number => {
    if (item.commentary) return 9;
    if (profile === "ncore" && item.language === "hu") return 0;
    if (item.language === original) return 1;
    if (item.language === "en") return 2;
    return 3;
  };
  const orderedAudio = [...kept]
    .sort((left, right) => rank(left) - rank(right) || left.position - right.position)
    .flatMap((item) => {
      const core = compatFor.get(item.track.stream_id);
      return core ? [item, core] : [item];
    });
  orderedAudio.forEach((item, index) => update(item.track.stream_id, { order: index, default: index === 0 }));
  if (orderedAudio.length && orderedAudio[0].position !== Math.min(...kept.map((item) => item.position))) {
    notes.push(t(
      `Az első és alapértelmezett hang: ${languageName(orderedAudio[0].language)}.`,
      `First and default audio: ${languageName(orderedAudio[0].language)}.`,
    ));
  }

  const subtitles = entries(tracks, playlist, "subtitle");
  // External audio counts as a dub, as in the backend's check.
  const dubbed = new Set([...orderedAudio.filter((item) => !item.commentary).map((item) => item.language), ...external]);
  const subtitleRank = (item: Entry): number => {
    const kind = item.track.subtitle_kind === "forced" ? 0 : item.stream.roles.includes("sdh") ? 2 : 1;
    if (profile === "ncore" && item.language === "hu") return kind;
    if (item.language === original) return 3 + kind;
    if (profile === "aither" && item.language === "en") return 3 + kind;
    return 6 + kind;
  };
  const keptSubtitles = subtitles.filter((item) => {
    if (item.track.action === "omit") return false;
    if (profile === "ncore" && item.track.subtitle_kind === "forced" && !dubbed.has(item.language)) {
      update(item.track.stream_id, { action: "omit" });
      notes.push(t(
        `A(z) ${languageName(item.language)} forced felirat kimarad: az nCore csak szinkronnal rendelkező nyelvhez enged forced feliratot.`,
        `The ${languageName(item.language)} forced subtitle is omitted: nCore only allows forced subtitles for a language with a dub.`,
      ));
      return false;
    }
    return true;
  });
  [...keptSubtitles]
    .sort((left, right) => subtitleRank(left) - subtitleRank(right) || left.position - right.position)
    .forEach((item, index) => update(item.track.stream_id, { order: orderedAudio.length + index }));

  // Omitted tracks go to the end, in disc order, so every order stays unique.
  let next = orderedAudio.length + keptSubtitles.length;
  const omitted = [...audio, ...subtitles]
    .filter((item) => (updates.get(item.track.stream_id)?.action ?? item.track.action) === "omit")
    .sort((left, right) => left.position - right.position);
  for (const item of omitted) update(item.track.stream_id, { order: next++, ...(item.stream.kind === "audio" ? { default: false } : {}) });

  return {
    tracks: tracks.map((track) => ({ ...track, ...updates.get(track.stream_id) })),
    notes,
  };
}

/** Output order of the retained tracks, for display. */
export function plannedOrder(tracks: TrackSelection[], playlist: Playlist): Array<{ track: TrackSelection; stream: MediaStream }> {
  return [...tracks]
    .filter((track) => track.action !== "omit")
    .sort((left, right) => left.order - right.order)
    .flatMap((track) => {
      const stream = playlist.streams.find((item) => item.id === track.stream_id);
      return stream && stream.kind !== "video" ? [{ track, stream }] : [];
    });
}
