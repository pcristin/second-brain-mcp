"""Conservative checks for a missing value in fast, lexical recall.

A highly ranked page can match a subject without even mentioning the
requested kind of value. A clue keeps the usual ranking intact. It never
verifies an answer.
"""

import re

from .retrieval import search_terms


_COMPOUND = re.compile(r"[.?!;\n]|\b(?:and|or|plus)\b", re.I)
_NON_ASCII_WORD = re.compile(r"[^\W\d_a-zA-Z]")
_FILLER = frozenset(
    "there if else before after can could should would will have has had we us our you your "
    "me my he him his she her they them their this that these those".split()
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


def _field(name: str, question: str, words: str, symbols: str = r"\d"):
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
           r"october|november|december|today|yesterday|tomorrow|week|month|\w+day"),
    _field("frequency", r"how (?:many times|often)",
           r"once|twice|thrice|times|always|every|daily|weekly|monthly|annually|"
           r"as often|frequency|anytime|again|no limit|per|up to|maximum|quota|limit",
           _VALUE + r"|\d\s*[x×]|\b(?:get|allowed|permits?) \d"),
    _field("duration", r"how long|how many (?:" + _TIME + r")|" + _attribute("duration"),
           _TIME + r"|duration|since|until|forever|indefinitely|permanent|overnight|immediately|"
           r"as long|length|long|short|fortnight|indefinite|metres?|meters?|feet|miles?|inches",
           _VALUE + r"|\d\s*(?:ms|s|min|h|hrs?|d|wk|mo|yr|[ck]?m|ft|mi)\b"),
    _field("weight", r"how heavy|" + _attribute("weight"),
           r"weigh\w*|heavy|light|pounds?|ounces?|(?:milli|kilo)?grams?|kilos?|tons?|tonnes?",
           _VALUE + r"|\d\s*(?:[mk]?g|oz|lbs?)\b"),
    _field("price", _attribute(_PRICE) + r"|what (?:does|did|do|will) (?P<item>.+) cost(?=\?)",
           _PRICE + r"|" + _PAYMENT, _CURRENCY + "|" + _VALUE),
    _field("rate", _attribute("rates?"), r"rates?|per|percent|percentage", _CURRENCY + r"|%|/\w"),
    _field("email", _attribute(r"e-?mail(?: address)?"), r"e-?mail|contact|inbox", "@"),
    _field("phone", _attribute(r"(?:phone|telephone|mobile)(?: number)?"),
           r"phone|telephone|mobile|call|contact|extension|ext|tel"),
    _field("quantity", r"how many|how much|" + _attribute("number"),
           _NUMBER + r"|" + _PAYMENT + r"|no|any|all|several|few|many|each|count|number|plenty|lot"),
)


def missing_detail(query: str, ranked: list[dict], pages: dict[str, dict]) -> str | None:
    """Check both recommendation and related pages before verification."""
    if (not ranked or len(query) > 400 or not query.endswith("?")
            or _COMPOUND.search(query[:-1]) or _NON_ASCII_WORD.search(query)):
        return None
    for detail, prompt, clue in _FIELDS:
        match = prompt.match(query)
        if not match:
            continue
        subject = set(search_terms(query[match.end():])) - _FILLER
        if not subject:
            subject = set(search_terms(" ".join(match.groups(default="")))) - _FILLER
        if not subject:
            return None
        remaining = 128_000
        best = supported = 0
        for hit in ranked:
            page = pages[hit["path"]]
            body, title = page["content"], page["title"]
            remaining -= len(body) + len(title)
            if remaining < 0 or _NON_ASCII_WORD.search(body) or _NON_ASCII_WORD.search(title):
                return None
            overlap = len(subject.intersection(search_terms(title + "\n" + body)))
            best = max(best, overlap)
            if overlap and (clue.search(title) or clue.search(body)):
                supported = max(supported, overlap)
                if supported >= 3:
                    return None
        # A hit for the field alone can come from an unrelated topic.
        # Keep a value with at least half the best subject overlap, capped
        # at three words so verbose questions don't require long answers.
        return detail if 2 * supported < best else None
    return None
