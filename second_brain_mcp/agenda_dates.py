"""Conservative date leads in eligible personal notes. No automatic calendar entries."""

import re
from datetime import date, timedelta

from .personal_records import DATE_ERROR, valid_date


def window(today, days_ahead):
    valid_date(today)
    try:
        return (date.fromisoformat(today) + timedelta(days=days_ahead)).isoformat()
    except OverflowError:
        raise ValueError(DATE_ERROR) from None


_NAMES = (
    "января январь january jan",
    "февраля февраль february feb",
    "марта март march mar",
    "апреля апрель april apr",
    "мая май may",
    "июня июнь june jun",
    "июля июль july jul",
    "августа август august aug",
    "сентября сентябрь september sep sept",
    "октября октябрь october oct",
    "ноября ноябрь november nov",
    "декабря декабрь december dec",
)
MONTHS = {s: n for n, forms in enumerate(_NAMES, 1) for s in forms.split()}
M = "(?:" + "|".join(MONTHS) + ")"
DATE = re.compile(
    rf"(?<![\w.-])(?:(?P<iso>[0-9]{{4}}-\d\d-\d\d)|"
    rf"(?P<d>\d{{1,2}})\.(?P<m>\d{{1,2}})\.(?P<y>\d{{4}})|"
    rf"(?:(?:(?P<alt>\d{{1,2}})(?:\s+(?:или|or|и|and)\s+|/))?(?P<first>\d{{1,2}})\s+(?P<month>{M})|"
    rf"(?P<name>{M})\s+(?P<last>\d{{1,2}})(?:st|nd|rd|th)?)"
    rf"(?:,?\s+(?P<year>\d{{4}}))?)(?!\w)",
    re.IGNORECASE,
)
CONTEXT = re.compile(
    r"\b(?:при[её]м|встреч|запис|договорил|визит|брон|аренд|выдач|прокат|возврат|вылет|прил[её]т|"
    r"перел[её]т|рейс|поездк|билет|отел|заезд|выезд|заселен|переезд|достав|получени|курьер|забра|"
    r"списан|плат[её]ж|оплат|заплат|срок|дедлайн|продлен|истека|страхов|запланир|"
    r"appointmen|meet|reserv|book|rent|pickup|pick up|check[ -]in|check[ -]out|flight|travel|"
    r"arriv|depart|deliver|courier|collect|payment|pay\b|due\b|deadline|renew|expir|scheduled)"
    r"[\w-]*\b",
    re.IGNORECASE,
)
TECHNICAL = re.compile(
    r"\b(?:API|TLS|HTTP|requests?|tokens?|webhooks?|build|pipeline|сертификат\S* TLS|запрос\w* (?:API|HTTP))\b",
    re.IGNORECASE,
)
CANCEL = re.compile(
    r"\b(?:отмен\w*|прошл\w*|несостоявш\w*|не состоится|cancel\w*|called off|example|пример)\b",
    re.IGNORECASE,
)
MOVED = re.compile(
    r"\b(?:перен\w+|сдвин\w+|rescheduled|moved|postponed)\s+(?:с\b.+?\s+на|на|to)\s+", re.IGNORECASE
)
REPORT = re.compile(
    r"^\s*,?\s*(?:[\w-]+\s+){0,2}(?:сообщил|сказал|написал|уточнил|подтвердил|reported|said|confirmed|wrote)",
    re.IGNORECASE,
)


def _date(match, anchor, alt=None):
    if match["iso"]:
        return date.fromisoformat(match["iso"])
    if match["d"]:
        return date(int(match["y"]), int(match["m"]), int(match["d"]))
    m = MONTHS[(match["month"] or match["name"]).casefold()]
    d = int(alt or match["first"] or match["last"])
    if match["year"]:
        return date(int(match["year"]), m, d)
    # Anchor to the note, never roll an old booking forward on every query.
    return date(anchor.year + int((m, d) < (anchor.month, anchor.day)), m, d)


def _lines(text):
    fence = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("~~~", "\x60\x60\x60")):
            if not fence:
                fence = line[:3]
            elif line.startswith(fence):
                fence = ""
            continue
        if (
            not line
            or fence
            or len(line) > 4096
            or raw.startswith(("    ", "\t"))
            or line.startswith((">", "- [", "* [", "+ [", "Related:", "http"))
        ):
            continue
        for sentence in re.split(r"(?<=[.!?;])\s+", line):
            if sentence and not CANCEL.search(sentence) and not TECHNICAL.search(sentence):
                yield sentence


def date_leads(documents, start, end):
    seen = set()
    for doc in documents.values():
        meta = doc["metadata"]
        if doc["state"] != "current" or meta.get("status", "active") not in ("active", "blocked"):
            continue
        try:
            anchor = date.fromisoformat((meta.get("created") or meta.get("updated") or "")[:10])
        except ValueError:
            anchor = None
        for sentence in _lines(doc["title"] + "\n" + doc["text"]):
            if not CONTEXT.search(sentence) and not CONTEXT.search(doc["title"]):
                continue
            moved = MOVED.search(sentence)
            for match in DATE.finditer(sentence):
                if moved and match.start() < moved.end():
                    continue
                if REPORT.search(sentence[match.end() :]):
                    continue
                inferred = not (match["year"] or match["iso"] or match["y"])
                if inferred and not anchor:
                    continue
                for alt in [match["alt"], None] if match["alt"] else [None]:
                    try:
                        found = _date(match, anchor, alt)
                    except (ValueError, OverflowError):
                        continue
                    if inferred and (found - anchor).days > 183:
                        continue
                    value = found.isoformat()
                    key = doc["path"], value
                    if not start <= value <= end or key in seen:
                        continue
                    seen.add(key)
                    i = max(0, match.start() - 180)
                    yield {
                        "date": value,
                        "inferred_year": inferred,
                        "title": doc["title"][:240],
                        "scope": doc["scope"],
                        "excerpt": sentence[i : i + 420],
                        "read_page": {"path": doc["path"], "expected_content_sha256": doc["sha256"]},
                    }
