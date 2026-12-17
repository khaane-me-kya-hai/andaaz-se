from fastapi import FastAPI

from app.api.routes.health import router as health_router
from app.api.routes.media import router as media_router

app = FastAPI(title="Andaaz Se API", version="0.1.0")
app.include_router(health_router, prefix="/api")
app.include_router(media_router, prefix="/api")
