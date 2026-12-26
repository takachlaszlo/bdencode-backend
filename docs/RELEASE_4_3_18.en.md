# Accofil BDEncode 4.3.18 release notes

- **Remux sources, audio and subtitle tracks:** the check of the final file allows a timestamp difference of up to 5 ms (was 3 ms), because muxing can smooth a remux's uneven timestamps. Packet count, size, duration and content must still match exactly. A stopped job continues after a retry or resume without re-encoding.
