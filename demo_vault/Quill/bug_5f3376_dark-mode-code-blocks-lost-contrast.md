---
id: bug_5f3376
title: Dark-mode code blocks lost contrast
type: bugfix
project: Quill
status: active
created: '2026-11-25T10:00:00Z'
updated: '2026-11-25T10:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_57e551
tags:
- theme
- accessibility
source_ref:
- src/theme/code.css
summary: Syntax colours were tuned for light mode only; comments fell to 2.1:1 on the dark background.
---

**Fix:** a separate dark token palette checked in CI against WCAG AA (4.5:1) for every token colour.
