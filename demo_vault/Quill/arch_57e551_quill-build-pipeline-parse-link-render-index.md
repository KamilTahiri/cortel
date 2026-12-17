---
id: arch_57e551
title: 'Quill build pipeline: parse, link, render, index'
type: architecture
project: Quill
status: active
created: '2026-10-01T10:00:00Z'
updated: '2026-10-01T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- wf_d05e51
tags:
- architecture
- typescript
- docs
source_ref:
- src/build/index.ts
summary: 'Quill turns a docs folder into a static site: parse Markdown, build the link graph, render pages, build search.'
---

Each stage is a pure function over the previous stage's output, cached by content hash:

1. **parse**: Markdown to an AST (unified/remark).
2. **link**: resolve relative links and anchors, report broken ones.
3. **render**: HTML with the theme.
4. **index**: the client-side search index.
