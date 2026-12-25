"""Evaluation token endpoint with feature flag and per-IP rate limiting."""
from __future__ import annotations

import math
import threading
import time
import uuid
from collections import deque

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.security import create_api_token
from app.config import Settings, get_settings
from app.db.session import get_db
from app.errors import AppError
from app.models.identity import User, UserAllergen, UserProfile
from app.profile.schemas import ProfileUpsertRequest

EVAL_CLIENT_KIND = "eval"
EVAL_RATE_LIMIT_MAX_REQUESTS = 120
EVAL_RATE_LIMIT_WINDOW_SECONDS = 60.0

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalTokenResponse(BaseModel):
    token: str


class InMemoryRateLimiter:
    """Sliding-window per-client-IP rate limiter held in process memory.

    Limitation: in-memory state is local to a single worker process. Across
    multiple instances or workers each process enforces its own window (so
    effective throughput scales with worker count) and limits reset on restart.
    Use a shared store such as Redis if deploying multiple instances.
    """

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check(self, key: str) -> int | None:
        """Record a hit for key; return retry-after seconds if rate-limited."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = math.ceil(self.window_seconds - (now - bucket[0]))
                return max(retry_after, 1)

            bucket.append(now)

            # Drop empty buckets opportunistically to keep memory bounded.
            if len(self._buckets) > 1024:
                stale = [k for k, v in self._buckets.items() if not v or v[-1] <= cutoff]
                for stale_key in stale:
                    del self._buckets[stale_key]

            return None

    def reset(self) -> None:
        """Clear all recorded request timestamps."""
        with self._lock:
            self._buckets.clear()


eval_rate_limiter = InMemoryRateLimiter(
    max_requests=EVAL_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=EVAL_RATE_LIMIT_WINDOW_SECONDS,
)


def _require_eval_enabled(settings: Settings = Depends(get_settings)) -> None:
    if not settings.eval_token_enabled:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="not_found",
            message="Not found",
        )


def _enforce_rate_limit(request: Request) -> None:
    client_ip = request.client.host if request.client else "unknown"
    retry_after = eval_rate_limiter.check(client_ip)
    if retry_after is not None:
        raise AppError(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code="rate_limited",
            message="Too many eval token requests",
            details={
                "limit": eval_rate_limiter.max_requests,
                "window_seconds": int(eval_rate_limiter.window_seconds),
            },
            headers={"Retry-After": str(retry_after)},
        )


@router.post(
    "/token",
    response_model=EvalTokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(_require_eval_enabled), Depends(_enforce_rate_limit)],
)
def create_eval_token(
    payload: ProfileUpsertRequest,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    """Create a fresh eval user with the requested profile and return a bearer token."""
    budget_paise = payload.budget * 100 if payload.budget is not None else None
    try:
        user = User(
            id=uuid.uuid4(),
            email=None,
            password_hash=None,
            is_eval=True,
        )
        db.add(user)
        db.flush()

        db.add(
            UserProfile(
                user_id=user.id,
                diet=payload.diet,
                budget_paise=budget_paise,
                city=payload.city,
            )
        )
        for code in payload.allergens:
            db.add(UserAllergen(user_id=user.id, allergen=code))

        raw_token, _ = create_api_token(
            db,
            user_id=user.id,
            client_kind=EVAL_CLIENT_KIND,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return EvalTokenResponse(token=raw_token)
