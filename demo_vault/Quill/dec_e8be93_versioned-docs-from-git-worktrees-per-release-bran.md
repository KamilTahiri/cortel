---
id: dec_e8be93
title: Versioned docs from git worktrees per release branch
type: decision
project: Quill
status: active
created: '2026-12-04T14:00:00Z'
updated: '2026-12-04T14:00:00Z'
supersedes: null
superseded_by: null
relates_to:
- arch_57e551
- dec_ae58de
- wf_d05e51
tags:
- versions
- git
source_ref:
- src/build/versions.ts
summary: Each release branch is checked out as a git worktree and built into /vX.Y/, sharing one cache.
---

**Why:** copying docs folders per version drifted; branches are already the source of truth.
