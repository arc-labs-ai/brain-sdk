import type { TraceContext } from "./wire/envelope.js";

// Tracing stays optional in runtimes that do not install the OpenTelemetry API.
const otel = await import("@opentelemetry/api").catch((error: unknown) => {
  if (
    error instanceof Error &&
    "code" in error &&
    (error.code === "ERR_MODULE_NOT_FOUND" || error.code === "MODULE_NOT_FOUND")
  ) {
    return undefined;
  }
  if (error instanceof TypeError && /module specifier|module name/.test(error.message)) {
    return undefined;
  }
  throw error;
});

export function currentContext(): TraceContext | undefined {
  const span = otel?.trace.getActiveSpan()?.spanContext();
  if (
    !span ||
    !/^[0-9a-f]{32}$/.test(span.traceId) ||
    /^0+$/.test(span.traceId) ||
    !/^[0-9a-f]{16}$/.test(span.spanId) ||
    /^0+$/.test(span.spanId)
  )
    return undefined;
  const traceparent = `00-${span.traceId}-${span.spanId}-${(span.traceFlags & 255).toString(16).padStart(2, "0")}`;
  const tracestate = span.traceState?.serialize();
  return tracestate ? { traceparent, tracestate } : { traceparent };
}
