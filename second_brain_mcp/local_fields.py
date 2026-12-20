"""Bind an offline reader span to a named field and distinguish competing events.

Prompts are for the two local models only. Check the original constraints
against the full records, including text outside the ranked windows.
"""

import math
import re
from dataclasses import dataclass

from .answer_context import is_answer_qualifier_sentence
from .retrieval import search_terms

_COUNT = r"(?<![\w.,-])(?:\d{1,3}(?:,\d{3})+|\d+)(?!\w|[.,]\d)"
_TESTS = re.compile(r"(" + _COUNT + r") (?:\w+ )?tests?\b", re.IGNORECASE)
_ASSIGN = re.compile(
    r"""(?<![\w.-])([a-z_]\w*(?:\.[a-z_]\w*)+)\s*[:=]\s*["']?(-?\d+)["']?(?![\w"']|[.,]\d)""", re.IGNORECASE
)
_PATH = r"(/[\w-]+(?:/[\w-]+)+)(?![\w/-]|\.\w)"
_APP = r"\b(?:app(?:lication)?|code) (?:repos?(?:itory)?|source|code)\b"
_LOCATION = re.compile(
    _APP + r"(?:/[\w-]+)* (?:now |was )?(?:lives? in|is at|moved to|located at) " + _PATH, re.IGNORECASE
)
_WHERE = re.compile(
    r"where [^?]*?\bapp(?:lication)? repo(?:sitory)? after "
    r"(?:\w+ )?(?:split(?:ting)?|separat(?:ed|ing)) [\w -]+ and \w+ repo(?:s|sitories)\??",
    re.IGNORECASE,
)
_SWITCH = re.compile(
    r"\b(?:switch\w*|replac\w*|roll(?:ed)? back|moved|cutover|transition\w*)\b", re.IGNORECASE
)
_CLOCK = re.compile(r"(?<![\d:])((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?) UTC\b", re.IGNORECASE)
_FIXED = re.compile(
    r"\bfixed(?: \w+){0,4} (?:took|lasted) (\d+(?:\.\d+)? (?:ms|s|seconds?|milliseconds?))\b", re.IGNORECASE
)
_DOUBT = re.compile(
    r"\b(?:actually|mistake|changed to|incorrect|supersedes|replaced|instead of|"
    r"wrong|corrected|retracted|cancelled|never|not|only if|unless|proposed|planned|"
    r"could|might|should|would|possibly|if|except|failed to|removed|reverted|later moved|"
    r"or(?=\s+(?:[-/\d]|\w+\.\w+)))\b",
    re.IGNORECASE,
)
_REVERSAL = re.compile(
    r"\b(?:corrected|retracted|wrong|incorrect|no longer|now disabled|changed (?:to|from)|reversed)\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_DAY = re.compile(r"\b(" + "|".join(_MONTHS) + r") (\d{1,2})(?:,? (\d{4}))?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Field:
    kind: str
    prompt: str
    key: str = ""


@dataclass(frozen=True)
class Rival:
    body: str
    close_match: bool
    same_revision: bool


def identify(query, revisions):
    q = query.lower().strip()
    if len(revisions) == 1:
        (rev,) = revisions
        if re.match(r"сколько тестов\b", q):
            return Field("tests", f"How many tests passed when release {rev} was deployed?", rev)
        if re.match(r"how many tests passed\b", q):
            return Field("tests", query, rev)
        if re.match(r"(?:at )?what time\b", q) and _SWITCH.search(q):
            return Field("switch", query, rev)
        if re.match(r"how long\b", q) and re.search(r"\bfixed\b", q):
            return Field("duration", query, rev)
    if not revisions and _WHERE.fullmatch(q) and q.count(" and ") == 1:
        return Field("location", "Where does the application source live after the repository split?")
    if re.match(r"(?:which|what) sysctl\b", q):
        return Field("sysctl", query)
    keys = re.findall(r"\b[a-z][a-z0-9]*_\w+\b", query)
    if len(keys) == 1 and re.match(
        r"(?:како\w+ лимит (?:длины|символов)|what (?:is |was )?the character limit)\b", q
    ):
        return Field("limit", f"What is the character limit for {keys[0]}?", keys[0])
    return None


def _date_matches(query, text):
    for date in re.findall(r"\b\d{4}-\d\d-\d\d\b", query):
        if date not in text:
            return False
    for match in _DAY.finditer(query.lower()):
        month, day, year = match.groups()
        iso = f"-{_MONTHS.index(month) + 1:02}-{int(day):02}"
        if not re.search(
            r"\b(?:" + re.escape(match[0]) + "|" + (year or r"\d{4}") + iso + r")\b", text, re.IGNORECASE
        ):
            return False
    return True


_ALIASES = {
    "application": r"app(?:lication)?",
    "app": r"app(?:lication)?",
    "repos": r"repos|repositories",
    "repository": r"repo(?:sitory|sitories)?",
    "repo": r"repos?|repository",
    "code": "source|code",
    "split": "split|separated",
    "splitting": "split|separated",
    "workaround": "workaround|mitigation",
    "character": "characters?",
    "incremental": "incremental(?:ly)?",
    "refresh": "refresh(?:ed)?",
    "миграци": "migration",
    "архив": "archive",
    "ноутбук": "laptop",
    "кеш": "cache",
    "кэш": "cache",
    "временн": "temporal",
    "данн": "data",
    "локальн": "local",
}
_GRAMMAR = {
    "duration": {"long", "take", "release", "commit"},
    "location": {"we", "put", "after", "move"},
    "switch": {"we", "away", "switch", "time", "commit", "release"},
    "tests": {
        "many",
        "passed",
        "tests",
        "release",
        "сколько",
        "тестов",
        "прошло",
        "прошли",
        "при",
        "релизе",
        "выпуске",
        "с",
        "для",
    },
    "limit": {"какой", "лимит", "длины", "символов", "мешал", "с", "из", "для"},
    "sysctl": {"we", "leave", "set", "sysctl"},
}


def _matches_scope(field, query, body, sentence):
    """Account for every modifier left after the field, date and revision.

    In particular, an unknown Russian modifier must not disappear when the
    models see English. Require evidence for it or leave the decision local.
    """
    q = query.casefold()
    if field.kind == "switch" and not re.search(r"\butc\b.*\bfrom " + re.escape(field.key), q):
        return False
    if field.kind == "tests" and not re.search(r"\b(?:passed|прошло|прошли)\b", q):
        return False
    if re.search(r"\b(?:не|not|never|remove|removed|without|except|excluding|before|each|per)\b", q):
        return False
    q = re.sub(r"\b\d{4}-\d\d-\d\d\b", " ", _DAY.sub(" ", q))
    scope = sentence if field.kind in {"duration", "switch"} else body
    for word in set(search_terms(q)) - _GRAMMAR[field.kind] - {field.key}:
        stem = re.sub(r"(?:его|ого|ых|ые|и|ем|а)$", "", word) if re.search("[а-я]", word) else word
        pattern = _ALIASES.get(stem, re.escape(word))
        if not re.search(r"\b(?:" + pattern + r")\b", scope, re.IGNORECASE):
            return False
    return True


def _revision(field, text):
    return re.search(r"\b" + re.escape(field.key) + r"[a-f0-9]*\b", text, re.IGNORECASE)


def _number(field, sentence, body):
    if field.kind == "tests":
        counts = _TESTS.findall(sentence)
        if (
            len(counts) == 1
            and len(_TESTS.findall(body)) == 1
            and _revision(field, sentence)
            and re.search(r"\b(?:commit|deploy\w*|release)\b", sentence, re.IGNORECASE)
            and re.search(r"\btests?\b.{0,80}\bpassed\b", sentence, re.IGNORECASE)
            and not re.search(r"\b(?:fail\w*|skip\w*|pending|or)\b", sentence, re.IGNORECASE)
        ):
            return counts[0]
    if field.kind == "limit":
        limit = re.search(
            r"\b"
            + re.escape(field.key)
            + r" (?:content |length )?limit (?:of |is |was )?("
            + _COUNT
            + r" characters)\b",
            sentence,
        )
        if limit and len(re.findall(r"\b" + re.escape(field.key) + r"\b.{0,32}\blimit\b", body)) == 1:
            return limit[1]
    return None


def _measurement(field, query, body, sentence):
    if field.kind == "switch":
        direction = r"\bswitched (?:away )?from " + re.escape(field.key) + r"[a-f0-9]*\b"
        if (
            re.search(direction, sentence, re.IGNORECASE)
            and _date_matches(query, sentence)
            and len(_CLOCK.findall(sentence)) == 1
            and len(_SWITCH.findall(body)) == 1
        ):
            return _CLOCK.search(sentence)[1]
    if field.kind == "duration":
        durations = _FIXED.findall(body)
        if len(durations) != 1 or not _FIXED.search(sentence):
            return None
        if re.search(r"\b(?:or|between|until)\b", sentence, re.IGNORECASE):
            return None
        return durations[0]
    return None


def _literal(field, query, body, sentence):
    if field.kind in ("tests", "limit"):
        return _number(field, sentence, body)
    if field.kind == "location":
        paths = _LOCATION.findall(body)
        if (
            len(paths) == 1
            and _LOCATION.search(sentence)
            and re.search(r"\b(?:split|separated)\b", body, re.IGNORECASE)
        ):
            return paths[0]
    if field.kind == "sysctl":
        pairs = _ASSIGN.findall(body)
        files = re.findall(r"[\w.-]+\.ya?ml\b", query, re.IGNORECASE)
        if (
            len(pairs) == 1
            and _ASSIGN.search(sentence)
            and re.search(r"\bsysctls?\b", sentence, re.IGNORECASE)
            and all(f in body for f in files)
        ):
            return pairs[0][0]
    return _measurement(field, query, body, sentence)


def _qualified(sentences, index):
    neighbors = sentences[max(0, index - 1) : index + 2]
    return any(is_answer_qualifier_sentence(s) or _REVERSAL.search(s) for s in neighbors)


def extract(field, query, body, prediction):
    """A high-margin span must identify exactly one well-formed, attributed fact."""
    if not prediction or not _date_matches(query, body):
        return None
    span, margin = prediction
    if not span or len(span) > 160 or not math.isfinite(margin) or margin < 1:
        return None
    if field.kind in {"tests", "duration", "switch"}:
        ids = re.findall(r"\b" + re.escape(field.key) + r"[a-f0-9]*\b", body.lower())
        if not ids or not all(max(ids, key=len).startswith(rev) for rev in set(ids)):
            return None
    sentences = _SENTENCE.split(body)
    matches = []
    for i, text in enumerate(sentences):
        if span not in text:
            continue
        value = _literal(field, query, body, text)
        if not value or value not in text:
            continue
        allowed = {value}
        if field.kind == "sysctl":
            allowed.add(_ASSIGN.search(text)[0])
        if field.kind == "limit":
            allowed.add(value.split()[0])
        if field.kind == "switch":
            allowed.add(value + " UTC")
        if (
            span not in allowed
            or len(text) > 600
            or _DOUBT.search(text)
            or not _matches_scope(field, query, body, text)
            or _qualified(sentences, i)
        ):
            return None
        matches.append((value, text.strip()))
    return matches[0] if len(matches) == 1 else None


def compatible(field, quote, rival):
    """Veto rival assertions even with low scores. A mention alone is not an event."""
    body = rival.body
    competing = rival.close_match or rival.same_revision
    if field.kind == "sysctl":
        key, value = _ASSIGN.search(quote).groups()
        mentions = re.findall(r"(?<![\w.-])" + re.escape(key) + r"(?![\w.-])", body)
        if not mentions:
            return not competing and not (
                _ASSIGN.search(body) and re.search(r"\bsysctls?\b", body, re.IGNORECASE)
            )
        if _ASSIGN.findall(body) != [(key, value)] * len(mentions):
            return False
        # Docker's pull policy isn't a negation of an earlier assignment.
        sentences = _SENTENCE.split(body)
        return not any(
            _DOUBT.search(re.sub(r"--pull[ =]never\b", "", s)) or _qualified(sentences, i)
            for i, s in enumerate(sentences)
            if key in s
        )
    if field.kind == "location":
        if re.search(_APP + r".{0,80}(?: /|moved|located|lives?)", body, re.IGNORECASE):
            return False
        return not competing or bool(
            re.search(r"\b(?:backup|restore)\b", body, re.IGNORECASE)
            and re.search(r"\bverifi\w+\b", body, re.IGNORECASE)
        )
    if field.kind == "limit":
        return not competing and not re.search(
            r"\b" + re.escape(field.key) + r"\b.{0,80}\b(?:limit|characters|bytes)\b", body, re.IGNORECASE
        )
    if rival.close_match:
        return False
    if field.kind == "switch":
        return not (
            rival.same_revision
            and (
                _SWITCH.search(body)
                or re.search(r"\bdeployed (?:away )?from " + re.escape(field.key), body, re.IGNORECASE)
            )
        )
    if field.kind == "duration":
        if re.search(r"\bfixed\b.{0,70}\b(?:took|refresh\w*|\d+ ms)\b", body, re.IGNORECASE):
            return False
        return not rival.same_revision or bool(
            re.search(r"\bdeployed [0-9a-f]{7,40} from " + re.escape(field.key), body, re.IGNORECASE)
            and not re.search(r"\b(?:fixed|baseline|incremental)\b", body, re.IGNORECASE)
        )
    return not rival.same_revision
