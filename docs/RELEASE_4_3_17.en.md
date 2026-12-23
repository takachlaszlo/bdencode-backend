# Accofil BDEncode 4.3.17 release notes

- **Phantom stream at the end of a disc:** when FFmpeg thinks it meets, while reading, a stream that is not among the tracks and does not go into the film (`probed stream N failed`, e.g. in the last bytes of a file), the job no longer stops for source damage. Errors on the tracks and on any stream that goes into the film still stop it. A stopped job continues after a retry.
