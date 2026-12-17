---
id: dec_6285c3
title: 'Client search: one prebuilt index as static JSON'
type: decision
project: Quill
status: superseded
created: '2026-10-08T12:00:00Z'
updated: '2026-11-18T13:00:00Z'
supersedes: null
superseded_by: dec_71cb4a
relates_to:
- arch_57e551
tags:
- search
source_ref:
- src/build/search.ts
summary: The build writes one FTS-style JSON index that the browser downloads on first search.
---

Fine for small sites; the index is about 8% of the site's text size.
