"""Conservative checks for a missing value in fast, lexical recall.

A highly ranked page can match a subject without even mentioning the
requested kind of value. A clue keeps the usual ranking intact. It never
verifies an answer.
"""

import re

from .recall_temporal import linked_query_paths
from .retrieval import search_terms


_COMPOUND = re.compile(r"[.?!;\n]|\b(?:and|or|plus)\b", re.I)
_NON_ASCII_WORD = re.compile(r"[^\W\d_a-zA-Z]")
_FILLER = frozenset(
    "there if else before after can could may should would will have has had we us our you your "
    "me my he him his she her they them their this that these those use uses".split()
)
_PRICE = r"prices?|costs?|fees?|fares?|budgets?|charges?"
_TIME = r"seconds?|minutes?|hours?|days?|weeks?|months?|years?"
_NUMBER = (
    r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|million|dozen|single|pair|both|half|couple"
)
_DENIAL = (r"none|never|unlimited|unrestricted|without limit|forbidden|prohibited|"
           r"not (?:allowed|permitted|applicable|available|known|recorded)|unknown")
_PAYMENT = (r"free|complimentary|included|waived|paid|pay|payment|charged|"
            r"pounds?|dollars?|euros?|cents?|pence|usd|gbp|eur|cash|money")
_CURRENCY = r"[$€£¥₹₽]|\d[.,]\d{2}\b(?!\s*[ap]\.?m\b)"
_VALUE = r"(?<!\d)[:=]\s*\d"
_PAYING = (r"how much (?:did|do|does|will|would)(?= .*\b(?:costs?|pay|paid|spend|spent|charge[ds]?|price|fee)\b)|"
           r"what (?:does|did|do|will) (?P<item>.+) (?:cost|charge|pay)(?= for\b|\?)")
_COUNTED = re.compile(
    r"^how many (?P<object>\w+(?: \w+){0,3}?) (?:can|could|may|does|did|do|will|would|are|were)\b",
    re.I,
)
_CALENDAR = re.compile(r"\b(?:(?:in|from|since|during|until|through) (?:19|20)\d\d|\d{4}-\d\d-\d\d)\b", re.I)
_DATE = (r"\b(?:\d{1,2}[/-]\d{1,2}|\d{1,2}\.\d{1,2}\.\d{2,4}|"
         r"\d{4}[/.-]\d{1,2}[/.-]\d{1,2}|\d{1,2}(?:st|nd|rd|th))\b")
_HOUR = r"(?:[01]?\d|2[0-3]|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_CLOCK = (r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b|\b(?:0?\d|1[0-2])\s*[ap]\.?m\b|"
          rf"\b(?:at|by|from|around|past|opens?|starts?) {_HOUR}\b|\b{_HOUR}(?: to |[-–]){_HOUR}\b")
_PHONE = (r"\b\d{7,15}\b|\b\d{3}[-. ]\d{4}\b|\+\d(?:[ ().-]*\d){6,14}\b|"
          r"\b\d{2,5}[-. ]\d{3,4}[-. ]\d{3,4}\b|\b(?:\d{2}[-. ]){3,4}\d{2}\b")


def _field(name: str, question: str, words: str, symbols: str):
    return (name, re.compile(r"^(?:" + question + r")\b", re.I),
            re.compile(symbols + r"|\b(?:" + words + r"|" + _DENIAL + r")\b", re.I))


def _attribute(noun: str) -> str:
    # "What is the entry fee for ...?" but leave "How do I pay the fee?"
    # and "Which route leads to the budget hotel?" to ordinary recall.
    return (r"(?:(?:what|which)(?:['’]s| (?:is|was|are|were))?|(?:is|are) there)"
            r"(?: (?:a|an|the|our|my))?(?P<modifier>(?: \w+(?:['’]s)?){0,2}) (?:" + noun + r")"
            r"(?= (?:of|for|on|at|in|to|does|did|is|was)\b|\?)")


# Match questions narrowly and possible answers generously. A named
# field, its units, a paraphrase or an explicit denial can all be useful.
_FIELDS = (
    _field("year", r"(?:in )?(?:what|which) year", r"years?|century|decade", r"\b\d{4}s?\b"),
    _field("date", r"(?:on )?(?:what|which) date|" + _attribute("date|deadline"),
           r"dates?|deadline|january|february|march|april|may|june|july|august|september|"
           r"october|november|december|today|yesterday|tomorrow|week|month|\w+day|"
           r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec", _DATE),
    _field("time", r"(?:at )?(?:what|which) time",
           r"time|hours?|minutes?|clock|midnight|noon|dawn|dusk|sunrise|sunset|"
           r"morning|afternoon|evening|night|before|after|until|when|late|early", _CLOCK),
    _field("frequency", r"how (?:many times|often)",
           r"once(?! (?:we|they|he|she|it|you|i|the)\b)|twice|thrice|times|always|every|daily|weekly|monthly|annually|"
           r"as often|frequency|anytime|again|no limit|per|up to|maximum|quota|limit",
           _VALUE + r"|\d\s*[x×]|\b(?:get|allowed|permits?) \d"),
    _field("duration", r"how long|how much time|how many (?:" + _TIME + r")|" + _attribute("duration"),
           _TIME + r"|duration|since|until|forever|indefinitely|permanent|overnight|immediately|"
           r"as long|length|long|short|fortnight|indefinite|metres?|meters?|feet|miles?|inches",
           _VALUE + r"|\d\s*(?:ms|s|min|h|hrs?|d|wk|mo|yr|[ck]?m|ft|mi)\b"),
    _field("weight", r"how heavy|" + _attribute("weight"),
           r"weigh\w*|heavy|light|pounds?|ounces?|(?:milli|kilo)?grams?|kilos?|tons?|tonnes?",
           _VALUE + r"|\d\s*(?:[mk]?g|oz|lbs?)\b"),
    _field("price", _attribute(_PRICE) + "|" + _PAYING,
           _PRICE + r"|" + _PAYMENT, _CURRENCY + "|" + _VALUE),
    _field("rate", _attribute("rates?"), r"rates?|per|percent|percentage", _CURRENCY + r"|%|/\w"),
    _field("email", _attribute(r"e-?mail(?: address)?"), r"e-?mail|contact|inbox", "@"),
    _field("phone", _attribute(r"(?:phone|telephone|mobile)(?: number)?"),
           r"phone|telephone|mobile|call|contact|extension|ext|tel", _PHONE),
    _field("model", _attribute(r"model(?: number)?"),
           r"models?|make|brand|series|product|manufacturer|version|use[sd]?|using|picked|chose|bought",
           r'[\d"“”\x60]|(?-i:\b[A-Z]{2,}\b|(?<=\w )[A-Z][a-z]{2,})'),
    _field("quantity", r"how many|how much|" + _attribute("number"),
           _NUMBER + r"|" + _PAYMENT + r"|no|any|all|several|few|many|count|number|plenty|lot", r"\d"),
)


def _has_value(detail: str, query: str, subject: set[str], billed: set[str],
               clue: re.Pattern, ranked: list[dict], pages: dict[str, dict], previous: set[str]) -> bool:
    remaining = 128_000
    # A matched predecessor can supply the old name, never a value.
    # Follow the same bounded, same-scope links as temporal selection.
    aliases = {hit["path"]: set() for hit in ranked}
    for path in previous:
        targets = aliases.keys() & linked_query_paths({path}, pages)
        if not targets:
            continue
        title = pages[path]["title"]
        remaining -= len(title)
        if remaining < 0:
            return True
        terms = subject.intersection(search_terms(title))
        for target in targets:
            aliases[target].update(terms)

    matches = []
    for hit in ranked:
        page = pages[hit["path"]]
        body, title = page["content"], page["title"]
        remaining -= len(body) + len(title)
        if remaining < 0 or _NON_ASCII_WORD.search(body) or _NON_ASCII_WORD.search(title):
            return True
        text = title + "\n" + body
        overlap = subject.intersection(search_terms(text)) | aliases[hit["path"]]
        if detail in {"quantity", "time"}:
            text = _CALENDAR.sub(" ", text)
        # "What does A charge for lunch?" A lunch price elsewhere cannot
        # answer the question, however closely the service names match.
        relevant = not billed or not billed.isdisjoint(overlap)
        matches.append((overlap, relevant and bool(clue.search(text))))

    # "How many kayaks can I rent?" A count of canoes at the same dock
    # is a poor match when a different page explicitly mentions kayaks.
    if detail == "quantity" and (counted := _COUNTED.match(query)):
        nouns = set(search_terms(counted["object"])) - _FILLER
        if any(nouns & words for words, _ in matches):
            # A paraphrase can still share the action ("rent three boats").
            action = re.match(r" (?:I|we|you|they|he|she) (\w+)", query[counted.end():], re.I)
            if action:
                nouns.add(action[1].lower())
            matches = [item for item in matches if nouns & item[0]]
    # A hit for the field alone can come from an unrelated topic. Keep a
    # value with at least half the best subject overlap, capped at three
    # words so verbose questions don't require long answers.
    best = max(len(words) for words, _ in matches)
    supported = max((len(words) for words, value in matches if value), default=0)
    return supported > 0 and 2 * supported >= min(6, best)


def missing_detail(query: str, ranked: list[dict], pages: dict[str, dict], previous: set[str]) -> str | None:
    """Check both recommendation and related pages before verification."""
    if (not ranked or len(query) > 400 or not query.endswith("?")
            or _COMPOUND.search(query[:-1]) or _NON_ASCII_WORD.search(query)):
        return None
    for detail, prompt, clue in _FIELDS:
        match = prompt.match(query)
        if not match:
            continue
        billed = set(search_terms(match.groupdict(default="").get("item", ""))) - _FILLER
        subject = billed | (set(search_terms(query[match.end():])) - _FILLER)
        if not subject:
            subject = set(search_terms(" ".join(match.groups(default="")))) - _FILLER
        if subject and not _has_value(detail, query, subject, billed, clue, ranked, pages, previous):
            return detail
        return None
    return None
