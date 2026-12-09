"""Synthetic HTTP contract and SDK source fixtures."""

def dto(*fields):
    return {
        "fields": [
            {"name": n, "shape": s, "serde": (sd or {})} for n, s, sd in fields
        ]
    }


CONTRACT = {
    "dtos": {
        # `query` is accepted as `cue` too — an SDK spelling either one is right.
        "RecallBody": dto(
            ("query", "string", {"alias": "cue"}),
            ("max_results", "opt(int)", {"default": True}),
            ("scope", "opt(string)", {"default": True}),
        ),
        "RecallResponseDto": dto(
            ("answer_kind", "string", None),
            ("trace", "opt(string)", {"skip_serializing_if": "Option::is_none"}),
        ),
        # `type` on the wire, `widget_type` in Rust — the ListRelationsQuery shape.
        "ListWidgetsQuery": dto(
            ("widget_type", "string", {"rename": "type", "default": True}),
            ("limit", "opt(int)", None),
        ),
        "ListWidgetsResponseDto": dto(
            ("widgets", "list(WidgetDto)", None),
            ("next_cursor", "opt(string)", {"skip_serializing_if": "Option::is_none"}),
        ),
        "WidgetDto": dto(("widget_id", "string", None)),
        # `from` is a Python keyword; `count` is the planted shape disagreement.
        "ThingDto": dto(("from", "string", None), ("count", "int", None)),
        # Nothing but a flattened CreateThingBody — no `thing` key on the wire.
        "SupersedeThingBody": dto(("thing", "CreateThingBody", {"flatten": True})),
        "CreateThingBody": dto(("label", "string", None)),
    },
    "enums": {},
    "routes": [
        {
            "handler": "memory::recall",
            "method": "POST",
            "path": "/v1/recall",
            "plane": "tenant",
            "query": None,
            "request_body": "RecallBody",
            "response": "RecallResponseDto",
        },
        {
            "handler": "widget::list",
            "method": "GET",
            "path": "/v1/widgets",
            "plane": "tenant",
            "query": "ListWidgetsQuery",
            "request_body": None,
            "response": "ListWidgetsResponseDto",
        },
        {
            "handler": "thing::get",
            "method": "GET",
            "path": "/v1/things/{id}",
            "plane": "tenant",
            "query": None,
            "request_body": None,
            "response": "ThingDto",
        },
        {
            "handler": "thing::supersede",
            "method": "POST",
            "path": "/v1/things/{id}/supersede",
            "plane": "tenant",
            "query": None,
            "request_body": "SupersedeThingBody",
            "response": "ThingDto",
        },
    ],
    "unparsed": [],
}


# --------------------------------------------------------------------------
# the fake SDKs
#
# Planted in all three, identically, so a finding that appears for one language
# and not the others is a parser bug rather than drift:
#   sdk-only  request  include_trace   — the flag the edge never declared
#   sdk-only  response latency_ms      — a field invented client-side
#   edge-only request  scope           — a filter no SDK caller can pass
#   shape     response count           — edge int, SDK string
#
# Planted as legitimate, and expected to stay silent:
#   the `cue` alias, the `type` rename, TypeScript camelCase, Python's `from_`,
#   a flattened request body, a `#[serde(skip)]` field, and a retry-policy type
#   no route signature mentions.
# --------------------------------------------------------------------------
RUST_TYPES = """
use serde::{Deserialize, Serialize};

#[derive(Serialize)]
pub struct RecallInput {
    pub query: String,
    pub max_results: Option<u32>,
    /// Client-side only: never serialized, so the edge cannot declare it.
    #[serde(skip)]
    pub local_only: bool,
    pub include_trace: Option<bool>,
}

#[derive(Deserialize)]
pub struct RecallResult {
    pub answer_kind: String,
    pub trace: Option<String>,
    pub latency_ms: u64,
}

#[derive(Serialize)]
pub struct ListWidgetsQuery {
    #[serde(rename = "type")]
    pub widget_type: String,
    pub limit: Option<u32>,
}

#[derive(Deserialize)]
pub struct ListWidgetsResult {
    pub widgets: Vec<Widget>,
    pub next_cursor: Option<String>,
}

#[derive(Deserialize)]
pub struct Widget {
    pub widget_id: String,
}

#[derive(Deserialize)]
pub struct Thing {
    pub from: String,
    pub count: String,
}

#[derive(Serialize)]
pub struct SupersedeThingInput {
    pub label: String,
}

/// Never named by a route method, so never compared.
pub struct HttpRetryPolicy {
    pub max_attempts: u32,
    pub base_url: String,
}
"""

RUST_CLIENT = """
impl BrainHttpClient {
    /// Recall. Supersedes the old POST "/v1/recall-v0" endpoint.
    pub async fn recall(&self, input: &RecallInput) -> Result<RecallResult, BrainHttpError> {
        self.send(reqwest::Method::POST, "/v1/recall", Some(input), true).await
    }

    pub async fn list_widgets(&self, query: &ListWidgetsQuery) -> Result<ListWidgetsResult, BrainHttpError> {
        // Was POST "/v1/widgets/bulk" before the split.
        let base = "https://api.example.invalid"; self.send(reqwest::Method::GET, "/v1/widgets", None::<&()>, true).await
    }

    pub async fn get_thing(&self, thing_id: &str) -> Result<Thing, BrainHttpError> {
        self.send(reqwest::Method::GET, &format!("/v1/things/{}", thing_id), None::<&()>, true).await
    }

    pub async fn supersede_thing(
        &self,
        thing_id: &str,
        input: &SupersedeThingInput,
    ) -> Result<Thing, BrainHttpError> {
        self.send(reqwest::Method::POST, &format!("/v1/things/{}/supersede", thing_id), Some(input), false).await
    }
}
"""

TS_TYPES = """
export interface RecallInput {
  query: string;
  maxResults?: number;
  includeTrace?: boolean;
}
export interface RecallResult {
  answerKind: string;
  trace?: string;
  latencyMs: number;
}
export interface ListWidgetsQuery {
  /** `>= 1` — `0` is not a type and is rejected (`422`). */
  type: string;
  limit?: number;
}
export interface ListWidgetsResult {
  widgets: Widget[];
  nextCursor?: string;
}
export interface Widget {
  widgetId: string;
}
export interface Thing {
  from: string;
  count: string;
}
export interface SupersedeThingInput {
  label: string;
}
/** Never named by a route method, so never compared. */
export interface HttpRetryPolicy {
  maxAttempts: number;
  baseUrl: string;
}
"""

TS_CLIENT = """
export class BrainHttpClient {
  recall(input: RecallInput): Promise<RecallResult> {
    return this.request("POST", "/v1/recall", input);
  }

  listWidgets(query?: ListWidgetsQuery): Promise<ListWidgetsResult> {
    // Was POST "/v1/widgets/bulk" before the split.
    return this.request("GET", "/v1/widgets", undefined, query);
  }

  getThing(thingId: string): Promise<Thing> {
    return this.request("GET", `/v1/things/${thingId}`);
  }

  supersedeThing(thingId: string, input: SupersedeThingInput = {}): Promise<Thing> {
    return this.request("POST", `/v1/things/${thingId}/supersede`, input);
  }
}
"""

PY_TYPES = '''
from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class RecallResult:
    answer_kind: str
    trace: Optional[str] = None
    latency_ms: int = 0


@dataclass
class Widget:
    widget_id: str


@dataclass
class ListWidgetsResult:
    widgets: list[Widget]
    next_cursor: Optional[str] = None


@dataclass
class Thing:
    from_: str
    count: str


@dataclass
class HttpRetryPolicy:
    """Never named by a route method, so never compared."""

    max_attempts: int = 3
    base_url: str = ""
'''

PY_CLIENT = '''
from typing import Any, Mapping, Optional


def _compact(d):
    return {k: v for k, v in d.items() if v is not None}


class BrainHttpClient:
    def _request(self, method, path, body=None, query=None, idempotent=False):
        headers = {"authorization": self._api_key, "accept": "application/json"}
        return self._send(method, path, body, query, headers)

    def _thing_body(self, label):
        return _compact({"label": label})

    def recall(
        self,
        query: str,
        max_results: Optional[int] = None,
        include_trace: Optional[bool] = None,
    ) -> RecallResult:
        """Recall memories for a cue.

        Supersedes the old POST /v1/recall-v0 endpoint.
        """
        body = _compact(
            {"query": query, "max_results": max_results, "include_trace": include_trace}
        )
        return RecallResult.from_dict(self._request("POST", "/v1/recall", body, idempotent=True))

    def list_widgets(
        self,
        widget_type: str,
        limit: Optional[int] = None,
    ) -> ListWidgetsResult:
        """Widgets of a type."""
        query = _compact({"type": widget_type, "limit": limit})
        return ListWidgetsResult.from_dict(
            self._request("GET", "/v1/widgets", query=query, idempotent=True)
        )

    def get_thing(self, thing_id: str) -> Thing:
        """One thing by id."""
        return Thing.from_dict(self._request("GET", f"/v1/things/{thing_id}", idempotent=True))

    def supersede_thing(self, thing_id: str, label: str) -> Thing:
        """Replace a thing."""
        return Thing.from_dict(
            self._request(
                "POST",
                f"/v1/things/{thing_id}/supersede",
                self._thing_body(label),
            )
        )
'''
