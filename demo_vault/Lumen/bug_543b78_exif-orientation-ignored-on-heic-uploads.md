---
id: bug_543b78
title: EXIF orientation ignored on HEIC uploads
type: bugfix
project: Lumen
status: active
created: '2026-08-02T13:00:00Z'
updated: '2026-08-02T13:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- dec_2a3f7c
tags:
- images
- heic
source_ref:
- services/uploads/thumbs.go:142
summary: HEIC thumbnails came out sideways because the decoder dropped the orientation tag; we now rotate before resizing.
---

**Root cause:** the HEIC decoder returns raw pixels without applying EXIF orientation, unlike the JPEG path.

**Fix:** read orientation from the container and rotate explicitly; a fixture per orientation guards it.
