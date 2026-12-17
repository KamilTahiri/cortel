---
id: dec_d10357
title: One unified/remark pipeline for all Markdown
type: decision
project: Quill
status: active
created: '2026-10-03T14:00:00Z'
updated: '2026-10-03T14:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_57e551
tags:
- markdown
source_ref:
- src/build/parse.ts
summary: All Markdown goes through a single unified pipeline with our plugins, instead of mixing parsers per feature.
---

**Why:** two parsers disagreed about lists inside admonitions.
