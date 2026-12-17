from fastapi import FastAPI

from app.api.routes.health import router as health_router

app = FastAPI(title="Andaaz Se API", version="0.1.0")
app.include_router(health_router, prefix="/api")
