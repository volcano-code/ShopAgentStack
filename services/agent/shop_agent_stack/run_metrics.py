"""Add a safe, optional execution summary to existing events (no new DB columns)."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
import re


@dataclass
class RunMetrics:
    run_id: str
    started: float
    flash: bool
    trace_id: str | None
    first_text_ms: int | None = None
    queue_ms: float | None = None
    elapsed: dict = field(default_factory=dict)
    retrieval_fallbacks: int = 0


_active = ContextVar("run_metrics", default=None)


@contextmanager
def measure(run, config, trace_id=None, *, queue_ms=None):
    flash = (run.get("provider") == "deepseek" and (config or {}).get("model") == "deepseek-flash"
             and (config or {}).get("url", "").rstrip("/") == "https://api.deepseek.com")
    safe_trace = trace_id if isinstance(trace_id, str) and re.fullmatch("[0-9a-f]{32}", trace_id) else None
    token = _active.set(RunMetrics(run.get("id"), monotonic(), flash, safe_trace, queue_ms=queue_ms))
    try:
        yield
    finally:
        _active.reset(token)


STAGES = ("tool", "model", "planning", "retrieval")


@contextmanager
def stage(name):
    """Accumulate work, even on failure. Concurrent or nested spans may overlap."""
    if name not in STAGES:
        raise ValueError("unregistered stage")
    current = _active.get()
    if current is None:
        yield
        return
    start = monotonic()
    try:
        yield
    finally:
        current.elapsed[name] = current.elapsed.get(name, 0) + (monotonic() - start) * 1000


def record_retrieval(response):
    current = _active.get()
    details = response.get("retrieval") if isinstance(response, dict) else None
    if current and isinstance(details, dict) and details.get("degraded") is True:
        current.retrieval_fallbacks += 1


def annotate(run_id, kind, data):
    metrics = _active.get()
    if not metrics or run_id != metrics.run_id:
        return data
    elapsed = round((monotonic() - metrics.started) * 1000)
    if kind in ("assistant", "assistant_delta") and data.get("text") and metrics.first_text_ms is None:
        metrics.first_text_ms = elapsed
    if kind == "usage" and metrics.flash and data.get("usage_known"):
        # Peak uncached input/output, CNY per million. Reference only, never used as a billing cap.
        total, output = data.get("reported_tokens"), data.get("completion_tokens")
        if type(total) is int and type(output) is int and 0 <= output <= total:
            return {**data, "reference_cost_micros_cny": (total-output)*2 + output*8,
                    "price_basis": "flash-peak-uncached-20261212"}
    if kind == "state" and data.get("status") in ("COMPLETED", "WAITING_CONFIRMATION", "FAILED", "STOPPED"):
        ops = {k: round(metrics.elapsed.get(k, 0), 3) for k in STAGES}
        return {**data, "run_ms": elapsed, "ops": dict(ops, queue=metrics.queue_ms), "first_text_ms": metrics.first_text_ms,
                **({"retrieval_fallbacks": metrics.retrieval_fallbacks} if metrics.retrieval_fallbacks else {}),
                **({"trace_id": metrics.trace_id} if metrics.trace_id else {})}
    return data


# A private observer for the single-host load driver. The state event itself
# cannot include its commit time, which is known only after COMMIT returns.
_commits = ContextVar("shop_commit_observer", default=None)


@contextmanager
def capture_commits():
    receipts = {}
    token = _commits.set(receipts)
    try:
        yield receipts
    finally:
        _commits.reset(token)


def current_run_id():
    active = _active.get()
    return active.run_id if active else None


@contextmanager
def record_commit(rid):
    receipts = _commits.get()
    if receipts is None:
        yield
        return
    start = monotonic()
    yield
    receipts[rid] = (start, monotonic())
