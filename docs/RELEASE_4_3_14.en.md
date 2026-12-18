# Accofil BDEncode 4.3.14 release notes

The remaining points of the external code audit: real bugs fixed in security, upload and seeding, encoding, the job queue, the web UI and the installer. Points that turned out to be false were left alone.

## Security

- **Credentials helper:** the root helper wrote keys into the operator's folder and followed symlinks while doing so. Another program running on the same machine could gain root this way. Every step now works through an open descriptor of the folder and never follows a link.
- **qBittorrent address and password:** link-local, multicast and unspecified IP addresses are refused, and so is a bad port. When the address changes, the old password is no longer sent anywhere at once, and it is deleted.
- **Public text:** the MediaInfo uploaded to nCore is cleaned the same way as Aither's. Log and command-line redaction recognises more secret forms.
- **FFmpeg paths:** file names containing an apostrophe or a colon reach the filters correctly.
- **ISO extraction:** member names in a disc image are checked strictly, and paths with spaces are handled correctly.
- Only ncore.pro cookies are kept from the nCore cookie export. The GitHub workflows use pinned action versions.

## Upload and seeding

- **nCore:** your own upload is also found by its Hungarian title, so the duplicate check before upload works, and an unclear nCore upload can be adopted.
- **Deleting a finished release:** the seeding folder and the torrent files are removed too; 50–80 GB no longer stays behind.
- **qBittorrent:** a torrent with missing files is rechecked and started. A stopped torrent is no longer reported as seeding.
- Pieces are at most 16 MiB. File order in the torrent is the same on every system.
- HDR10, HDR10Plus and DoVi are no longer lost from the tracker name. A 1080p x265 encode is no longer treated as UHD by the nCore rules. The comparison block is no longer duplicated in the Aither description.

## Encoding and checks

- **Chapter boundaries:** the keyframe lands exactly on the chapter's first frame, not one frame later. This affects encodes with a tracker profile; an unfinished one restarts its encode once.
- FLAC can be made from a 20-bit source.
- The DTS-ES core of a 6.1 DTS-HD MA no longer fails the check.
- **External sources:** a subtitle that spans a cut no longer stays on through an inserted scene. Audio can be time-stretched from a 44.1 kHz source and for 24 or 25 fps targets. A replaced subtitle file is noticed.
- One bad playlist no longer stops the whole disc scan.

## Job queue

- An error in the background source check no longer restarts the encode forever; it now shows as a failure.
- When a pause coincides with an error, the worker keeps running and the reason for the error is not lost.
- A damaged maintenance journal no longer stops the web UI from starting.
- Links left in a job folder no longer break the storage view and cleanup.
- A full disk is no longer reported as an "image upload failure".
- Statistics count retried encodes correctly, and the log shows the summary of very long encodes correctly.

## Web UI

- The wizard's step 3 can be left even when the output name is empty. Only one default audio track can be set at a time.
- **Tracker arrangement:** external Hungarian dubs are taken into account (subtitles and name). Resolution is decided by picture height. LPCM becomes FLAC where the tracker allows it.
- **Release panel:** the audio codec, language and resolution come from the disc's data.
- Moving to another job resets its tabs. Tall dialogs scroll. Tracker settings are not overwritten while you edit them.

## Installer

- Only the current release and the two before it are kept. Until now every update left about 1 GB behind.
- A package install interrupted by a power cut is finished before the rollback.
- An unplugged source drive no longer keeps the web UI from starting.
- A lock file created by root at boot no longer stops the services from starting.
- The uninstaller also removes the nCore cookies and the WSL web page config.

The documentation now describes how 4.x works: torrent, upload and seeding.
