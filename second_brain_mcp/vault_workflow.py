"""Public read-only workflow judgment facade."""
from dataclasses import dataclass
from .verification_context import VerificationContext


@dataclass(frozen=True)
class WorkflowService:
    context: VerificationContext

    def assess_novelty(self, source_path, comparison_paths):
        from .workflow_judgments import assess_novelty
        return assess_novelty(self.context,source_path=source_path,comparison_paths=comparison_paths)

    def verify_consolidation(self, source_paths, draft_text):
        from .workflow_judgments import verify_consolidation
        return verify_consolidation(self.context,source_paths=source_paths,draft_text=draft_text)

    def resolve_entity(self, mention, context, candidate_paths):
        from .workflow_judgments import resolve_entity
        return resolve_entity(self.context,mention=mention,context=context,candidate_paths=candidate_paths)
