"""Owner-scoped processing job status and execution."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Query

from app.agents.contracts import ExtractionOutcome
from app.api.auth import Authenticated
from app.api.contracts import ApiId, JobDetail, JobSummary, StartRequest, private_response
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.workflow import Pipeline
from app.storage.drafts import DynamoClarificationRepository
from app.storage.jobs import DynamoProcessingJobRepository

router = APIRouter(prefix="/jobs", tags=["jobs"], route_class=PrivateRoute, responses=PRIVATE_ERRORS)


@router.get("", response_model=list[JobSummary])
def list_jobs(
    actor: Authenticated, pipeline: Pipeline, limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: ApiId | None = None,
):
    owner = pipeline.owner(actor.id)
    drafts = DynamoClarificationRepository(owner)
    return [
        JobSummary.from_stored(pipeline.retry_view(item, owner), draft_available=drafts.get_metadata(item.job.id) is not None)
        for item in DynamoProcessingJobRepository(owner).list_jobs(limit=limit, after=after)
    ]


@router.get("/{job_id}", response_model=JobDetail)
def get_job(job_id: ApiId, actor: Authenticated, pipeline: Pipeline):
    owner = pipeline.owner(actor.id)
    item = DynamoProcessingJobRepository(owner).get(job_id)
    if item is None:
        raise KeyError("Job not found")
    draft = DynamoClarificationRepository(owner).get_metadata(job_id)
    return JobDetail.from_stored(pipeline.retry_view(item, owner), draft_available=draft is not None)


@router.get("/{job_id}/extraction", response_model=ExtractionOutcome)
def get_extraction(job_id: ApiId, actor: Authenticated, pipeline: Pipeline):
    result = DynamoProcessingJobRepository(pipeline.owner(actor.id)).get_extraction(job_id)
    if result is None:
        raise KeyError("Extraction not available")
    return private_response(result)


@router.post("/{job_id}/start", response_model=JobDetail, status_code=202)
def start_job(
    job_id: ApiId, actor: Authenticated, pipeline: Pipeline, background: BackgroundTasks, request: StartRequest | None = None,
):
    owner = pipeline.owner(actor.id)
    # Read metadata before claiming so a failed read cannot leave an unscheduled running job.
    draft = DynamoClarificationRepository(owner).get_metadata(job_id)
    item, start = pipeline.claim(
        DynamoProcessingJobRepository(owner), job_id,
        retry=request.retry if request else False,
        external_ai_consent=request.external_ai_consent if request else False,
    )
    if start:
        background.add_task(pipeline.run_claimed, actor.id, item)
    return JobDetail.from_stored(item, draft_available=draft is not None)
