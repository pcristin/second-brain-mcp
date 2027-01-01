"""Pair contradictory records without turning either side into a decision."""
from collections import defaultdict
import re

from .claim_extraction import RELATION_MAP
from .project_briefing_content import (
    _NAVIGATION, _add_item, _candidate_claims, _claim_key, _frontmatter_lines,
)
from .temporal_selection import (
    TRUSTED_SUPERSESSION_ZONES, claim_literal, current_claim, parse_temporal_timestamp,
)


# Prose needs an explicit opposite, never just two different values.
_PAIRS = (('enabled', 'disabled'), ('allowed', 'forbidden'), ('on', 'off'), ('true', 'false'),
          ('allowed', 'disallowed'), ('allowed', 'not allowed'), ('enabled', 'not enabled'))
_STATES = {state for pair in _PAIRS for state in pair}
_QUALIFIED = re.compile(
    r'\b(?:if|unless|when|while|before|after|assuming|only|hypothetical|example|'
    r'draft|simulation|proposed|it|this|that|otherwise|perhaps|maybe)\b', re.I)
# For excluding repeats only. Match the start inside a quote, Markdown list
# or blockquote. Closing marks can sit just before or after the final period.
_START = re.compile(
    r"""(?:^|[.!?;:] |(?<!\w)(?=["'“‘«`]))(?:[-+] |\d+[.)] |[>"'“‘«`*_]+ *)*""")
_CLOSING = re.compile(
    r"""(?<=\.)["'”’»`*_]+(?= |$)|(?<!["'”’»`*_])["'”’»`*_]+(?=\.(?: |$))""")


def _standalone(source, claim):
    """Accept just one complete declaration, optionally under its page title."""
    if (claim.get('extraction_activity') != 'deterministic:sentence'
            or str(source['metadata'].get('type', '')).casefold() not in {'decision', 'project'}
            or _QUALIFIED.search(claim['subject']) or _QUALIFIED.search(source['title'])):
        return None
    lines, offset = _frontmatter_lines(source['text'])
    body = [(i, line.rstrip()) for i, line in enumerate(lines[offset:], offset + 1) if line.strip()]
    if body and body[0][1] == '# ' + source['title']:
        body.pop(0)
    if body and body[0][1].casefold().startswith('related:') and _NAVIGATION.fullmatch(body[0][1]):
        body.pop(0)
    if len(body) != 1:
        return None
    line, text = body[0]
    expected = f"{claim['subject']} is {claim['value']}."
    if text[0].isspace() or claim_literal(text) != claim_literal(expected):
        return None
    return line, line, text


def undisputed_decisions(decisions, sources, disputed):
    """Check whole known statements at sentence starts, preserving dotted names."""
    if not disputed:
        return decisions
    verbs = {relation: verb for verb, relation in RELATION_MAP.items()}
    statements = defaultdict(list)
    for scope, subject, relation, value in disputed:
        verb = verbs.get(relation, relation.replace('_', ' '))
        statement = f'{subject} {verb} {value}. '
        statements[scope].append(statement)
        if subject == 'user':
            statements[scope].append('the ' + statement)
    by_scope = {scope: tuple(items) for scope, items in statements.items()}

    def repeats(row):
        scope = sources[row[0]]['metadata'].get('scope') or 'global'
        if scope not in by_scope:
            return False
        for line in row[2]['text'].splitlines():
            text = _CLOSING.sub('', claim_literal(line)) + ' '
            for start in _START.finditer(text):
                if text.startswith(by_scope[scope], start.end()):
                    return True
        return False

    return [row for row in decisions if not repeats(row)]


def project_conflicts(selection, sources, as_of, citations, warnings):
    """Withhold all disputed keys, even when an entire group cannot be cited."""
    declared = defaultdict(set)
    labels = {}
    for group in selection.get('conflicts', []):
        key = _claim_key(group)[:3]
        labels[key] = group['subject']
        for entry in group['values']:
            declared[(*key, claim_literal(entry['value']))].update(entry['paths'])

    instant = parse_temporal_timestamp(as_of, field='as_of')
    evidence = defaultdict(dict)
    states = defaultdict(set)
    for candidate in selection['current']:
        path = candidate['path']
        source = sources.get(path)
        if source is None or str(candidate.get('trust_zone', '')).casefold() not in TRUSTED_SUPERSESSION_ZONES:
            continue
        for claim in _candidate_claims(candidate):
            key = _claim_key(claim)
            group, value = key[:3], key[3]
            state = key[2] == 'is_a' and value in _STATES
            if not state and path not in declared.get(key, ()):
                continue
            if not current_claim(claim, instant):
                continue
            if claim.get('extraction_activity') == 'deterministic:structured_block':
                span = claim.get('source_span')
            elif state:
                span = _standalone(source, claim)
                if not span:
                    continue
            else:
                continue
            if state:
                states[group].add(value)
                labels.setdefault(group, claim['subject'])
            if span:
                evidence[key].setdefault(path, (span, claim.get('valid_from', '')))

    disputed = set(declared)
    for group, states_present in states.items():
        for left, right in _PAIRS:
            if left in states_present and right in states_present:
                disputed.update(((*group, left), (*group, right)))

    groups = defaultdict(set)
    for key in disputed:
        groups[key[:3]].add(key[3])
    result = []
    for group, values in sorted(groups.items()):
        scope, _, relation = group
        items = []
        cited = set()
        for value in sorted(values):
            for path, (span, effective_at) in evidence[(*group, value)].items():
                start, end, text = span
                before = len(items)
                _add_item(items, citations, sources[path], start, end,
                          kind='conflict', text=text, effective_at=effective_at)
                if len(items) > before:
                    cited.add(value)
        if len(cited) < 2 or cited != values:
            warnings.append('uncited_conflict')
            continue
        items.sort(key=lambda row: (row[0], row[1]))
        result.append({'scope': scope, 'subject': labels[group], 'relation': relation,
                       'items': [row[2] for row in items]})
    return disputed, result
