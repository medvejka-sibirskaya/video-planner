"""Bounded retries and safe diagnostic messages."""
import logging
import time
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TypeVar

from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

T = TypeVar("T")
LOGGER = logging.getLogger("video_planner")


class Failure(Exception):
    def __init__(self, step: str, reason: str, code: str = "invalid") -> None:
        super().__init__(reason)
        self.step = step
        self.reason = reason
        self.code = code


class Temporary(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def configure_logs(path: Path | None, console: bool = True) -> None:
    if LOGGER.handlers:
        return
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fmt.converter = time.gmtime
    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        LOGGER.addHandler(stream)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(fmt)
        LOGGER.addHandler(handler)


def run_stage(
    step: str,
    run_id: str,
    operation: Callable[[], T],
    *,
    sleeper: Callable[[float], None] = time.sleep,
) -> T:
    def before(state: RetryCallState) -> None:
        LOGGER.info("run=%s step=%s attempt=%s", run_id, step, state.attempt_number)

    def backoff(state: RetryCallState) -> None:
        error = state.outcome.exception() if state.outcome else None
        reason = error.reason if isinstance(error, Temporary) else "temporary"
        LOGGER.warning(
            "run=%s step=%s retry=%s reason=%s",
            run_id, step, state.attempt_number, reason,
        )

    try:
        result = Retrying(
            stop=stop_after_attempt(4),
            wait=wait_exponential_jitter(initial=1, max=6, jitter=0.5),
            retry=retry_if_exception_type(Temporary),
            sleep=sleeper,
            before=before,
            before_sleep=backoff,
            reraise=True,
        )(operation)
    except Temporary as exc:
        LOGGER.error("run=%s step=%s exhausted reason=%s", run_id, step, exc.reason)
        raise Failure(step, f"{exc.reason} Три повтора исчерпаны.", "exhausted") from None
    except Failure as exc:
        LOGGER.error("run=%s step=%s code=%s", run_id, step, exc.code)
        raise
    LOGGER.info("run=%s step=%s outcome=ok", run_id, step)
    return result
