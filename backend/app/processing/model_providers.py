"""Explicit model-provider selection shared by perception and Strands extraction."""

from __future__ import annotations

from contextlib import contextmanager
from threading import BoundedSemaphore, Lock
from typing import TYPE_CHECKING

from app.core.config import Settings

if TYPE_CHECKING:
    from strands.models import Model


class ProviderConfigurationError(RuntimeError):
    """The explicitly selected provider is not configured."""


class ProviderConcurrencyLimit(RuntimeError):
    """A bounded model request slot was not available before timeout."""


_SLOT_LOCK = Lock()
_SLOTS: dict[int, BoundedSemaphore] = {}


@contextmanager
def inference_slot(config: Settings):
    """Share a bounded per-process request pool across vision and extraction providers."""
    limit = config.ai_max_concurrent_requests
    with _SLOT_LOCK:
        semaphore = _SLOTS.setdefault(limit, BoundedSemaphore(limit))
    if not semaphore.acquire(timeout=min(config.aws_bedrock_timeout_seconds, 300)):
        raise ProviderConcurrencyLimit("The configured inference concurrency limit is busy")
    try:
        yield
    finally:
        semaphore.release()


def provider_identity(config: Settings) -> tuple[str, str]:
    if config.ai_provider == "gemini":
        return "gemini", config.gemini_model
    return "bedrock", config.aws_bedrock_model_id or "amazon.nova-lite-v1:0"


def create_strands_model(
    config: Settings, max_output_tokens: int, *, bedrock_factory=None,
) -> "Model":
    """Create the configured Strands model without fallback or implicit provider changes."""
    if config.ai_provider == "gemini":
        if config.gemini_api_key is None or not config.gemini_api_key.get_secret_value().strip():
            raise ProviderConfigurationError("Gemini API key is not configured")
        try:
            from strands.models.gemini import GeminiModel
        except ImportError as exc:
            raise ProviderConfigurationError("Install the optional Gemini provider dependencies") from exc
        return GeminiModel(
            client_args={
                "api_key": config.gemini_api_key.get_secret_value(),
                "http_options": {
                    "timeout": int(config.aws_bedrock_timeout_seconds * 1000),
                    "retry_options": {"attempts": 1},
                },
            },
            model_id=config.gemini_model,
            params={"temperature": 0.0, "max_output_tokens": max_output_tokens},
        )

    if bedrock_factory is None:
        raise ProviderConfigurationError("A Bedrock model factory is required")
    return bedrock_factory(config, max_output_tokens)
