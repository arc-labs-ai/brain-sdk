#![allow(unreachable_pub)]

use crate::TraceContext;

#[cfg(feature = "otel")]
pub fn current_context() -> Option<TraceContext> {
    use opentelemetry::trace::TraceContextExt;

    let context = opentelemetry::Context::current();
    let span = context.span();
    let span = span.span_context();
    if !span.is_valid() {
        return None;
    }
    let flags = span.trace_flags().to_u8();
    let traceparent = format!("00-{}-{}-{flags:02x}", span.trace_id(), span.span_id());
    let state = span.trace_state().header();
    Some(TraceContext {
        traceparent: traceparent
            .into_bytes()
            .try_into()
            .expect("fixed W3C parent length"),
        tracestate: (!state.is_empty()).then_some(state),
    })
}

#[cfg(not(feature = "otel"))]
pub const fn current_context() -> Option<TraceContext> {
    None
}
