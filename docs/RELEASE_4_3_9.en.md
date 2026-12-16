# Accofil BDEncode 4.3.9 release notes

Fix: the track analysis no longer reads the film to its end when the disc has a rare ("forced") subtitle. It also tells subtitle languages more reliably.

## The bug

The track analysis reads six samples of 30 seconds. Reading a sample went on until every subtitle stream had shown its first caption after the sample. In a forced subtitle stream that can be half an hour later. On the UHD disc of Runner (2026) one sample read 15 GB and took eleven and a half minutes.

## The change

- The read stops as soon as any stream passes the end of the sample. The same sample now takes 6 seconds and yields the same captions.
- This covers disc folders and remux MKV sources.
- The settings do not change.

## Telling a subtitle's language

The program always took colour 0 of a PGS subtitle as transparent. On the disc of Runner it is the white fill of the letters, so the OCR only saw their outlines, and Hungarian was suggested for the German subtitle. The disc's own palette now decides what is transparent.
