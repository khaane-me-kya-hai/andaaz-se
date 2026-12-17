"""Shared scalar types and Pydantic base model for API contracts."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints

ContractId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MediaSeconds = Annotated[FiniteFloat, Field(ge=0)]
Confidence = Annotated[FiniteFloat, Field(ge=0, le=1)]


class ContractModel(BaseModel):
    """Base for versionable JSON contracts with strict field names."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)
