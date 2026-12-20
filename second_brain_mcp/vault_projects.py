"""Owner-authorized project definition registration through audited operations."""
from __future__ import annotations
import uuid
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Callable
from .frontmatter import yaml_scalar
from .memory_operations import FileChange, apply_operation
from .memory_operation_validation import validate_canonical_path, validate_operation_id
from .project_catalog import canonical_json,load_project_catalog,resolve_project_identity,paginate_projects,sha256

class ProjectService:
    """Audited project operations with explicit guards and commit notification."""

    def __init__(self, *, root: Path,
                 read_snapshot: Callable[[], AbstractContextManager[int]],
                 require_write: Callable[[], None], after_commit: Callable[[], None]):
        self.root = root
        self.read_snapshot = read_snapshot
        self.require_write = require_write
        self.after_commit = after_commit

    def list_projects(self,query='',limit=20,cursor='') -> dict:
        with self.read_snapshot():
            return paginate_projects(load_project_catalog(self.root),query,limit,cursor)

    def register_project(self,*,name:str,operation_id:str,expected_hashes:dict,description='',aliases=None,definition_paths=None,scope='',project_id='',status='active') -> dict:
        self.require_write(); validate_operation_id(operation_id)
        aliases=[] if aliases is None else aliases
        definition_paths=[] if definition_paths is None else definition_paths
        if not isinstance(name,str) or not 1<=len(name.strip())<=200 or len(operation_id)>48:
            raise ValueError('invalid_project_name_or_operation')
        if not isinstance(description,str) or len(description)>2000 or not isinstance(scope,str) or len(scope)>200:
            raise ValueError('invalid_project_description')
        if status not in {'active','paused','done','archived'} or not isinstance(expected_hashes,dict):
            raise ValueError('invalid_project_registration')
        for values,max_length in ((aliases,200),(definition_paths,512)):
            if not isinstance(values,list) or len(values)>20 or any(not isinstance(x,str) or not 1<=len(x)<=max_length for x in values):
                raise ValueError('invalid_project_list')
        pid=str(uuid.UUID(project_id)) if project_id else str(uuid.uuid5(uuid.NAMESPACE_URL,'urn:secondbrain:project:'+operation_id))
        catalog=load_project_catalog(self.root)
        existing=resolve_project_identity(pid,catalog)
        if existing['status']=='ambiguous':
            raise ValueError('ambiguous_project_id')
        target=existing['project']['path'] if existing['project'] else 'wiki/projects/project-'+pid+'.md'
        if project_id and not existing['project']:
            raise ValueError('unknown_project_id')
        expected=expected_hashes.get(target)
        if project_id and target not in expected_hashes:
            raise ValueError('missing_project_expected_hash')
        fields={'title':name.strip(),'type':'project','entity_kind':'project_definition','project_id':pid,
            'description':description,'aliases_json':canonical_json(aliases),'definition_paths_json':canonical_json(definition_paths),
            'scope':scope,'status':status,'privacy':'personal','trust_zone':'canonical'}
        after=('---\n'+'\n'.join(k+': '+yaml_scalar(v) for k,v in fields.items())+'\n---\n# '+name.strip()+'\n\n'+description+'\n').encode()
        def changes():
            for reference in definition_paths:
                validate_canonical_path(self.root,reference)
                if reference not in expected_hashes or not (self.root/reference).is_file() or sha256((self.root/reference).read_bytes())!=expected_hashes[reference]:
                    raise ValueError('stale_reference')
            current=load_project_catalog(self.root)
            matches=[p for p in current['projects'] if p['project_id']==pid]
            if len(matches)>1 or (matches and matches[0]['path']!=target):
                raise ValueError('ambiguous_project_id')
            return [FileChange(target,expected,after)]
        result=apply_operation(self.root,operation_id=operation_id,kind='project',changes=[],metadata={'project_id':pid,'reason':'explicit project registration','request_sha256':sha256(after)},change_factory=changes)
        if result.get('outcome') not in {'applied','already_applied'}:
            raise ValueError('project_registration_conflict')
        project=resolve_project_identity(pid,load_project_catalog(self.root))['project']
        self.after_commit()
        return {'project':project,'operation':{'operation_id':operation_id,'already_applied':result['outcome']=='already_applied','paths':[target],'commit':{'committed':True,'rev':result.get('commit','')},'proposal_ids':[]}}
