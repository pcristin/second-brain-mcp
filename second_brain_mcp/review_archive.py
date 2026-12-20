"""Content-addressed bounded review archive segments, still ordinary Markdown."""
import re
from .memory_operation_journal import sha256
from .memory_operations import FileChange
from .gardening_renderers import review_records

ARCHIVE_PATTERN=re.compile(r'reviews/archive/[0-9a-f]{64}\.md')


def read_archives(root):
    directory=root/'reviews/archive'
    if directory.is_symlink():raise ValueError('review archive directory is a symlink')
    parts=[]
    for path in sorted(directory.glob('*.md')):
        if path.is_symlink() or not ARCHIVE_PATTERN.fullmatch(path.relative_to(root).as_posix()):
            raise ValueError('invalid review archive path')
        parts.append(path.read_bytes().removeprefix(b'# Resolved Reviews\n'))
    return b'\n\n'.join(parts)


def rotation_changes(root,limit=128000):
    path=root/'reviews/resolved.md'
    if not path.exists() or path.stat().st_size<=limit:return []
    original=path.read_bytes();text=original.decode();records=review_records(text,'reviews/resolved.md','')
    if not records:return []
    chunks=[];current=text[:records[0]['start']]
    for record in records:
        block=record['block']
        if len((current+block).encode())>limit and current.strip()!='# Resolved Reviews':
            chunks.append(current);current='# Resolved Reviews\n\n'
        current+=block
    if current:chunks.append(current)
    changes=[]
    for chunk in chunks:
        raw=chunk.encode();relative='reviews/archive/'+sha256(raw)+'.md';target=root/relative
        if target.exists():
            if target.is_symlink() or target.read_bytes()!=raw:raise ValueError('archive segment collision')
        else:changes.append(FileChange(relative,None,raw))
    changes.append(FileChange('reviews/resolved.md',sha256(original),b'# Resolved Reviews\n'))
    return changes
