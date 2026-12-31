"""Stable safe failures. Never return arbitrary exception or upstream text."""
FIXED = frozenset('''invalid_search_cursor invalid_search_limit search_cursor_query_mismatch
invalid_evidence_paths invalid_judgment_text invalid_comparison_paths invalid_verification_query
invalid_verification_sources invalid_verification_claims invalid_verification_claim
invalid_verification_citations invalid_verification_date'''.split()) | frozenset({
    'protected memories cannot be changed by this operation',
    'protected target types cannot be consolidated',
    'memory operations require a Git working tree',
    'vault root must be the Git working tree root',
    'consolidation requires between two and six source memories',
    'consolidation sources must have the same scope',
    'consolidation sources must be canonical or reviewed',
    'only Markdown pages are exposed','review inbox does not exist',
    'review id does not match title','review title is ambiguous; review_id is required',
    'review item is not unresolved','review item not found by exact title',
    'stale_review. Check list_reviews again before resolving',
    'operation path contains a symlink','operation path is outside vault',
    'operation path is not canonical','operation path must identify an allowed canonical Markdown page',
    'canonical Markdown contains sensitive material',
    'canonical Markdown exceeds the 1 MiB transport boundary',
    'content is too long (maximum 20000 characters)',
    'sources must be vault-relative paths or URLs',
})


def safe_error(name,error):
    from .project_writes import ProjectWriteDenied
    if isinstance(error, ProjectWriteDenied):
        return "project_write_denied: this connection can only change notes belonging to its approved project"
    personal = {"manage_record","list_records","periodic_review","project_catchup",
                "personal_agenda","situation_overview","check_conditions","daily_briefing","inventory_status","troubleshoot"}
    if name in personal:
        from .personal_records import PUBLIC_ERRORS
        if type(error) is ValueError and str(error) in PUBLIC_ERRORS:
            return f"invalid tool arguments: {error}"
    if name in personal or name in {"manage_task","list_commitments"}:
        from .task_store import TaskStoreUnavailable
        if isinstance(error, TaskStoreUnavailable):
            return "task_store_unavailable. Check task history before relying on status or retrying changes."
    if name == "update_memory":
        from .update_progress import INVALID, UNSAFE
        if type(error) is ValueError and str(error) in (INVALID, UNSAFE):
            return f"invalid tool arguments: {error}"
        from .memory_update_service import ProtectedPredecessorError, StalePredecessorError
        if isinstance(error, ProtectedPredecessorError):
            return (
                "invalid tool arguments: protected_predecessor. No pages changed. "
                "update_memory cannot replace goal, person or other protected pages. "
                "Do not retry or duplicate the note. Check read_page and report the restriction. "
                "For tasks, check list_commitments and use manage_task when available."
            )
        if isinstance(error, StalePredecessorError):
            return (
                "invalid tool arguments: stale_predecessor. No pages changed. "
                "Use read_page again and review the current content before applying an update "
                "with its content_sha256."
            )
    if name == 'capture_memory':
        from .capture_failures import failure_details
        details = failure_details(error)
        if details:
            return details['error_code'] + ': ' + details['retry_instruction']
    from .memory_operation_validation import OperationRecoveryError
    if isinstance(error,OperationRecoveryError):return 'operation_recovery_required: run health checks before retrying writes'
    if name == "read_page" and type(error) is ValueError and str(error) == "source_changed":
        return "source_changed"
    if name=='read_page' and (isinstance(error,FileNotFoundError) or type(error) is ValueError and str(error)=='page does not exist'):return 'not_found: page is unavailable; search again for a current path'
    if isinstance(error,PermissionError):return 'access_denied: this operation cannot access the requested resource'
    if type(error) is ValueError and str(error) in FIXED:return 'invalid tool arguments: '+str(error)
    return ''
