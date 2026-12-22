"""OpenRouter Decisions API client for the resolver's keyword judge.

The decision model (Perplexity Decider / TypeSafe Jev family) does not generate
chat text: it answers named questions with calibrated probabilities. It reads a
`state` (text, JSON, images) and returns `answers` keyed by question id.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import httpx

from mnemosyne.logger import get_logger

log = get_logger("resolver.decision")

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
RETRY_STATUS = {429, 500, 502, 503, 504}


def batches(items: list[Any], size: int) -> Iterable[list[Any]]:
    """Split items into bounded consecutive batches."""
    size = max(1, int(size))
    for start in range(0, len(items), size):
        yield items[start : start + size]


def noul_probability(answer: Any) -> float | None:
    """Extract a calibrated probability from a `noul` decision answer."""
    if not isinstance(answer, dict) or answer.get("type") != "noul":
        return None
    value = answer.get("noul")
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    return None


def probability_bucket(
    probability: float | None, present_threshold: float, absent_threshold: float
) -> str:
    """Classify a probability as present, absent or ambiguous."""
    if probability is None:
        return "ambiguous"
    if probability >= present_threshold:
        return "present"
    if probability < absent_threshold:
        return "absent"
    return "ambiguous"


class DecisionError(RuntimeError):
    """The decision endpoint refused or failed; callers can fall back."""


#: free slug -> paid slug learned after an HTTP 429 during this process.
_MODEL_FALLBACKS: dict[str, str] = {}


def _paid_fallback_model(model: str) -> str | None:
    text = str(model or "").strip()
    if not text.endswith(":free"):
        return None
    paid = text[:-5]
    return paid or None


def reset_model_fallbacks() -> None:
    """Forget learned 429 fallbacks (tests / explicit reset)."""
    _MODEL_FALLBACKS.clear()


def resolve_openrouter_key(vault_get=None) -> str | None:
    """OpenRouter key from env (upper or lower case), then the vault."""
    for name in ("OPENROUTER_API_KEY", "openrouter_api_key"):
        key = os.environ.get(name)
        if key:
            return key
    if vault_get is not None:
        stored = vault_get("openrouter_api_key")
        if stored:
            return str(stored)
    return None


@dataclass(frozen=True)
class DecisionResult:
    answers: dict[str, Any]
    model: str
    usage: dict[str, Any]
    latency_s: float


class DecisionClient:
    """Minimal async client for `POST /api/alpha/decisions`."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        timeout: float = 60.0,
        retries: int = 2,
    ):
        self.api_key = api_key
        self.requested_model = model
        self.model = _MODEL_FALLBACKS.get(model, model)
        self.timeout = timeout
        self.retries = retries
        self.calls = 0
        self.questions = 0
        self.usage: dict[str, float] = {
            "calls": 0,
            "questions": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost": 0.0,
            "max_input_tokens": 0,
        }

    async def decide(
        self,
        *,
        state: Any,
        questions: dict[str, dict[str, Any]],
    ) -> DecisionResult:
        self.calls += 1
        self.questions += len(questions)
        if not self.api_key:
            raise DecisionError(
                "clé OpenRouter absente : configure OPENROUTER_API_KEY ou "
                "`mnemosyne vault set openrouter_api_key <clé>`."
            )
        payload = {
            "model": self.model,
            "state": state,
            "questions": questions,
        }
        last_error: str | None = None
        started = time.monotonic()
        attempt = 0
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            while True:
                try:
                    response = await client.post(
                        DECISIONS_URL,
                        headers={
                            "Authorization": f"Bearer {self.api_key}",
                            "Content-Type": "application/json",
                            "User-Agent": (
                                "mnemosyne-agent/0.1 "
                                "(+https://github.com/Antonio-Faure/mnemosyne)"
                            ),
                        },
                        json=payload,
                    )
                except httpx.HTTPError as exc:
                    last_error = str(exc) or type(exc).__name__
                    if attempt < self.retries:
                        await asyncio.sleep(0.8 * (2**attempt))
                        attempt += 1
                        continue
                    raise DecisionError(
                        f"juge de décision injoignable : {last_error}"
                    ) from exc

                if response.status_code == 429:
                    paid = _paid_fallback_model(str(payload["model"]))
                    if paid:
                        log.warning(
                            "decision HTTP 429 on free model %s; switching to paid "
                            "model %s",
                            payload["model"],
                            paid,
                        )
                        # Do not mark the fallback sticky until it actually works:
                        # a nonexistent paid slug must not poison later clients.
                        self.model = paid
                        payload["model"] = paid
                        continue

                if response.status_code in RETRY_STATUS and attempt < self.retries:
                    retry_after = response.headers.get("retry-after")
                    try:
                        delay = float(retry_after) if retry_after else 0.8 * (2**attempt)
                    except (TypeError, ValueError):
                        delay = 0.8 * (2**attempt)
                    log.warning(
                        "decision HTTP %s on %s; retry in %.1fs",
                        response.status_code,
                        payload["model"],
                        delay,
                    )
                    await asyncio.sleep(delay)
                    attempt += 1
                    continue
                if response.status_code >= 400:
                    detail = _error_detail(response)
                    if self.model != self.requested_model:
                        # The paid fallback failed (e.g. 404 no endpoint): drop
                        # the learned fallback and retry the requested model.
                        _MODEL_FALLBACKS.pop(self.requested_model, None)
                        self.model = self.requested_model
                        payload["model"] = self.model
                        if attempt < self.retries:
                            attempt += 1
                            await asyncio.sleep(0.8 * (2 ** (attempt - 1)))
                            continue
                    raise DecisionError(
                        f"juge de décision HTTP {response.status_code} : {detail}"
                    )
                try:
                    data = response.json()
                except ValueError as exc:
                    raise DecisionError(
                        "juge de décision : réponse JSON invalide"
                    ) from exc
                if data.get("error"):
                    raise DecisionError(
                        f"juge de décision : {data['error']}"
                    )
                answers = data.get("answers")
                if not isinstance(answers, dict):
                    raise DecisionError(
                        "juge de décision : réponse sans `answers`"
                    )
                usage = dict(data.get("usage") or {})
                self.usage["calls"] += 1
                self.usage["questions"] += len(questions)
                self.usage["input_tokens"] += int(usage.get("input_tokens") or 0)
                self.usage["output_tokens"] += int(usage.get("output_tokens") or 0)
                self.usage["cost"] += float(usage.get("cost") or 0.0)
                self.usage["max_input_tokens"] = max(
                    self.usage["max_input_tokens"],
                    int(usage.get("input_tokens") or 0),
                )
                if self.model != self.requested_model:
                    # Confirmed fallback only after a successful answer.
                    _MODEL_FALLBACKS[self.requested_model] = self.model
                elapsed = time.monotonic() - started
                log.info(
                    "decision %s: %d question(s), %.2fs, cost=%s",
                    data.get("model") or self.model,
                    len(questions),
                    elapsed,
                    usage.get("cost"),
                )
                return DecisionResult(
                    answers=answers,
                    model=str(data.get("model") or self.model),
                    usage=usage,
                    latency_s=elapsed,
                )
        raise DecisionError(f"juge de décision : {last_error or 'échec inconnu'}")


def _error_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                return str(error.get("message") or error)[:300]
            if error:
                return str(error)[:300]
    except ValueError:
        pass
    return (response.text or "")[:300]
