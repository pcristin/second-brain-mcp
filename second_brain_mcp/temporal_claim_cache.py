"""Bounded process-local reuse of immutable extraction, never selected answers."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import fields
import hashlib
import sys
from threading import Lock

from .claim_extraction import extract_page_claims
from .claim_models import Claim


class TemporalClaimCache:
    def __init__(self, *, max_entries: int = 256, max_bytes: int = 4 * 1024 * 1024):
        self.max_entries = max(0, int(max_entries))
        self.max_bytes = max(0, int(max_bytes))
        self._lock = Lock()
        self._entries: OrderedDict[tuple[str, str], tuple[tuple[Claim, ...], int]] = OrderedDict()
        self._bytes = 0

    def claims(self, path: str, text: str) -> tuple[Claim, ...]:
        """Caller must read/validate source before lookup; no authority is cached.

        Paths participate in claim IDs; all metadata and text participate in the
        digest. Time-dependent selection is performed by the caller on every use.
        Extraction runs outside the cache lock (and acquires no vault locks).
        """
        key = (path, hashlib.sha256(text.encode('utf-8')).hexdigest())
        with self._lock:
            existing = self._entries.get(key)
            if existing is not None:
                self._entries.move_to_end(key)
                return existing[0]
        claims = extract_page_claims(path, text)
        # Count retained keys, containers, records and field values conservatively;
        # shared strings are counted repeatedly. Full source text is not retained.
        weight = sys.getsizeof(key) + sum(sys.getsizeof(value) for value in key)
        weight += sys.getsizeof(claims) + 256  # ordered-dict/entry bookkeeping
        for claim in claims:
            weight += sys.getsizeof(claim) + sys.getsizeof(vars(claim))
            weight += sum(sys.getsizeof(getattr(claim, field.name)) for field in fields(claim))
        if not self.max_entries or weight > self.max_bytes:
            return claims
        with self._lock:
            existing = self._entries.get(key)
            if existing is not None:
                self._entries.move_to_end(key)
                return existing[0]
            while self._entries and (len(self._entries) >= self.max_entries
                                     or self._bytes + weight > self.max_bytes):
                _, (_, removed_weight) = self._entries.popitem(last=False)
                self._bytes -= removed_weight
            self._entries[key] = (claims, weight)
            self._bytes += weight
        return claims


TEMPORAL_CLAIMS = TemporalClaimCache()
