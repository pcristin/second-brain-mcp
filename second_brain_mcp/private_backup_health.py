"""Report age and ciphertext integrity of the last restore-verified private backup."""
from datetime import datetime,timezone
import json
from pathlib import Path
import re
from .private_backup import _digest


def attach_private_backup(root,status):
    directory=Path(root)/'backups-private'
    if not directory.exists():return status
    private={'configured':True,'ok':False,'verified':False}
    try:
        receipt=json.loads((directory/'latest-verified.json').read_text())
        name=receipt['archive']
        if not re.fullmatch(r'second-brain-private-\d{8}T\d{6}Z-[0-9a-f]{8}\.tar\.gz\.gpg',name):raise ValueError('archive name')
        archive=directory/name
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(receipt['created_at'])).total_seconds()
        valid=(receipt.get('verified') is True and receipt.get('encrypted') is True and
               not archive.is_symlink() and archive.is_file() and _digest(archive)==receipt['sha256'])
        private.update({'archive':name,'age_seconds':max(0,int(age)),'verified':valid,
            'ok':valid and -300<=age<=36*3600,'files':receipt.get('files',0),'triage_state':receipt.get('triage_state',False)})
    except (OSError,ValueError,KeyError,TypeError):private['reason']='private_backup_missing_or_invalid'
    if not private['ok']:
        status={**status,'ok':False,'disabled_reason':'private_backup_stale_or_invalid'}
    return {**status,'private_backup':private}
