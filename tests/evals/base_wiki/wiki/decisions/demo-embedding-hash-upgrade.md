---
title: Clover Embedding Hash Upgrade Regression Repair
type: decision
status: active
privacy: personal
created: 2026-06-26
valid_from: 2026-06-26
tags: [synthetic-evaluation, regression]
---
# Clover Embedding Hash Upgrade Regression Repair

The fictional embedding hash schema-upgrade regression incorrectly discarded
valid embeddings when only metadata changed. The repair separates the content
hash from the metadata hash. Valid embeddings survive the content hash schema
upgrade, while a real change to indexed text still requires new vectors.
