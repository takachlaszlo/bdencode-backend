# Accofil BDEncode 4.3.12 release notes

Fixes: another website can no longer send commands to the program, the right angle on multi-angle discs, the restart after a wrong crop, the subtitle language, and four faults in the wizard.

## Requests from other websites

The program was meant to refuse changing requests that another website starts from the browser. The check looked at the start of the address, and because of the `/encoder` prefix it matched no request at all. It now covers every changing request. The program's own interface and clients without a browser work as before.

## Multi-angle discs

The program counts the angles from 1, FFmpeg from 0. Choosing angle 1 therefore encoded the disc's 2nd angle. Now the chosen angle is encoded. Discs with one angle were not affected.

## Restart after a wrong crop

When the full check finds that the automatic crop would cut picture, the job stops and asks for a restart. The restarted job used to stop at the same place, because it took the old preparation for valid. It now prepares the film again, looks at every frame and keeps the whole picture.

## The subtitle language

One "ok" in a Cyrillic subtitle was enough to call it English at 99 %. A decision now needs at least three known words and 5 % of all words; below that the language stays unknown and you set it.

## Wizard

- A track name can contain spaces.
- A track set to 16-bit FLAC is kept when a job is opened again or loaded with the same settings.
- Loading a job again also keeps its external audio and subtitle sources. Their fit has to be approved again in the new job.
- A new external source added after one was removed no longer overwrites the remaining one.
