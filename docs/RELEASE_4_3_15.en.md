# Accofil BDEncode 4.3.15 release notes

- **TrueHD in the final check:** a packet inside the finished audio track that has no timestamp no longer stops the job with "audio duration evidence is incomplete". A missing timestamp at the start or end of the track is still an error.
- **Packet timeline:** the same interior gap no longer fails the audio timeline comparison.
- Comparison of **multi-clip films and sources without B-frames** is fixed.
- **UHD discs:** messages about an unmapped "Unknown: none" stream no longer count as source damage.
- **VC-1 sources:** the check no longer runs into a timeout.
- The disc scan no longer adds a spare, language-less M2TS clip when it found a playlist.
