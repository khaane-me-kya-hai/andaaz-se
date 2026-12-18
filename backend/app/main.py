from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.routes.calibrations import router as calibration_router
from app.api.routes.cooksync import router as cooksync_router
from app.api.routes.health import router as health_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.media import router as media_router
from app.api.routes.recipes import router as recipes_router

app = FastAPI(title="Andaaz Se API", version="0.1.0")
app.include_router(health_router, prefix="/api")
app.include_router(media_router, prefix="/api")
app.include_router(jobs_router, prefix="/api")
app.include_router(recipes_router, prefix="/api")
app.include_router(calibration_router, prefix="/api")
app.include_router(cooksync_router, prefix="/api")


class ApiCacheControl:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def mark_private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        private_api = scope["type"] == "http" and scope["path"].startswith("/api/")
        await self.app(scope, receive, mark_private if private_api else send)


app.add_middleware(ApiCacheControl)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": [
        {key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()
    ]})
