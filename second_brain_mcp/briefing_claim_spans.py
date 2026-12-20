"""Conservative exact-span candidates, never a truth or currentness judgment.

Only a limited English/Russian declarative vocabulary licenses a new span.
Unknown fragments stay with their preceding sentence, and ambiguous scope or
cross-sentence qualifications keep the entire block. Full original citations
and full selected source documents remain mandatory verifier context.
"""
import re

# Deliberately no splitting on semicolons, conjunctions, decimals or URL dots.
_BOUNDARY = re.compile(r'(?<=[.!?])\s+(?=[A-ZА-ЯЁ0-9])')
_SCOPE = re.compile(
    r'\b(?:if|unless|provided|assuming|hypothetical|proposed|simulation|'
    r'если|если бы|при условии|предложено|планируется)\b|'
    r'\b(?:plan|proposal|draft|план|проект решения)\s*:', re.IGNORECASE)
_DEPENDENT = re.compile(
    r'^(?:however|but|except|only|although|yet|otherwise|instead|until|'
    r'it|its|they|their|this|that|these|those|such|neither|'
    r'the (?:deployment|decision|claim|result|statement|above|latter|former)|'
    r'as of|at that time|for now|before|after|during|in \d{4}|'
    r'однако|но|кроме|только|хотя|иначе|это|этот|эта|эти|он|она|они|'
    r'его|её|их|такой|оба|до|после|во время|в \d{4}|по состоянию на)\b|'
    r'\b(?:statements? above|all of the above|вышеуказанн\w*)\b', re.IGNORECASE)
# A following scope/reliability statement can qualify any earlier assertion,
# even without a pronoun. Retain the block rather than guessing its subject.
_QUALIFICATION = re.compile(
    r'(?<![-\w])only\b|\b(?:except|limited|restricted|provisional|conditional|unconfirmed|'
    r'pending|hypothetical|alleged|purported|supposed|unverified|uncertain|'
    r'unvalidated|unproven|inconclusive|doubtful|'
    r'только|кроме|ограничен\w*|условн\w*|предварительн\w*|неподтвержд[её]н\w*|'
    r'непроверен\w*|неопредел[её]н\w*|сомнительн\w*)\b|'
    r'\b(?:not|never|не)\b[^.!?]*\b(?:verified|validated|confirmed|proven|claimed|'
    r'проверен\w*|подтвержд[её]н\w*|доказан\w*)\b|'
    r'\b(?:no evidence|no proof|нет доказательств|нет подтверждения|the same|тот же|та же)\b|'
    r'^(?:all|above|previous|earlier|following|все|выше|указанн\w*)\b|'
    r'\b(?:claims?|statements?|assertions?|conclusions?|'
    r'утверждени\w*|вывод\w*|заявлени\w*)\b', re.IGNORECASE)
_REFERENCE = re.compile(r'\b(?:it|its|they|their|this|these|those|это|этого|этой|этих|они|их)\b', re.IGNORECASE)
_PREDICATE = re.compile(
    r'\b(?:is|are|was|were|has|have|uses?|keeps?|retains?|runs?|remains?|'
    r'selected|confirmed|deployed|passed|preserved|stored|enabled|disabled|'
    r'adds?|requires?|live|lives|exited|'
    r'хранится|хранятся|использует|используют|работает|работают|содержит|'
    r'сохраняет|сохранён|сохранена|выбрал|выбран|выбрана|подтвердил|'
    r'развёрнут|развернут|развёрнута|развернута|включён|включен|'
    r'включена|отключён|отключен|отключена|прошла|прошёл|прошел)\b', re.IGNORECASE)
_ABBREVIATION = re.compile(r'\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|т\.д|т\.п|г)\.', re.IGNORECASE)


def candidate_spans(text):
    """Return unchanged text or exact contiguous spans with safe boundaries.

    This intentionally trades recall for preserving uncertain scope. No rewrite,
    truncation, subject invention, or conversion of instructions to facts occurs.
    """
    if (_SCOPE.search(text) or _ABBREVIATION.search(text)
            or any(char in text for char in '[]{}"«»“”`') or '\n' in text):
        return [text]
    # Balanced parenthetical text may contain periods but never starts a span.
    depth = 0
    masked = list(text)
    for index, char in enumerate(text):
        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth < 0:
                return [text]
        if depth and char in '.!?':
            masked[index] = '_'
    if depth:
        return [text]
    boundaries = list(_BOUNDARY.finditer(''.join(masked)))
    if not boundaries:
        return [text]
    starts = [0, *(match.end() for match in boundaries)]
    ends = [*(match.start() for match in boundaries), len(text)]
    sentences = [text[start:end] for start, end in zip(starts, ends)]
    if (any(_DEPENDENT.search(sentence) for sentence in sentences)
            or any(_QUALIFICATION.search(sentence) for sentence in sentences[1:])):
        return [text]
    # Unknown opening fragments might scope everything that follows.
    first_predicate = _PREDICATE.search(sentences[0])
    if not first_predicate or not sentences[0][:first_predicate.start()].split():
        return [text]
    groups = [(0, ends[0])]
    for start, end, sentence in zip(starts[1:], ends[1:], sentences[1:]):
        predicate = _PREDICATE.search(sentence)
        # Require a subject before the predicate; imperatives remain attached.
        if (predicate and len(sentence[:predicate.start()].split()) >= 1
                and not _REFERENCE.search(sentence)):
            groups.append((start, end))
        else:
            groups[-1] = (groups[-1][0], end)
    return [text[start:end] for start, end in groups]


def split_decision_candidates(items):
    """Copy only candidate text; preserve each original citation and metadata."""
    result, seen = [], set()
    for item in items:
        spans = candidate_spans(item['text']) if item['kind'] == 'decision' else [item['text']]
        for span in spans:
            identity = (tuple(sorted(item['citation_ids'])), span, item['kind'])
            if identity not in seen:
                seen.add(identity)
                result.append({**item, 'text': span})
    return result
