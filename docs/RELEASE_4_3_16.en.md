# Accofil BDEncode 4.3.16 release notes

- **Remux on a host where the user has a login session:** eac3to (Wine) stopped without a message, and the remux failed with "bdencode-eac3to … exit code 1". Wine tried to write into `/run/user`, which the worker saw as read-only. That folder is now hidden from the worker, so Wine uses its temporary folder. Start a failed remux again with "Retry".
