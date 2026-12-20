"""Direct evidence for recall. Apply before status and temporal policy."""
import math
import re


_PROBE = re.compile(r"^synthetic (?:fast|balanced) recall (?:slo probe|post-write probe|profile)\b", re.I)
_PROBE_TERMS = frozenset({"synthetic", "probe", "probes", "синтетический", "синтетические"})


def is_probe(title, query_terms):
    return bool(_PROBE.match(title)) and _PROBE_TERMS.isdisjoint(query_terms)


def artifact_factor(metadata, title, query_terms):
    # An individual capture often contains the only record of an event.
    # Retain a tie preference for canonical decisions over event notes.
    path = str(metadata.get("path", "")).lower()
    if is_probe(title, query_terms):
        return 0.1
    if path == "wiki/log.md" or path.endswith("/index.md"):
        return 0.5
    return 0.95


def identifiers(terms):
    # Issue numbers, model versions and revision hashes. A calendar year by
    # itself is a poor identifier across a vault of dated headings.
    return {term for term in terms if len(term) >= 4 and any(c.isdigit() for c in term)
            and not re.fullmatch(r"(?:19|20)\d{2}", term)}


def weak_identifier_lookup(query, results):
    """A lone long mixed ID with only weak neighbours is not a match.

    Apply only without a local hit. Leave ordinary words, paraphrases and
    queries with multiple terms to the normal multilingual ranker.
    """
    return (len(query) >= 8 and query.isalnum() and not query.isalpha() and not query.isnumeric()
            and bool(results) and max(float(item.get("score", 0.0)) for item in results) < 0.30)


def direct_evidence(candidate, ranks, *, use_lexical, exact_id):
    # With k=60 in RRF the first and tenth matches get almost equal credit.
    # Reward the head of each direct list, scaling weak semantic and BM25
    # matches down. Do not reinstate an FTS vote based solely on a label.
    bonus = 0.16 if exact_id else 0.0
    if "semantic" in ranks:
        strength = min(1.0, max(0.0, candidate["semantic_score"]) / 0.5)
        bonus += 0.14 * strength ** 2 / math.sqrt(ranks["semantic"])
    if "lexical" in ranks and use_lexical:
        bonus += 0.025 * candidate["lexical_score"] / math.sqrt(ranks["lexical"])
    return bonus
