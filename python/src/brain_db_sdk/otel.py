"""Read the active span when OpenTelemetry is installed."""

from dataclasses import dataclass
from importlib import import_module


@dataclass(frozen=True)
class TraceContext:
    """W3C trace context for one logical call."""

    traceparent: str
    tracestate: str | None = None


def current_context() -> TraceContext | None:
    """Read the current valid span context when available."""
    try:
        get_current_span = import_module("opentelemetry.trace").get_current_span
    except ModuleNotFoundError as exc:
        if exc.name not in ("opentelemetry", "opentelemetry.trace"):
            raise
        return None

    span = get_current_span().get_span_context()
    if not span.is_valid:
        return None
    return TraceContext(
        f"00-{span.trace_id:032x}-{span.span_id:016x}-{int(span.trace_flags) & 255:02x}",
        span.trace_state.to_header() or None,
    )
