"""Stable current scopes bounded by known temporal changes and UTC midnight."""
from datetime import datetime, timedelta
import re

from .claim_extraction import extract_page_intelligence
from .temporal_selection import parse_temporal_timestamp


# Dates are cache invalidation signals, never inferred factual-validity metadata.
# Match common absolute forms conservatively, regardless of the surrounding claim.
_OFFSET = r"[+-]\d{2}(?::?\d{2})?"
_TIME = (r"(?:(?:[Tt]|[ \t]+(?:at[ \t]+)?)(?P<clock>\d{1,2}:\d{2}"
         r"(?::\d{2}(?:[.,]\d+)?)?)(?:[ \t]*(?P<meridiem>AM|PM))?"
         r"(?:[ \t]*(?P<zone>Z|(?:UTC|GMT)(?:"+_OFFSET+r")?|"+_OFFSET+r"))?)?")
_ISO_DATE = re.compile(r"(?<![\w])(?P<date>\d{4}-\d{2}-\d{2})" + _TIME, re.IGNORECASE)
_MONTHS = {name: index for index, names in enumerate((
    ('january', 'jan'), ('february', 'feb'), ('march', 'mar'), ('april', 'apr'),
    ('may',), ('june', 'jun'), ('july', 'jul'), ('august', 'aug'),
    ('september', 'sept', 'sep'), ('october', 'oct'), ('november', 'nov'),
    ('december', 'dec')), start=1) for name in names}
_MONTH = '(?:' + '|'.join(sorted(_MONTHS, key=len, reverse=True)) + ')'
_NAMED_DATES = (
    re.compile(r'(?<![\w])(?P<month>'+_MONTH+r')\.?[ \t]+(?P<day>\d{1,2}),?[ \t]+(?P<year>\d{4})'+_TIME, re.IGNORECASE),
    re.compile(r'(?<![\w])(?P<day>\d{1,2})[ \t]+(?P<month>'+_MONTH+r')\.?[ \t]+(?P<year>\d{4})'+_TIME, re.IGNORECASE),
)


def prose_boundaries(text):
    """Extract absolute timestamp candidates; do not interpret relative prose."""
    for pattern in (_ISO_DATE, *_NAMED_DATES):
        for match in pattern.finditer(text):
            fields = match.groupdict()
            try:
                date = fields.get('date') or datetime(int(fields['year']),
                    _MONTHS[fields['month'].lower()], int(fields['day'])).date().isoformat()
                clock = fields.get('clock')
                if clock:
                    hour, rest = clock.split(':', 1)
                    hour = int(hour)
                    if fields.get('meridiem'):
                        if not 1 <= hour <= 12:
                            continue
                        hour = hour % 12 + (12 if fields['meridiem'].upper() == 'PM' else 0)
                    clock = f'{hour:02d}:' + rest
                zone = (fields.get('zone') or '').upper()
                if zone.startswith(('UTC', 'GMT')):
                    zone = zone[3:] or 'Z'
                value = date + ('T' + clock.replace(',', '.') + zone if clock else '')
                boundary = parse_temporal_timestamp(value, field='project_state_prose_boundary')
            except (TypeError, ValueError):
                continue
            if boundary is not None:
                yield boundary


def current_window(documents, instant):
    """Never reuse across recognized validity or absolute-prose time boundaries."""
    lower = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    upper = lower + timedelta(days=1)
    for document in documents:
        metadata = document['metadata']
        bounds = [metadata.get(name, '') for name in ('valid_from', 'valid_until', 'created')]
        for claim in extract_page_intelligence(document['path'], document['text']).claims:
            bounds.extend((claim.valid_from, claim.valid_until))
        bounds.extend(prose_boundaries(document['text']))
        for value in bounds:
            try:
                boundary = parse_temporal_timestamp(value, field='project_state_boundary')
            except (TypeError, ValueError):
                continue  # Invalid dates are handled by conservative candidate selection.
            if boundary is None:
                continue
            if lower < boundary <= instant:
                lower = boundary
            elif instant < boundary < upper:
                upper = boundary
    return [lower.isoformat(), upper.isoformat()], upper.timestamp()
