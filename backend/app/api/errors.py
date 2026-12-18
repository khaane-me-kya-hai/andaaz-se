"""Map expected API failures to stable, safe HTTP responses."""

from logging import getLogger

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.api.workflow import WorkerBusy, WorkflowConflict
from app.processing.clarification import ConcurrentDraftUpdate, InvalidClarificationTransition, InvalidCorrection, StaleDraftRevision
from app.processing.cooksync.tracker import InvalidProgress
from app.schemas import ContractModel
from app.storage.dynamodb import PersistenceConflict, PersistenceError
from app.storage.publication import PublicationNotReady
from app.storage.s3 import InvalidVideoUpload, S3ConfigurationError, S3ObjectNotFoundError, S3StorageError, VideoTooLargeError

logger = getLogger(__name__)


class ErrorResponse(ContractModel):
    detail: str


PRIVATE_ERRORS = {
    401: {"model": ErrorResponse, "description": "Missing or invalid bearer credential"},
    403: {"model": ErrorResponse, "description": "Operation is forbidden for this identity"},
    404: {"model": ErrorResponse, "description": "Resource is unavailable to this identity"},
    409: {"model": ErrorResponse, "description": "Workflow state or write conflict"},
    503: {"model": ErrorResponse, "description": "Private storage or processing capacity unavailable"},
}


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def mapped(request: Request):
            try:
                return await handler(request)
            except (HTTPException, RequestValidationError):
                raise
            except (KeyError, S3ObjectNotFoundError):
                raise HTTPException(404, "The requested private resource was not found") from None
            except PermissionError:
                raise HTTPException(403, "This identity cannot perform that operation") from None
            except VideoTooLargeError as exc:
                raise HTTPException(413, str(exc)) from None
            except (InvalidVideoUpload, InvalidCorrection) as exc:
                raise HTTPException(422, str(exc)) from None
            except (WorkflowConflict, PublicationNotReady, InvalidClarificationTransition, StaleDraftRevision, InvalidProgress) as exc:
                raise HTTPException(409, str(exc)) from None
            except (PersistenceConflict, ConcurrentDraftUpdate):
                raise HTTPException(409, "The record changed. Reload it before trying again.") from None
            except WorkerBusy as exc:
                raise HTTPException(503, str(exc), headers={"Retry-After": "5"}) from None
            except (PersistenceError, S3ConfigurationError):
                raise HTTPException(503, "Private storage is unavailable. Try again shortly.") from None
            except S3StorageError:
                raise HTTPException(502, "S3 could not complete the media request") from None
            except Exception as exc:
                logger.error("Private API request failed (%s)", type(exc).__name__)
                raise HTTPException(500, "The request could not be completed") from None

        return mapped
