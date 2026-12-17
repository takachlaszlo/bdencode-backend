# Accofil BDEncode 4.3.13 release notes

Fixes: late sound and subtitles on discs that start with a short clip, the memory needed for TrueHD tracks, muxing again after external tracks, the sound of NTSC DVDs, and a way on after an unclear upload.

## Late sound and subtitles

On some discs the film consists of several clips, and the clock jumps where they meet. FFmpeg took a jump under 10 seconds for a pause and left a hole in the intermediate file. The hole vanished from the finished picture but not from the sound and the subtitles, so they were late from there to the end of the film. On the disc of Svengali (2013) it was 7.9 seconds from 33.9 seconds on.

- The program now works out from the disc's clips how large a jump must be closed. The intermediate file of other discs is made as before.
- Before encoding it compares the length of the intermediate file with the disc's, and stops when it finds a hole. It does the same when it checks the finished file, so jobs prepared by an older version do not slip through.
- A faulty intermediate file is not used again.

## Memory for TrueHD tracks

Checking the audio tracks loaded every packet of a track into memory at once, about 10 GB for the TrueHD track of a two-hour film. The list is now read row by row, and a few hundred MB are enough. The result of the check has not changed.

## Muxing again after external tracks

When a job finished with an external audio track or subtitle was muxed again with other settings, the check put the old file back in place of the new one. The old copy is now removed before a new mux.

## The sound of NTSC DVDs

An NTSC DVD always promises 29.97 pictures a second, but a film on it is usually stored as 23.976. Because of this the program slowed the sound taken from such a DVD by 25%. It now counts the pictures by their own time. PAL DVDs are not affected.

## Unclear upload

When the tracker's answer was unclear and the dupe check then found the upload, there was no way on for the release. You can now mark the hit of the same name with “This is my upload”. Nothing is uploaded again; only the seed starts. Aither hands out its torrent only with the upload's answer, so there you download it by hand.
