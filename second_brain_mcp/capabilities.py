"""Live feature configuration without credentials or external calls."""
from .read_verification import enabled as read_enabled
from .workflow_judgments import enabled as workflow_enabled
from .tool_spec import selected_profile


def capability_status(vault):
    from . import local_answers, local_reader, local_discovery, local_translation
    from .answer_routing import provider
    from .answer_selection import enabled as selection_enabled
    from .luna_reader import MODEL, document_limit, request_limit, personal_goals
    route = provider()
    jev = vault.triage_config.model if read_enabled(vault) else None
    return {'tool_profile':selected_profile(), 'writes_enabled':bool(vault.write_enabled),
            'openai_enabled':bool(vault.openai_enabled),
            'local_search':{**local_discovery.INDEX.status(),
                            'translation':bool(local_translation.directory())} if local_discovery.directory() else None,
            'answer_context':{'route':route,'primary':MODEL if route=='luna' else jev,
                              'luna_document_bytes':document_limit(),
                              'local_selection':route=='luna' and selection_enabled(),
                              'local_reader':local_reader.status() if route=='luna' and local_answers.enabled() else None,
                              'luna_request_bytes':request_limit(),
                              'complete_answer':MODEL if route=='luna' else jev,
                              'personal_goals':MODEL if route=='luna' and personal_goals() else jev,
                              'fallback':jev if route=='luna' else None,
                              'shadow':MODEL if route=='shadow' else None},
            'jev':{'read_verification_enabled':read_enabled(vault),'workflow_enabled':workflow_enabled(vault),
                   'model':vault.triage_config.model,'budget_scope':'shared_rolling_24h',
                   'availability_source':'triage_status and metrics_status'},
            'ingestion_novelty':'caller_driven',
            'classification':'queued_after_save' if vault.triage_config.enabled else 'disabled',
            'search':{'default_limit':10,'max_limit':25,'candidate_limit':50,'snapshot_cursors':True}}
