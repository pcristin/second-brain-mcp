"""Bounded, read-only owner decisions and explicit project scope selection."""
from .project_catalog import (
    canonical_json, load_project_catalog, page_memberships,
    resolve_project_identity, sha256,
)
from .triage_review_selection import needs_owner_review, pair_key
from .triage_snapshot import wiki_metadata


def project_triage_proposals(root, proposals, scope=''):
    """Resolve explicit identities; a filename is never project membership evidence."""
    snapshot = wiki_metadata(root)
    catalog = load_project_catalog(root, snapshot=snapshot)
    resolution = {'status': 'all', 'project': None, 'candidates': []}
    project = None
    unique_scope = False
    if scope:
        resolution = resolve_project_identity(scope, catalog)
        # Explicit IDs/definition paths disambiguate projects sharing a scope.
        exact = [p for p in catalog['projects'] if scope in {p['project_id'], p['path']}]
        if not exact:
            scope_matches = [p for p in catalog['projects'] if p.get('scope') == scope]
            if len(scope_matches) > 1:
                resolution = {'status': 'ambiguous', 'project': None, 'candidates': scope_matches}
            elif resolution['status'] == 'missing' and len(scope_matches) == 1:
                resolution = resolve_project_identity(scope_matches[0]['project_id'], catalog)
        project = resolution['project']
        if project:
            unique_scope = bool(project.get('scope')) and sum(
                p.get('scope') == project['scope'] for p in catalog['projects']
            ) == 1

    selected = []
    source_hashes = {}
    for proposal in proposals:
        path = proposal.get('path', '')
        record = snapshot.get(path, {})
        metadata = record.get('metadata', {})
        source_hashes[path] = record.get('sha256', '')
        target = proposal.get('target_path', '')
        if target:
            source_hashes[target] = snapshot.get(target, {}).get('sha256', '')
        match = not scope
        if scope and resolution['status'] == 'missing':
            # Retain exact legacy scopes even when no project definition exists.
            match = metadata.get('scope') == scope
        elif project:
            pid = project['project_id']
            match = (
                proposal.get('project_id') == pid
                or any(m['project_id'] == pid for m in page_memberships(metadata))
                or path in {project['path'], *project.get('definition_paths', [])}
                or (unique_scope and metadata.get('scope') == project['scope'])
            )
        if match:
            selected.append(proposal)
    # Membership edits must expire pagination even if durable proposal bytes do not change.
    digest = sha256(canonical_json({
        'catalog': catalog['catalog_sha256'], 'sources': source_hashes, 'scope': scope,
    }).encode())
    public_resolution = {
        'status': resolution['status'],
        'project_id': project['project_id'] if project else '',
        'candidates': [
            {'project_id': p['project_id'], 'name': p['name'], 'path': p['path']}
            for p in resolution['candidates']
        ],
    }
    return selected, {'scope_resolution': public_resolution, 'snapshot_sha256': digest}


_GROUPS = {
    'conflict': 'Which statement should represent the current state?',
    'duplicate': 'Do these records describe the same fact?',
    'validity': 'Is this statement still valid?',
}


def _proposal_projects(proposal, catalog, snapshot):
    projects = catalog['projects']
    unique = {p['project_id']: p for p in projects
              if sum(other['project_id'] == p['project_id'] for other in projects) == 1}
    metadata = snapshot.get(proposal.get('path', ''), {}).get('metadata', {})
    ids = {m['project_id'] for m in page_memberships(metadata)}
    if proposal.get('project_id'):
        ids.add(proposal['project_id'])
    ids.update(p['project_id'] for p in projects if proposal.get('path') in
               {p['path'], *p.get('definition_paths', [])})
    scoped = [p for p in projects if p.get('scope') and p['scope'] == metadata.get('scope')]
    if len(scoped) == 1:
        ids.add(scoped[0]['project_id'])
    return [unique[pid] for pid in sorted(ids) if pid in unique]


def owner_decision_groups(proposals, store, *, limit=5, root=None, project_id=''):
    """Group consequential judgments only; preserve each independent decision identity.

    Group by stable project identity and decision kind, with an explicit unassigned
    bucket. Multi-project decisions appear in each applicable group; total_decisions
    counts unique judgments. At most 20 groups each preview ``limit`` decisions;
    counts expose omissions and review_id opens the exact review.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError('invalid_owner_group_limit')
    pairs = {}
    for proposal in proposals:
        if not proposal.get('active', True) or not needs_owner_review(proposal, store):
            continue
        key = pair_key(proposal, store)
        previous = pairs.get(key)
        if previous is None or proposal['proposal_id'] < previous['proposal_id']:
            pairs[key] = proposal
    snapshot = wiki_metadata(root) if root is not None else {}
    catalog = load_project_catalog(root, snapshot=snapshot) if root is not None else {'projects': []}
    grouped = {}
    identities = {}
    for proposal in sorted(pairs.values(), key=lambda p: p['proposal_id']):
        kind = ('validity' if proposal['action'] == 'classify' else
                'duplicate' if proposal['action'] == 'exact_duplicate' else 'conflict')
        projects = _proposal_projects(proposal, catalog, snapshot)
        if project_id:
            projects = [p for p in projects if p['project_id'] == project_id]
        for project in projects or [{'project_id': '', 'name': 'Unassigned'}]:
            pid = project['project_id']
            grouped.setdefault((pid, kind), []).append(proposal)
            identities[pid] = project['name']
    groups = []
    max_groups = 20
    for (pid, kind), members in sorted(grouped.items())[:max_groups]:
        decisions = []
        for proposal in members[:limit]:
            evidence = []
            if root is not None:
                from .triage_card_context import excerpt
                evidence.append({'path': proposal.get('path', ''), 'excerpt': excerpt(
                    root, proposal.get('path', ''), proposal.get('source_hashes', {}))})
                if proposal.get('target_path'):
                    evidence.append({'path': proposal['target_path'], 'excerpt': excerpt(
                        root, proposal['target_path'], proposal.get('candidate_hashes', {}),
                        proposal.get('candidate_fingerprints', {}))})
            decisions.append({
                'proposal_id': proposal['proposal_id'],
                'review_id': proposal.get('review_id', ''),
                'path': proposal.get('path', ''),
                'target_path': proposal.get('target_path', ''),
                'project_id': pid,
                'project_name': identities[pid],
                'action': proposal['action'],
                'reasons': proposal.get('reasons', []),
                'evidence': evidence,
            })
        groups.append({
            'kind': kind, 'project_id': pid, 'project_name': identities[pid],
            'question': _GROUPS[kind], 'decision_count': len(members),
            'decisions': decisions, 'remaining_count': max(0, len(members) - limit),
        })
    return {
        'read_only': True, 'total_decisions': len(pairs), 'groups': groups,
        'complete': len(grouped) <= max_groups and all(group['remaining_count'] == 0 for group in groups),
        'total_groups': len(grouped), 'remaining_groups': max(0, len(grouped) - max_groups),
        'max_groups': max_groups,
        'max_decisions_per_group': limit,
        'snapshot_sha256': sha256(canonical_json([{'project_id': key[0], 'kind': key[1], 'ids': [p['proposal_id'] for p in members]} for key, members in sorted(grouped.items())]).encode()),
    }
