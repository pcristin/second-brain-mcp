"""Read-only explanations of existing Jev decisions, never inputs to the gate.

Jev's choice response attributes a judgment to a batch, not to a sentence,
source relationship or claim attribute. Do not infer those finer causes.
"""
from copy import deepcopy
from .project_state_failures import MAX_ATTEMPTS

MAX_BLOCKING_BATCHES = 20


def thresholds():
    from .read_verification import (CONFIDENCE_FLOOR, PROBABILITY_FLOOR,
                                    SOURCE_CONFIDENCE_FLOOR, SOURCE_PROBABILITY_FLOOR)
    return {'claim_confidence': CONFIDENCE_FLOOR, 'claim_probability': PROBABILITY_FLOOR,
            'citation_confidence': SOURCE_CONFIDENCE_FLOOR,
            'citation_probability': SOURCE_PROBABILITY_FLOOR}


def decision_reasons(decision):
    limits = thresholds()
    reasons = []
    choice = decision.get('judgment', 'unchecked')
    if choice == 'unchecked':
        return ['verification_not_completed']
    if choice == 'insufficient':
        reasons.append('reported_insufficient_evidence')
    elif choice == 'contradicted':
        reasons.append('reported_contradiction')
    for field, limit, reason in (
            ('confidence', 'claim_confidence', 'claim_confidence_below_threshold'),
            ('selected_probability', 'claim_probability', 'claim_probability_below_threshold')):
        if decision[field] < limits[limit]:
            reasons.append(reason)
    applicability = decision.get('citation_applicability', {})
    if applicability:
        if applicability['judgment'] != 'relevant':
            reasons.append('citation_' + applicability['judgment'])
        if applicability['confidence'] < limits['citation_confidence']:
            reasons.append('citation_confidence_below_threshold')
        if applicability['selected_probability'] < limits['citation_probability']:
            reasons.append('citation_probability_below_threshold')
    if not decision['usable'] and not reasons:
        reasons.append('unresolved_verification_gate')
    return reasons


def _batch(index, paths, result, decision):
    return {'batch_index': index, 'evidence_paths': list(paths),
            'request_sha256': result['request_sha256'],
            **{key: deepcopy(decision[key]) for key in (
                'judgment', 'confidence', 'selected_probability', 'citation_applicability')
               if key in decision}, 'reasons': decision_reasons(decision)}


def _claim(index, reasons, coverage, total, completed, blocked, warnings):
    reasons = list(reasons)
    if not coverage['complete'] or completed < total:
        reasons.append('incomplete_processing')
    return {'claim_index': index, 'reasons': list(dict.fromkeys(reasons)),
            'warnings': list(dict.fromkeys(warnings)), 'coverage': dict(coverage),
            'total_batches': total, 'completed_batches': completed,
            'blocking_batches': blocked[:MAX_BLOCKING_BATCHES],
            'blocking_batch_count': len(blocked),
            'blocking_batches_truncated': len(blocked) > MAX_BLOCKING_BATCHES}


def _envelope(claims):
    return {'attribution': 'batch_only', 'thresholds': thresholds(), 'claims': claims}


def with_read_diagnostics(result):
    """Decorate the finished decision without changing its scores or usable flag."""
    details = []
    paths = [source['path'] for source in result['sources'] if source.get('content_sha256')]
    for index, decision in enumerate(result['claims']):
        checked = decision['judgment'] != 'unchecked'
        reasons = decision_reasons(decision)
        if result['status'] in {'unavailable', 'disabled'}:
            reasons.append('verification_' + result['status'])
        if 'source_changed' in result['warnings']:
            reasons.append('source_changed')
        blocked = [_batch(0, paths, result, decision)] if checked and not decision['usable'] else []
        details.append(_claim(index, reasons, result['coverage'], 1, int(checked),
                              blocked, result['warnings']))
    return {**result, 'diagnostics': _envelope(details)}


def project_diagnostics(record, outcomes):
    """Read all stored batches, including failures beyond the first rejection."""
    details = []
    for index, (decision, examined, _) in enumerate(outcomes):
        tasks = [task for task in record['tasks'] if task['claim'] == index]
        completed, blocked, reasons, warnings, failures = 0, [], [], [], []
        for batch_index, task in enumerate(tasks):
            if task.get('failure'):
                failures.append({'batch_index': batch_index, 'evidence_paths': list(task['paths']),
                                 **deepcopy(task['failure'])})
            result = task.get('result')
            if not result:
                continue
            completed += 1
            warnings.extend(result.get('warnings', []))
            claim = result['claims'][0]
            if not claim['usable']:
                batch = _batch(batch_index, task['paths'], result, claim)
                blocked.append(batch)
                reasons.extend(batch['reasons'])
        coverage = {'requested_sources': len(record['paths']), 'examined_sources': len(examined),
                    'complete': examined == set(record['paths'])}
        error = record.get('claim_errors', {}).get(str(index))
        processing_state = (
            'stale' if record['status'] == 'stale' else
            'complete' if tasks and completed == len(tasks) and coverage['complete'] else
            'stopped_after_rejection' if blocked else
            'blocked' if error or record['status'] == 'blocked' or any(
                failure['attempts'] >= MAX_ATTEMPTS for failure in failures) else
            'retry_wait' if failures else
            'retry_wait' if record['status'] == 'retry_wait' else 'pending')
        # Record-level failures govern only unfinished eligible work. A later
        # provider failure cannot invalidate a completed independent claim or
        # explain why an already rejected claim stopped.
        if processing_state in {'blocked', 'retry_wait', 'stale', 'pending'} and record.get('reason'):
            warnings.append(record['reason'])
        if failures:
            warnings.extend(failure['code'] for failure in failures)
        if error:
            warnings.append(error)
            reasons.append('verification_unavailable')
        if processing_state == 'stale':
            reasons.append('stale_verification')
        if processing_state == 'blocked':
            reasons.append('verification_unavailable')
        if not reasons and not decision['usable']:
            reasons.append('verification_not_completed')
        detail = _claim(index, reasons, coverage, len(tasks), completed, blocked, warnings)
        details.append({**detail, 'processing_state': processing_state,
                        'remaining_batches': len(tasks) - completed,
                        'failed_batches': failures[:MAX_BLOCKING_BATCHES],
                        'failed_batch_count': len(failures),
                        'failed_batches_truncated': len(failures) > MAX_BLOCKING_BATCHES})
    return _envelope(details)


def briefing_diagnostics(verification, selected, rows, accepted, *,
                         mismatches, incomplete, changed, indexed):
    """Attach final display-gate reasons after the existing acceptance decision."""
    details = deepcopy(verification.get('diagnostics') or
                       with_read_diagnostics(verification)['diagnostics'])
    by_item = {}
    for index, (_, item) in enumerate(selected):
        detail = details['claims'][index]
        if not indexed:
            detail['coverage'] = dict(verification['coverage'])
        if id(item) not in accepted:
            if id(item) in mismatches:
                detail['reasons'].append('citation_snapshot_mismatch')
            if incomplete:
                detail['reasons'].append('incomplete_evidence_coverage')
            if changed:
                detail['reasons'].append('source_changed')
        detail['reasons'] = list(dict.fromkeys(detail['reasons']))
        by_item[id(item)] = detail
    withheld = []
    for section, item in rows:
        if id(item) in accepted:
            continue
        detail = by_item.get(id(item))
        extra = ({'verification_claim_index': detail['claim_index'],
                  'withholding_reasons': detail['reasons']} if detail else
                 {'withholding_reasons': ['not_selected_for_verification']})
        withheld.append({'section': section, **item, **extra})
    return details, withheld
