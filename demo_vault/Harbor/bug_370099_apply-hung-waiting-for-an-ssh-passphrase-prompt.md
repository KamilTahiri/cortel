---
id: bug_370099
title: Apply hung waiting for an SSH passphrase prompt
type: bugfix
project: Harbor
status: active
created: '2026-07-09T15:00:00Z'
updated: '2026-07-09T15:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_ec0f13
tags:
- ssh
source_ref:
- src/transport/ssh.rs:57
summary: With agent forwarding off, ssh prompted for a key passphrase on a hidden TTY and apply waited forever.
---

**Root cause:** we spawned `ssh` without `BatchMode=yes`, so it could prompt.

**Fix:** always pass `-o BatchMode=yes -o ConnectTimeout=10`; a missing key now fails fast with a clear error.
