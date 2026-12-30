"""Extensible AI provider registry and factory."""
from __future__ import annotations

import os
from typing import Callable, Optional

from integrations.base_provider import BaseAIProvider, ProviderError
from integrations.gemini_provider import GeminiProvider
from integrations.mock_provider import MockAIProvider
from integrations.openai_provider import OpenAIProvider

ProviderBuilder = Callable[[dict], BaseAIProvider]


class ProviderFactory:
    """Registry-based factory allowing new AI search platforms to be added cleanly."""

    _registry: dict[str, ProviderBuilder] = {}

    @classmethod
    def register(cls, platform: str, builder: ProviderBuilder) -> None:
        cls._registry[platform.strip().lower()] = builder

    @classmethod
    def supported_platforms(cls) -> list[str]:
        return sorted(cls._registry.keys())

    @classmethod
    def get_provider(
        cls,
        platform: str,
        *,
        mode: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        max_retries: Optional[int] = None,
        base_url: Optional[str] = None,
    ) -> BaseAIProvider:
        platform_key = platform.strip().lower()
        effective_mode = (mode or os.getenv("AI_PROVIDER_MODE", "mock")).strip().lower()

        if effective_mode == "mock":
            if platform_key not in cls._registry:
                raise ProviderError(f"Unsupported AI platform: {platform}")
            return MockAIProvider(platform_name=platform_key, model=model or "")

        builder = cls._registry.get(platform_key)
        if not builder:
            raise ProviderError(f"Unsupported AI platform: {platform}")

        return builder(
            {
                "api_key": api_key,
                "model": model,
                "timeout_seconds": timeout_seconds,
                "max_retries": max_retries,
                "base_url": base_url,
            }
        )


def _build_openai(cfg: dict) -> OpenAIProvider:
    # Provider-level max_retries defaults to 0; Celery / orchestrator owns the single retry policy.
    return OpenAIProvider(
        api_key=cfg.get("api_key") or os.getenv("OPENAI_API_KEY", ""),
        model=cfg.get("model") or os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        timeout_seconds=cfg.get("timeout_seconds") or int(os.getenv("OPENAI_TIMEOUT_SECONDS", "60")),
        max_retries=cfg.get("max_retries") if cfg.get("max_retries") is not None else 0,
        require_web_search=os.getenv("OPENAI_REQUIRE_WEB_SEARCH", "True").lower() in {"1", "true", "yes"},
        base_url=cfg.get("base_url") or os.getenv("OPENAI_BASE_URL", "").strip(),
    )


def _build_gemini(cfg: dict) -> GeminiProvider:
    # Provider-level max_retries defaults to 0; Celery / orchestrator owns the single retry policy.
    return GeminiProvider(
        api_key=cfg.get("api_key") or os.getenv("GEMINI_API_KEY", ""),
        model=cfg.get("model") or os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        timeout_seconds=cfg.get("timeout_seconds") or int(os.getenv("GEMINI_TIMEOUT_SECONDS", "60")),
        max_retries=cfg.get("max_retries") if cfg.get("max_retries") is not None else 0,
        base_url=cfg.get("base_url") or os.getenv("GEMINI_BASE_URL", "").strip(),
    )


ProviderFactory.register("openai", _build_openai)
ProviderFactory.register("gemini", _build_gemini)
