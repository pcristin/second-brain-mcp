"""Bound draft input only. The checker always uses the original complete records."""

import re


def draft_window(text: str, query: str) -> str:
    """Keep the opening, two matched passages with context, and any late updates."""
    if len(text) <= 6000:
        return text
    terms = set(re.findall(r"\w{3,}", query.casefold()))

    def overlap(start):
        words = re.findall(r"\w{3,}", text[start : start + 1100].casefold())
        return len(terms.intersection(words))

    starts = sorted(range(0, len(text), 1000), key=overlap, reverse=True)[:2]
    windows = [(0, 400), (len(text) - 1400, len(text))]
    windows.extend(
        (max(0, start - 640), min(len(text), start + 1740)) for start in starts
    )
    merged = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return "\n[…]\n".join(text[a:b] for a, b in merged)
