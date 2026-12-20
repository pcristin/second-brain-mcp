"""Recoverable local storage housekeeping; never calls an AI provider."""
import json
from pathlib import Path
import uuid
from .memory_operations import FileChange,apply_operation,recover_operations
from .memory_operation_journal import sha256
from .storage_reviews import compact_reviews
from .storage_history import deduplicate_history
from .vault_updates import canonical_transaction_lock


def compact_review_store(root):
    root=Path(root);stats={}
    def changes():
        nonlocal stats
        paths=['reviews/inbox.md','reviews/resolved.md']
        before=[(root/p).read_bytes() if (root/p).exists() else None for p in paths]
        inbox,archive,stats=compact_reviews((before[0] or b'').decode(),(before[1] or b'').decode())
        return [FileChange(p,sha256(old) if old is not None else None,new.encode())
                for p,old,new in zip(paths,before,[inbox,archive]) if (old or b'')!=new.encode()]
    recover_operations(root)
    with canonical_transaction_lock(root):
        proposed=changes()
        if not proposed:return {**stats,'outcome':'unchanged'}
    result=apply_operation(root,operation_id='compact-reviews-'+uuid.uuid4().hex,kind='gardening',
            changes=proposed,metadata={'reason':'lossless resolved-review archive maintenance'})
    if result['outcome']!='applied':raise ValueError('review compaction conflicted')
    return {**stats,**result}


def rotate_reviews(root):
    from .review_archive import rotation_changes
    root=Path(root);recover_operations(root)
    with canonical_transaction_lock(root):changes=rotation_changes(root)
    if not changes:return {'outcome':'unchanged'}
    result=apply_operation(root,operation_id='rotate-reviews-'+uuid.uuid4().hex,kind='gardening',
        changes=changes,metadata={'reason':'bounded lossless review archive rotation'})
    if result['outcome']!='applied':raise ValueError('review rotation conflict')
    return result


def maintain_storage(root):
    before=rotate_reviews(root)
    reviews=compact_review_store(root)
    after=rotate_reviews(root)
    return {'reviews':reviews,'archive_rotations':[before,after],'history':deduplicate_history(root)}
