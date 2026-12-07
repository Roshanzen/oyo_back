"""Backend-only OpenAI client factory and runtime configuration helpers.

Keeps OpenAI credentials and client initialization strictly on the Django backend.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Optional, Tuple

from django.conf import settings
from openai import OpenAI

logger = logging.getLogger(__name__)

_PLACEHOLDER_KEYS = frozenset({
    'your_openai_api_key',
    'your-openai-api-key',
    'your_openai_api_key_here',
    'sk-your-openai-api-key',
    'placeholder',
    'changeme',
})

_client_lock = threading.Lock()
_cached_client: Optional[OpenAI] = None
_cached_signature: Optional[Tuple[str, float, int]] = None


class OpenAIConfigurationError(RuntimeError):
    """Raised when the backend OpenAI configuration is missing or invalid."""


@dataclass(frozen=True)
class OpenAISettings:
    """Typed snapshot of OpenAI settings loaded from Django configuration."""

    provider: str
    api_key: str
    model: str
    timeout_seconds: float
    max_output_tokens: int
    max_tool_rounds: int
    max_history_messages: int
    max_retries: int


def _is_placeholder_key(api_key: str) -> bool:
    normalized = api_key.strip().lower()
    if not normalized:
        return True
    if normalized in _PLACEHOLDER_KEYS:
        return True
    return normalized.startswith('your_') or normalized.startswith('your-')


def get_openai_settings() -> OpenAISettings:
    """Load validated OpenAI configuration values from Django settings."""
    provider = str(getattr(settings, 'AI_PROVIDER', 'openai') or 'openai').strip().lower()
    api_key = str(getattr(settings, 'OPENAI_API_KEY', '') or '').strip()
    model = str(getattr(settings, 'OPENAI_MODEL', 'gpt-4.1-mini') or 'gpt-4.1-mini').strip()

    timeout_seconds = max(1.0, float(getattr(settings, 'OPENAI_TIMEOUT_SECONDS', 30.0) or 30.0))
    max_output_tokens = max(64, int(getattr(settings, 'OPENAI_MAX_OUTPUT_TOKENS', 800) or 800))
    max_tool_rounds = max(1, int(getattr(settings, 'OPENAI_MAX_TOOL_ROUNDS', 5) or 5))
    max_history_messages = max(2, int(getattr(settings, 'OPENAI_MAX_HISTORY_MESSAGES', 12) or 12))
    max_retries = max(0, int(getattr(settings, 'OPENAI_MAX_RETRIES', 2) or 2))

    return OpenAISettings(
        provider=provider,
        api_key=api_key,
        model=model,
        timeout_seconds=timeout_seconds,
        max_output_tokens=max_output_tokens,
        max_tool_rounds=max_tool_rounds,
        max_history_messages=max_history_messages,
        max_retries=max_retries,
    )


def is_openai_configured(config: Optional[OpenAISettings] = None) -> bool:
    """Return True when OpenAI is the active provider and a non-placeholder API key is set."""
    cfg = config or get_openai_settings()
    return cfg.provider == 'openai' and not _is_placeholder_key(cfg.api_key)


def reset_openai_client() -> None:
    """Clear the cached OpenAI client instance (primarily for unit tests)."""
    global _cached_client, _cached_signature
    with _client_lock:
        _cached_client = None
        _cached_signature = None


def get_openai_client(*, force_refresh: bool = False) -> OpenAI:
    """Return a configured backend-only OpenAI client instance.

    Raises:
        OpenAIConfigurationError: If OpenAI is not the configured provider or
            ``OPENAI_API_KEY`` is missing/placeholder.
    """
    global _cached_client, _cached_signature

    cfg = get_openai_settings()
    if cfg.provider != 'openai':
        raise OpenAIConfigurationError(
            f"AI_PROVIDER is set to '{cfg.provider}', expected 'openai'."
        )
    if _is_placeholder_key(cfg.api_key):
        raise OpenAIConfigurationError(
            'OPENAI_API_KEY is not configured on the backend.'
        )

    signature = (cfg.api_key, cfg.timeout_seconds, cfg.max_retries)
    with _client_lock:
        if not force_refresh and _cached_client is not None and _cached_signature == signature:
            return _cached_client

        client = OpenAI(
            api_key=cfg.api_key,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
        )
        _cached_client = client
        _cached_signature = signature
        logger.debug(
            'Initialized OpenAI client (model=%s, timeout=%.1fs, max_retries=%d).',
            cfg.model,
            cfg.timeout_seconds,
            cfg.max_retries,
        )
        return client
