---
title: Clover OpenClaw Gateway and SQLite Storage
type: decision
status: active
privacy: personal
created: 2026-06-26
valid_from: 2026-06-26
tags: [synthetic-evaluation, storage, telegram]
---
# Clover OpenClaw Gateway and SQLite Storage

## Synthetic deployment policy

This document describes a fictional evaluation deployment, not the production service.

Telegram writes proceed without an extra confirmation, protected by a
narrow Telegram channel allowlist, server-side validation, and audit records.
Messages from channels outside the allowlist are rejected before any write.

Second Brain vector embeddings are stored in a SQLite file rather than JSON.
Future vector search work should build on this SQLite cache path. The raw wiki
documents remain Markdown and do not become embedding blobs.
