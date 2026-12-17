"""Resolve opaque bearer credentials to server-configured private identities."""

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, settings

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Actor:
    id: str
    reviewer_grants: dict[str, str]


def get_api_settings() -> Settings:
    return settings


def get_actor(
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    config: Annotated[Settings, Depends(get_api_settings)],
) -> Actor:
    if auth is not None and 32 <= len(auth.credentials) <= 512:
        hashed = sha256(auth.credentials.encode()).hexdigest()
        identities = [
            identity for identity, expected in config.api_token_hashes.items()
            if compare_digest(hashed.encode("ascii"), expected.encode("utf-8"))
        ]
        if len(identities) == 1 and identities[0] and identities[0] == identities[0].strip():
            identity = identities[0]
            return Actor(identity, config.api_reviewer_grants.get(identity, {}))
    raise HTTPException(401, "A valid bearer credential is required", headers={"WWW-Authenticate": "Bearer"})


Authenticated = Annotated[Actor, Depends(get_actor)]
