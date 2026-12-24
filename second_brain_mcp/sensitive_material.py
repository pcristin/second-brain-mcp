"""Shared screening with a narrow allowlist for literal documentation examples.

The exported matchers provide the search/sub interface used by existing callers.
Allowlisting an assignment never suppresses independent credential/key matches.
"""
import re

SECRET = re.compile(
    r"(?i)(?:(?<![a-z0-9])sk-[a-z0-9_-]{20,}|(?:gh[pousr]|github_pat)_[a-z0-9_]{30,}|"
    r"AKIA[0-9A-Z]{16}|-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----)"
)
RESTRICTED_LINE = re.compile(
    r"""(?im)^[ \t]*["']?(?:privacy["']?[ \t]*:[ \t]*["']?(?:sensitive|private)|trust_zone["']?[ \t]*:[ \t]*["']?protected)\b"""
)

PLACEHOLDERS = frozenset({'test', 'example', 'dummy', '<redacted>', '[redacted]'})
TOKEN_RE = re.compile(r'AKIA[0-9A-Z]{16}|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}', re.I)
PRIVATE_KEY_RE = re.compile(
    r'(?<!-)-*BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-*.*?(?:(?<!-)-*END (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-*|$)',
    re.I | re.S,
)
# Consume whole quoted values, including spaces, and reject glued-on suffixes.
_ASSIGNMENT = re.compile(
    r'''(?<![\w-])(?:["']?)[\w-]*(?:api[_-]?key|password|token)["']?\s*[:=]\s*'''
    r'''(?P<value>"(?:\\.|[^"\\])*"[^\s`,;&)}]*|'(?:\\.|[^'\\])*'[^\s`,;&)}]*|`[^`]*`[^\s,;)}]*|[^\s`]+|)''',
    re.I,
)
_REMOVAL = re.compile(r'\b(?:removed|remove|removing|deleted|delete|deleting)\s+(?:the\s+)?$', re.I)


def _safe_assignment(match):
    value = match.group('value')
    if not value:
        # Only end-of-input or the closing backtick of a name-only code span.
        return (match.end() == len(match.string) or
                (match.start() > 0 and match.string[match.start()-1] == '`' and
                 match.string[match.end():].startswith('`')))
    if value[0:1] in {'"', "'", '`'}:
        if len(value) < 2 or value[-1] != value[0]: return False
        value = value[1:-1]
    if value.casefold() in PLACEHOLDERS: return True
    # A specific prose mention, not a generic bypass for values called "parameter".
    if value.casefold() == 'parameter':
        return bool(_REMOVAL.search(match.string[max(0, match.start()-40):match.start()])
                    and re.match(r'\s+from\b', match.string[match.end():], re.I))
    return False


class AssignmentMatcher:
    def search(self, text):
        return next((m for m in _ASSIGNMENT.finditer(text) if not _safe_assignment(m)), None)

    def sub(self, replacement, text):
        return _ASSIGNMENT.sub(lambda m: m.group() if _safe_assignment(m) else
                               (replacement(m) if callable(replacement) else replacement), text)


ASSIGNMENT_RE = AssignmentMatcher()


# Large shared pages often contain ordinary names such as "task-status" and
# mentions of tokens. Reject impossible matches cheaply before running the
# complete matchers, which still determine the exact span and placeholder rules.
_SK_PREFIX = re.compile('sk-')
_ASSIGNMENT_SEPARATOR = re.compile(r"[\"']?\s*[:=]")


def _possible_sensitive_match(text):
    # These four non-ASCII letters can match ASCII literals under re.IGNORECASE.
    # Keep the original Unicode matcher for them, including its word boundaries.
    if any(letter in text for letter in 'İıſK'):
        return True
    lower = text.lower()
    if 'private key' in lower or 'akia' in lower:
        return True
    for match in _SK_PREFIX.finditer(lower):
        start = match.start()
        if not start or not (lower[start-1].isascii() and lower[start-1].isalnum()):
            return True
    for ending in ('key', 'password', 'token'):
        start = lower.find(ending)
        while start >= 0:
            end = start + len(ending)
            if _ASSIGNMENT_SEPARATOR.match(lower, end):
                return True
            start = lower.find(ending, end)
    return False


class SensitiveMatcher:
    def search(self, text):
        if len(text) >= 4096 and not _possible_sensitive_match(text):
            return None
        matches = [p.search(text) for p in (PRIVATE_KEY_RE, TOKEN_RE, ASSIGNMENT_RE)]
        return min((m for m in matches if m is not None), key=lambda m: m.start(), default=None)

    def sub(self, replacement, text):
        for pattern in (PRIVATE_KEY_RE, TOKEN_RE, ASSIGNMENT_RE):
            text = pattern.sub(replacement, text)
        return text


SENSITIVE_RE = SensitiveMatcher()
