"""Owner-scoped utensil management and private cookbook adaptations."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response

from app.api.auth import Authenticated
from app.api.contracts import ApiId, private_response
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.recipes import recipe_access
from app.api.workflow import Pipeline, WorkflowConflict
from app.processing.translation import Translation, translate_recipe
from app.schemas import ContractModel
from app.schemas.calibration import Calibration, CalibrationBasis, CalibrationInput, CalibrationRef, CalibrationUpdate
from app.storage.calibrations import CalibrationRepository
from app.storage.dynamodb import PersistenceError

router = APIRouter(tags=["translator"], route_class=PrivateRoute, responses=PRIVATE_ERRORS)


class AdaptationRequest(ContractModel):
    revision_id: ApiId
    target: CalibrationRef | None = None


@router.get("/utensils", response_model=list[Calibration])
def list_utensils(actor: Authenticated, pipeline: Pipeline):
    return CalibrationRepository(pipeline.owner(actor.id)).list()


@router.post("/utensils", response_model=Calibration, status_code=201)
def create_utensil(command: CalibrationInput, actor: Authenticated, pipeline: Pipeline):
    return CalibrationRepository(pipeline.owner(actor.id)).create(command)


@router.get("/utensils/{utensil_id}", response_model=Calibration)
def get_utensil(utensil_id: UUID, actor: Authenticated, pipeline: Pipeline):
    return CalibrationRepository(pipeline.owner(actor.id)).get(utensil_id)


@router.put("/utensils/{utensil_id}", response_model=Calibration)
def update_utensil(utensil_id: UUID, command: CalibrationUpdate, actor: Authenticated, pipeline: Pipeline):
    return CalibrationRepository(pipeline.owner(actor.id)).update(utensil_id, command.version, command)


@router.delete("/utensils/{utensil_id}", status_code=204, response_class=Response)
def delete_utensil(utensil_id: UUID, actor: Authenticated, pipeline: Pipeline, version: int = Query(gt=0)):
    CalibrationRepository(pipeline.owner(actor.id)).delete(utensil_id, version)
    return Response(status_code=204)


@router.post("/recipes/{recipe_id}/adapt-measurements", response_model=Translation)
def adapt_measurements(recipe_id: ApiId, command: AdaptationRequest, actor: Authenticated, pipeline: Pipeline):
    access = recipe_access(pipeline, actor, recipe_id)
    publication = access.published()
    if command.revision_id != publication.revision_id:
        raise WorkflowConflict("The published recipe changed. Open the latest recipe before adapting measurements.")
    graph = access.drafts.get_graph(recipe_id, publication.revision_id)
    if graph is None:
        raise PersistenceError("Published CookGraph is missing")
    target = None
    if command.target is not None:
        item = CalibrationRepository(pipeline.owner(actor.id)).current(command.target.utensil_id, command.target.version)
        if not item.confirmed:
            raise HTTPException(422, "Confirm your utensil calibration before adapting this recipe.")
        target = CalibrationBasis.from_confirmed(item, actor.id)
    return private_response(translate_recipe(publication.revision_id, graph, publication.source_utensils, target))
