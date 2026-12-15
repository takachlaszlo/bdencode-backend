# Accofil BDEncode 4.3.8 release notes

New: a warning when FLAC would be made from a lossy source track.

## Background

The Scarecrow UHD disc only had plain 1509 kbps DTS 2.0. The track plan said FLAC 16, and the program made it without a word. Such a FLAC is no better than the original, while the release name suggests lossless audio.

## The change

- The track step shows a warning under the track when **FLAC** or **FLAC 16** is chosen for a lossy source (DTS, DTS-HD HRA, AC-3, E-AC-3, AAC, Opus). It also appears without a tracker profile.
- With the Aither or nCore profile, the plan check reports it too (`lossy_to_flac`) and suggests Copy.
- For a 1080p Aither encode the program no longer suggests FLAC 16 or E-AC-3 for a lossy source.
- The warning does not stop the job. An unrecognised codec gets no warning.
