# Accofil BDEncode 4.3.10 release notes

Fix: the reference remux no longer keeps half the film in memory when the disc has a rare ("forced") subtitle. The local copy of the disc is no longer given up because of a moment without memory.

## Reference remux

The remux wrote nothing to disk until every stream had delivered data. On the UHD disc of Runner (2026) the first caption of a forced subtitle comes in the middle of the film, so everything before it piled up in memory and could have used up the machine's memory. At most 10 seconds of material wait now.

The content and the timing of the streams do not change. References made earlier stay valid.

## Local copy of the disc

On Windows the program first copies the disc to its own drive, because reading from there is much faster. During a fast copy, reading the Windows folder can report for a moment that there is no memory ("Cannot allocate memory"). That used to end the copy, and the remux then read the disc the slow way. The program now waits briefly and repeats the read.

The settings do not change.
