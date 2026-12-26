"""Declarative runtime registry for Second Brain MCP tool handlers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from .search_api import search_page
from .taxonomy_filters import filter_arguments
from .catalog_discovery import get_memory_catalog
from .recall_projection import compact_recall
from . import local_discovery
from .commitments import list_commitments, with_hint
from .tasks import manage_task
from .personal_records import manage_record
from .continuity import periodic_review, project_catchup
from .planning import personal_agenda, situation_overview
from .briefing import daily_briefing
from .inventory import inventory_status
from .incidents import troubleshoot
from .conditions import check_conditions
from .personal_query import list_records, with_personal_context


@dataclass(frozen=True)
class ToolHandler:
    """One tool invocation and its runtime availability requirements."""

    name: str
    invoke: Callable[[dict[str, Any]], Any]
    requires_write: bool = False
    requires_openai: bool = False

    def available(self, vault: Any) -> bool:
        return (
            (not self.requires_write or bool(vault.write_enabled))
            and (
                not self.requires_openai
                or bool(vault.openai_enabled)
            )
        )


def _all_handlers(vault: Any) -> list[ToolHandler]:
    def project_option(arguments):
        return {"project": arguments["project"]} if "project" in arguments else {}

    def recall(arguments):
        options = project_option(arguments)
        if local_discovery.directory() and arguments.get("mode", "fast") == "fast":
            options["agent_view"] = "compact" if arguments.get("compact") else "full"
        result = vault.recall_context(
            query=arguments["query"], page_types=arguments.get("page_types"),
            limit=arguments.get("limit", 10), include_recent=arguments.get("include_recent", True),
            mode=arguments.get("mode", "fast"), scope=arguments.get("scope"),
            as_of=arguments.get("as_of"), **filter_arguments(arguments), **options,
        )
        view = compact_recall(result) if arguments.get("compact") else result
        return view if "project" in arguments else with_personal_context(vault,arguments,view)

    def answer(arguments):
        result = vault.answer_context(
            query=arguments["query"], page_types=arguments.get("page_types"), limit=arguments.get("limit", 5),
            **{k: arguments[k] for k in ("scope", "as_of", "project") if k in arguments},
            **filter_arguments(arguments),
        )
        return result if "project" in arguments else with_personal_context(vault, arguments, result)

    return [
        ToolHandler('get_memory_catalog', lambda arguments: get_memory_catalog(**arguments)),
        ToolHandler('list_commitments', lambda arguments: list_commitments(vault, **arguments)),
        ToolHandler('manage_task', lambda arguments: manage_task(vault, **arguments), requires_write=True),
        ToolHandler('list_records', lambda args: list_records(vault,**args)),
        ToolHandler('project_catchup', lambda args: project_catchup(vault,**args)),
        ToolHandler('periodic_review', lambda args: periodic_review(vault,**args)),
        ToolHandler('personal_agenda', lambda args: personal_agenda(vault, **args)),
        ToolHandler('situation_overview', lambda args: situation_overview(vault, **args)),
        ToolHandler('daily_briefing', lambda args: daily_briefing(vault, **args)),
        ToolHandler('inventory_status', lambda args: inventory_status(vault, **args)),
        ToolHandler('troubleshoot', lambda args: troubleshoot(vault, **args)),
        ToolHandler('check_conditions', lambda args: check_conditions(vault, **args)),
        ToolHandler('manage_record', lambda args: manage_record(vault,**args), requires_write=True),
        ToolHandler('list_projects',lambda arguments:vault.list_projects(**arguments)),
        ToolHandler('register_project',lambda arguments:vault.register_project(**arguments),requires_write=True),
        ToolHandler('preview_triage',lambda arguments:vault.preview_triage(**arguments)),
        ToolHandler('apply_triage',lambda arguments:vault.apply_triage(**arguments),requires_write=True),
        ToolHandler('assess_novelty',lambda arguments:vault.assess_novelty(**arguments)),
        ToolHandler('verify_consolidation',lambda arguments:vault.verify_consolidation(**arguments)),
        ToolHandler('resolve_entity',lambda arguments:vault.resolve_entity(**arguments)),
        ToolHandler('verify_answer',lambda arguments:vault.verify_answer(**arguments)),
        ToolHandler('triage_status',lambda arguments:vault.triage_status(**arguments)),
        ToolHandler(
            "search_wiki",
            lambda arguments: search_page(vault,"search_wiki",**arguments),
        ),
        ToolHandler(
            "read_page",
            lambda arguments: vault.read_page_snapshot(**arguments),
        ),
        ToolHandler(
            "list_recent",
            lambda arguments: vault.list_recent(arguments.get("limit", 10), **project_option(arguments)),
        ),
        ToolHandler(
            "list_reviews",
            lambda arguments: vault.list_reviews(
                review_id=arguments.get("review_id", ""),
                status=arguments.get("status", "unresolved"),
                limit=arguments.get("limit", 20),
                include_raw=arguments.get("include_raw", False),
                cursor=arguments.get("cursor", ""),
            ),
        ),
        ToolHandler(
            "lint_vault",
            lambda _arguments: vault.lint_vault(),
        ),
        ToolHandler(
            "embedding_status",
            lambda _arguments: vault.embedding_status(),
        ),
        ToolHandler(
            "metrics_status",
            lambda _arguments: vault.metrics_status(),
        ),
        ToolHandler(
            "health_status",
            lambda _arguments: vault.health_status(),
        ),
        ToolHandler(
            "rebuild_retrieval_index",
            lambda _arguments: vault.rebuild_retrieval_index(),
        ),
        ToolHandler(
            "hybrid_search_wiki",
            lambda arguments: vault.hybrid_search_wiki(
                arguments["query"],
                arguments.get("limit", 10),
                **project_option(arguments),
                **filter_arguments(arguments),
            ),
        ),
        ToolHandler("recall_context", recall),
        ToolHandler(
            "project_briefing",
            lambda arguments: vault.project_briefing(**arguments),
        ),
        ToolHandler(
            "garden_memory",
            lambda arguments: vault.garden_memory(**arguments),
        ),
        ToolHandler(
            "connect_source_to_projects",
            lambda arguments: vault.connect_source_to_projects(**arguments),
        ),
        ToolHandler(
            "update_memory",
            lambda arguments: vault.update_memory(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "undo_memory_operation",
            lambda arguments: vault.undo_memory_operation(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "apply_gardening",
            lambda arguments: vault.apply_gardening(**arguments),
            requires_write=True,
        ),
        ToolHandler("answer_context", answer),
        ToolHandler(
            "reindex_embeddings",
            lambda _arguments: vault.reindex_embeddings(),
            requires_openai=True,
        ),
        ToolHandler(
            "reindex_pending_embeddings",
            lambda arguments: vault.reindex_pending_embeddings(
                arguments.get("limit", 25)
            ),
            requires_openai=True,
        ),
        ToolHandler(
            "drain_embedding_queue",
            lambda arguments: vault.drain_embedding_queue(
                arguments.get("max_jobs", 1)
            ),
            requires_openai=True,
        ),
        ToolHandler(
            "semantic_search_wiki",
            lambda arguments: vault.semantic_search_wiki(
                arguments["query"],
                arguments.get("limit", 10),
                **project_option(arguments),
                **filter_arguments(arguments),
            ),
            requires_openai=True,
        ),
        ToolHandler(
            "draft_concepts_from_source",
            lambda arguments: vault.draft_concepts_from_source(
                **arguments
            ),
            requires_openai=True,
        ),
        ToolHandler(
            "save_memory",
            lambda arguments: with_hint(vault.save_memory(**arguments), arguments),
            requires_write=True,
        ),
        ToolHandler(
            "ingest_source",
            lambda arguments: vault.ingest_source(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "ingest_connector_event",
            lambda arguments: vault.ingest_connector_event(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "connector_event_status",
            lambda arguments: vault.connector_event_status(
                arguments["connector"],
                arguments["event_id"],
            ),
        ),
        ToolHandler(
            "replay_connector_event",
            lambda arguments: vault.replay_connector_event(
                arguments["connector"],
                arguments["event_id"],
            ),
            requires_write=True,
        ),
        ToolHandler(
            "append_review",
            lambda arguments: vault.append_review(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "resolve_review",
            lambda arguments: vault.resolve_review(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "promote_review_to_memory",
            lambda arguments: vault.promote_review_to_memory(
                **arguments
            ),
            requires_write=True,
        ),
        ToolHandler(
            "capture_memory",
            lambda arguments: with_hint(vault.capture_memory(**arguments), arguments),
            requires_write=True,
        ),
        ToolHandler(
            "search_sources",
            lambda arguments: search_page(vault,"search_sources",**arguments),
        ),
        ToolHandler(
            "query_memory_graph",
            lambda arguments: vault.query_memory_graph(**arguments),
        ),
        ToolHandler(
            "memory_lifecycle_status",
            lambda _arguments: vault.memory_lifecycle_status(),
        ),
        ToolHandler(
            "consolidate_memories",
            lambda arguments: vault.consolidate_memories(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "retract_memory",
            lambda arguments: vault.retract_memory(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "restore_memory",
            lambda arguments: vault.restore_memory(**arguments),
            requires_write=True,
        ),
        ToolHandler(
            "forget_memory",
            lambda arguments: vault.forget_memory(**arguments),
            requires_write=True,
        ),
    ]


def build_tool_registry(
    vault: Any,
    *,
    available_only: bool = True,
) -> dict[str, ToolHandler]:
    """Build the handler registry, optionally including gated handlers."""

    from .tool_spec import build_tool_specs, selected_profile
    profile = selected_profile()
    return {spec.name: spec.handler for spec in build_tool_specs(vault)
            if not available_only or spec.available(vault, profile)}
