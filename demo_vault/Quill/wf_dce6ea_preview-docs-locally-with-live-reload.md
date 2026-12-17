---
id: wf_dce6ea
title: Preview docs locally with live reload
type: workflow
project: Quill
status: active
created: '2026-10-12T09:00:00Z'
updated: '2026-10-12T09:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_57e551
tags:
- dev-env
source_ref:
- src/cli/dev.ts
summary: '`quill dev` serves the site, watches the docs folder and rebuilds only changed pages, reloading the browser.'
---

Uses the same content-hash cache as production builds, so a one-page edit rebuilds in under 100 ms.
