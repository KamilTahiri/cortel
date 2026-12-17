---
id: dec_8c45ee
title: 'Feed ranking v2: engagement score with 48 h decay'
type: decision
project: Lumen
status: superseded
created: '2026-07-22T10:00:00Z'
updated: '2026-10-14T15:00:00Z'
supersedes: dec_79fbab
superseded_by: dec_427e35
relates_to:
- arch_0d1044
tags:
- feed
- ranking
source_ref:
- services/feed/score.go
summary: Posts are ranked by likes and comments with exponential 48 h decay, recomputed every five minutes.
---

**Why:** beta users missed popular posts from the morning by the evening.

Scores live in a `feed_scores` table refreshed by a cron job; the query joins it on post id.
