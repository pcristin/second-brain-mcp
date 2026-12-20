"""Single assembled tool specification for discovery and invocation policy."""
from dataclasses import dataclass
import os
from types import SimpleNamespace
from typing import Any

CORE = frozenset('get_memory_catalog recall_context read_page search_wiki list_recent list_commitments manage_task list_projects project_briefing answer_context save_memory capture_memory ingest_source append_review list_reviews resolve_review promote_review_to_memory update_memory health_status'.split())
CORE |= frozenset({'list_records','manage_record','project_catchup','periodic_review'})
CORE |= frozenset({'personal_agenda','situation_overview','check_conditions'})
CORE |= frozenset({'daily_briefing','inventory_status','troubleshoot'})
LEGACY = frozenset({'consolidate_memories','draft_concepts_from_source'})
ADMIN = frozenset('metrics_status lint_vault embedding_status rebuild_retrieval_index reindex_embeddings reindex_pending_embeddings drain_embedding_queue connector_event_status replay_connector_event ingest_connector_event memory_lifecycle_status retract_memory restore_memory forget_memory undo_memory_operation triage_status'.split())
PROFILES = {'all','core','advanced','admin','legacy'}


def selected_profile():
    profile=os.environ.get('SECOND_BRAIN_TOOL_PROFILE','all').strip()
    if profile not in PROFILES:raise ValueError('invalid tool profile (SECOND_BRAIN_TOOL_PROFILE); expected all, core, advanced, admin or legacy')
    return profile


@dataclass(frozen=True)
class ToolSpec:
    definition: dict[str,Any]
    handler: Any
    group: str
    deprecated: bool = False

    @property
    def name(self):return self.handler.name

    def available(self,vault,profile):
        return self.handler.available(vault) and (profile=='all' or self.group=='core' or self.group==profile)


def build_tool_specs(vault):
    from .tool_catalog import _catalog_definitions
    from .tool_registry import _all_handlers
    definitions={item['name']:item for item in _catalog_definitions(True,True)}
    handlers={item.name:item for item in _all_handlers(vault)}
    if definitions.keys()!=handlers.keys():raise RuntimeError('tool specification catalog/handler mismatch')
    specs=[]
    for name,definition in definitions.items():
        group='core' if name in CORE else 'legacy' if name in LEGACY else 'admin' if name in ADMIN else 'advanced'
        if name in {'consolidate_memories','apply_gardening'}:
            definition['annotations']['openWorldHint'] = True
        if name in LEGACY:
            definition['description']='Compatibility tool. Prefer '+('garden_memory/apply_gardening' if name=='consolidate_memories' else 'ingest_source followed by explicit review')+'. '+definition['description']
        specs.append(ToolSpec(definition,handlers[name],group,name in LEGACY))
    return specs


def definitions_for(write_enabled=False,openai_enabled=False):
    vault=SimpleNamespace(write_enabled=write_enabled,openai_enabled=openai_enabled)
    profile=selected_profile()
    return [spec.definition for spec in build_tool_specs(vault) if spec.available(vault,profile)]
