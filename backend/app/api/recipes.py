"""Resolve family cookbook and draft access from trusted identity and grants."""

from dataclasses import dataclass

from app.api.auth import Actor
from app.api.workflow import Workflow
from app.processing.clarification import ClarificationService
from app.storage.drafts import DynamoClarificationRepository, RecipeDraftMetadata
from app.storage.publication import PublishedRecipeMetadata, RecipePublicationService


@dataclass
class RecipeAccess:
    drafts: DynamoClarificationRepository
    actor: Actor
    meta: RecipeDraftMetadata

    @property
    def is_owner(self) -> bool:
        return self.drafts.owner.owner_id == self.actor.id

    def clarification(self) -> ClarificationService:
        return ClarificationService(self.drafts, authorize=lambda actor, recipe, operation: (
            actor == self.actor.id and recipe == self.meta.draft_id
            and (self.is_owner or operation in {"read", "submit", "review"})
        ))

    def publication(self) -> RecipePublicationService:
        return RecipePublicationService(self.drafts, authorize=lambda actor, recipe, operation: (
            actor == self.actor.id and recipe == self.meta.draft_id and (self.is_owner or operation == "read")
        ))

    def published(self, revision_id: str | None = None) -> PublishedRecipeMetadata:
        record = self.publication().get_published(self.meta.draft_id, actor_id=self.actor.id, revision_id=revision_id)
        if record is None:
            raise KeyError("Published recipe not found")
        return record


def recipe_access(pipeline: Workflow, actor: Actor, recipe_id: str) -> RecipeAccess:
    drafts = DynamoClarificationRepository(pipeline.owner(actor.id))
    meta = drafts.get_metadata(recipe_id)
    if meta is None and recipe_id in actor.reviewer_grants:
        drafts = DynamoClarificationRepository(pipeline.owner(actor.reviewer_grants[recipe_id]))
        meta = drafts.get_metadata(recipe_id)
    if meta is None:
        raise KeyError("Recipe not found")
    return RecipeAccess(drafts, actor, meta)
