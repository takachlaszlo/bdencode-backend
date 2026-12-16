# Accofil BDEncode 4.3.11 release notes

Fix: on a disc with a rare ("forced") subtitle, harmless messages at the end of the film no longer stop the job as "source corruption".

## The bug

When the sound on the disc lasts longer than the picture, FFmpeg reports the sound packets cut at the end of the film as "Packet corrupt". The program lets these go when the end of the film decodes cleanly under a strict check. For that it has to know where in the film the message belongs, and it read this from FFmpeg's time. That time follows the stream furthest behind. On the UHD disc of Runner (2026) a rare forced subtitle kept it at 1:30:48 at the end of the film, so the program took the messages for damage eight minutes before the end.

## The change

The program places the message by the number of frames when the log covers the whole film. Damage reported inside the film stops the job as before.

The settings do not change. A stopped job can be continued after the update.
