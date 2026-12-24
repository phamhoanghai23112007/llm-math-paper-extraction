"""
retry_utils.py
──────────────
Lightweight retry-with-exponential-backoff utility.

Usage
-----
    from retry_utils import retry_call, RetryConfig

    result = retry_call(
        fn=lambda: extract_model_from_image(path, client),
        config=RetryConfig(max_attempts=3, base_delay=2.0),
        label="model extraction p3",
    )
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pyd_models import RetryConfig
logger = logging.getLogger(__name__)

def retry_call(fn, config: RetryConfig, label: str = "call"):
    """
    Call fn() up to config.max_attempts times.

    Raises the last exception if all attempts fail.
    """
    last_exc: Exception | None = None

    for attempt in range(1, config.max_attempts + 1):
        try:
            return fn()
        except config.retryable as exc:
            last_exc = exc
            if attempt == config.max_attempts:
                logger.error(
                    "[retry] %s failed after %d attempt(s): %s",
                    label, attempt, exc,
                )
                raise
            delay = config.base_delay * (config.backoff ** (attempt - 1))
            logger.warning(
                "[retry] %s attempt %d/%d failed (%s). Retrying in %.1fs…",
                label, attempt, config.max_attempts, exc, delay,
            )
            time.sleep(delay)

    raise last_exc  # unreachable, satisfies type-checkers