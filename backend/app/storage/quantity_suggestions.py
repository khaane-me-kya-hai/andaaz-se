"""One owner-scoped estimate batch per published recipe revision."""

from time import time
from uuid import uuid4

from app.agents.quantity_suggestions import SuggestionState
from app.storage.artifacts import OwnerStorage, token


class SuggestionCache:
    def __init__(self, owner: OwnerStorage, recipe_id: str, revision_id: str):
        self.table = owner.table
        self.pk = owner.pk
        self.sk = f"QUANTITY_TIPS#1#{token(recipe_id)}#{token(revision_id)}"

    def read(self) -> tuple[SuggestionState | None, str | None]:
        row = self.table.get(self.pk, self.sk)
        if not row:
            return None, None
        state = SuggestionState.model_validate_json(row["payload"])
        if state.status == "pending" and row["expires_at"] <= time():
            state.status = "failed"
            state.failure = "The previous request was interrupted. You can retry it now."
        return state, row["write_version"]

    def save(self, state: SuggestionState, previous: str | None) -> str:
        version = uuid4().hex
        row = {"PK": self.pk, "SK": self.sk, "payload": state.model_dump_json(),
               "write_version": version, "expires_at": int(time()) + 900}
        op = (self.table.put(row, "write_version = :old", {":old": previous})
              if previous else self.table.put(row))
        self.table.commit(op)
        return version
