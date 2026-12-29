from __future__ import annotations

import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from sdk_tools.http_contract.bindings import py_bindings, rust_bindings, ts_bindings

from .fixtures import CONTRACT, RUST_CLIENT, TS_CLIENT
from .support import build_drift_free_tree, findings, run_gate

RUST_HELPERS = """
impl BrainHttpClient {
    async fn send<B, R>(
        &self,
        method: reqwest::Method,
        path: &str,
        body: Option<&B>,
        idempotent: bool,
    ) -> Result<R, BrainHttpError> {
        self.send_with_query::<B, (), R>(method, path, None, body, idempotent).await
    }

    async fn send_with_query<B, Q, R>(
        &self,
        method: reqwest::Method,
        path: &str,
        query: Option<&Q>,
        body: Option<&B>,
        idempotent: bool,
    ) -> Result<R, BrainHttpError> {
        todo!()
    }
}
"""

TS_HELPERS = """
export class Transport {
  private request<T>(method: Method, path: string, body?: unknown, query?: unknown): Promise<T> {
    return fetch(path) as Promise<T>;
  }

  private requestWithRetry<T>(
    method: Method,
    path: string,
    request: RequestShape,
    options: RequestOptions | undefined,
  ): Promise<T> {
    return fetch(path) as Promise<T>;
  }
}
"""


def _bodies(bindings: dict) -> dict[str, str | None]:
    return {b["method"]: b["body"] for rows in bindings.values() for b in rows}


class TestBodyDetection(unittest.TestCase):
    def test_rust_reads_the_body_position_from_the_helper_signature(self):
        client = RUST_HELPERS + textwrap.dedent("""
            impl BrainHttpClient {
                pub async fn erase(&self) -> Result<Erased, BrainHttpError> {
                    self.send::<(), _>(reqwest::Method::DELETE, "/v1/a", None, true).await
                }

                pub async fn erase_with(&self, input: &EraseInput) -> Result<Erased, BrainHttpError> {
                    self.send(reqwest::Method::DELETE, "/v1/b", Some(input), true).await
                }

                pub async fn list(&self, query: &ListQuery) -> Result<Listed, BrainHttpError> {
                    self.send_with_query::<(), _, _>(
                        reqwest::Method::GET,
                        "/v1/c",
                        Some(query),
                        None,
                        true,
                    )
                    .await
                }

                pub async fn create(&self, input: Option<&CreateInput>) -> Result<Created, BrainHttpError> {
                    self.send(reqwest::Method::POST, "/v1/d", input, true).await
                }
            }
        """).replace("\n            ", "\n")
        self.assertEqual(
            {"erase": "never", "erase_with": "always", "list": "never", "create": "maybe"},
            _bodies(rust_bindings(client, {})),
        )

    def test_typescript_reads_the_body_key_of_a_request_shape(self):
        client = TS_HELPERS + textwrap.dedent("""
            export class BrainHttpClient {
              erase(options?: RequestOptions): Promise<Erased> {
                return this.requestWithRetry("DELETE", "/v1/a", {}, options);
              }

              list(query?: ListQuery): Promise<Listed> {
                return this.requestWithRetry("GET", "/v1/b", { query }, undefined);
              }

              create(input?: CreateInput): Promise<Created> {
                return this.requestWithRetry("POST", "/v1/c", { body: input ?? {} }, undefined);
              }

              createMaybe(input?: CreateInput): Promise<Created> {
                return this.requestWithRetry("POST", "/v1/d", { body: input }, undefined);
              }

              forward(request: RequestShape): Promise<Created> {
                return this.requestWithRetry("POST", "/v1/e", { ...request }, undefined);
              }

              legacy(input: CreateInput): Promise<Created> {
                return this.request("POST", "/v1/f", input);
              }

              legacyGet(): Promise<Created> {
                return this.request("GET", "/v1/g");
              }
            }
        """)
        self.assertEqual(
            {
                "erase": "never",
                "list": "never",
                "create": "always",
                "createMaybe": "maybe",
                "forward": "maybe",
                "legacy": "maybe",
                "legacyGet": "never",
            },
            _bodies(ts_bindings(client, {})),
        )

    def test_python_reads_the_body_argument_or_its_default(self):
        client = textwrap.dedent('''
            class BrainHttpClient:
                def _request(self, method, path, body=None, idempotent=False, query=None):
                    return {}

                def erase(self):
                    return self._request("DELETE", "/v1/a", idempotent=True)

                def erase_none(self):
                    return self._request("DELETE", "/v1/b", None, True)

                def create(self, metadata=None):
                    return self._request("POST", "/v1/c", {"metadata": metadata})

                def create_maybe(self, metadata=None):
                    return self._request(
                        "POST", "/v1/d", body={"metadata": metadata} if metadata else None
                    )

                def listing(self, limit=None):
                    return self._request("GET", "/v1/e", query={"limit": limit})
        ''')
        self.assertEqual(
            {
                "erase": "never",
                "erase_none": "never",
                "create": "always",
                "create_maybe": "maybe",
                "listing": "never",
            },
            _bodies(py_bindings(client)),
        )


def _gate(modes: dict[str, str], rust: str, py: str, ts: str) -> tuple[int, str]:
    contract = json.loads(json.dumps(CONTRACT))
    contract["dtos"]["RecallBody"]["fields"] = [
        f for f in contract["dtos"]["RecallBody"]["fields"] if f["name"] != "scope"
    ]
    for route in contract["routes"]:
        route["request_body_mode"] = modes.get(
            f"{route['method']} {route['path']}",
            "required" if route["request_body"] else "ignored",
        )
    with tempfile.TemporaryDirectory() as tmp:
        root = build_drift_free_tree(Path(tmp))
        (root / "contract/http-routes.json").write_text(json.dumps(contract))
        drift_free_py = (root / "python/src/brain_db_sdk/http/client.py").read_text()
        files = {
            "rust/src/http/client.rs": RUST_HELPERS + rust,
            "typescript/src/http/client.ts": TS_HELPERS + ts,
            "python/src/brain_db_sdk/http/client.py": py(drift_free_py),
        }
        for rel, text in files.items():
            (root / rel).write_text(text)
        return run_gate(root)


class TestBodyModeGate(unittest.TestCase):
    LANGS = ("rust", "python", "typescript")

    def test_clients_honouring_every_mode_pass(self):
        code, out = _gate(
            {"GET /v1/things/{id}": "refused", "POST /v1/things/{id}/supersede": "optional"},
            RUST_CLIENT,
            lambda text: text,
            TS_CLIENT,
        )
        self.assertEqual(0, code, out)

    def test_a_body_sent_to_a_refused_route_fails_every_sdk_that_sends_one(self):
        code, out = _gate(
            {"GET /v1/things/{id}": "refused"},
            RUST_CLIENT.replace(
                '&format!("/v1/things/{}", thing_id), None::<&()>',
                '&format!("/v1/things/{}", thing_id), Some(&())',
            ),
            lambda text: text.replace(
                'f"/v1/things/{thing_id}", idempotent=True',
                'f"/v1/things/{thing_id}", {}, idempotent=True',
            ),
            TS_CLIENT.replace(
                "this.request(\"GET\", `/v1/things/${thingId}`)",
                "this.request(\"GET\", `/v1/things/${thingId}`, {})",
            ),
        )
        self.assertEqual(1, code, out)
        methods = {"rust": "get_thing", "python": "get_thing", "typescript": "getThing"}
        for lang in self.LANGS:
            self.assertIn(
                (lang, "body", "GET /v1/things/{id}", "request",
                 f"{methods[lang]} sends a body; the edge refuses one"),
                findings(out),
                out,
            )

    def test_a_required_body_never_sent_fails(self):
        code, out = _gate(
            {},
            RUST_CLIENT.replace(
                '"/v1/recall", Some(input), true',
                '"/v1/recall", None::<&RecallInput>, true',
            ),
            lambda text: text,
            TS_CLIENT,
        )
        self.assertEqual(1, code, out)
        self.assertIn(
            ("rust", "body", "POST /v1/recall", "request",
             "recall sends no body; the edge requires one"),
            findings(out),
            out,
        )
        self.assertFalse({f for f in findings(out) if f[0] != "rust"}, out)

    def test_a_refused_route_the_gate_cannot_read_is_advisory(self):
        code, out = _gate(
            {"GET /v1/things/{id}": "refused"},
            RUST_CLIENT.replace(
                'self.send(reqwest::Method::GET, &format!("/v1/things/{}", thing_id)',
                'self.raw(reqwest::Method::GET, &format!("/v1/things/{}", thing_id)',
            ),
            lambda text: text,
            TS_CLIENT,
        )
        self.assertEqual(0, code, out)
        self.assertIn("so its body is not held to `refused`", out)


if __name__ == "__main__":
    unittest.main()
