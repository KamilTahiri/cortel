---
id: bug_020d12
title: Relative links broke when pages moved between folders
type: bugfix
project: Quill
status: active
created: '2026-10-22T16:00:00Z'
updated: '2026-10-22T16:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_57e551
tags:
- links
source_ref:
- src/build/link.ts:73
summary: Links were resolved against the output path instead of the source file, so moved pages linked to 404s.
---

**Root cause:** the link stage ran after render, when only output paths were known.

**Fix:** resolve against the source file in the link stage, and fail the build on unresolved links.
