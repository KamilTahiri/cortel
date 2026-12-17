---
id: dec_2a3f7c
title: Generate three fixed thumbnail sizes at upload time
type: decision
project: Lumen
status: active
created: '2026-06-18T16:00:00Z'
updated: '2026-06-18T16:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- dec_f7cf07
tags:
- images
- workers
source_ref:
- services/uploads/thumbs.go
summary: Workers render 160, 640 and 1280 px WebP thumbnails on upload instead of resizing on the fly.
---

**Why:** on-the-fly resizing needed a CDN with image transforms we cannot self-host cheaply.

**Rejected:** imgproxy in front of storage (another service to run for three sizes).
