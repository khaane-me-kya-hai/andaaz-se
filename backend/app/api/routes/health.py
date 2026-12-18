from fastapi import APIRouter

from app.core.config import settings

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    model = settings.gemini_model if settings.ai_provider == "gemini" else settings.aws_bedrock_model_id
    return {"status": "ok", "ai_provider": settings.ai_provider, "ai_model": model}
