# Accofil BDEncode 4.3.19 release notes

- **Dolby Vision could be lost:** with a looping playlist much longer than the film on the disc, the film's DV layer was never probed and the film looked like plain HDR10. Every recommended playlist is now probed.
- **Wrong recommendation:** a playlist that replays a few files many times (menu loop, decoy) is no longer marked as recommended. Discs already scanned need a new job.
