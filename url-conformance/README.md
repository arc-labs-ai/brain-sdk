# Connection-URL conformance corpus

`corpus.json` is the shared oracle for the Brain connection-URL parser in all
three SDKs. If the Rust, Python and TypeScript parsers all pass it, they agree
on what a URL means — which is the only way three independent
re-implementations stay honest.

## This corpus is hand-authored, and that is deliberate

`../conformance/` and `../contract/` are **vendored**: generated upstream from
Brain's `brain-protocol/src` and brain-edge's `src/`, refreshed only by
`tools/check_protocol.sh --refresh`, with `SOURCE.txt` naming the commit. Do not
confuse this directory with those.

A connection URL has **no upstream generator, because the server never sees
one**. It is parsed entirely client-side into a host, a port, a transport mode
and a credential; the AUTH frame carries the credential alone. So this is the
first SDK-native contract in the repo, it has no commit to cite, and it is
maintained here by hand.

## Shape

- `rules` — the constants every parser must share (schemes, default ports,
  accepted `sslmode` values, the loopback set, the accepted parameter list,
  and the canonicalisation `display` performs).
- `valid[]` — `url` plus the exact parse `expect`ed, including the **redacted**
  `display` rendering. A parser that leaks the credential in `display` fails here.
- `refuse[]` — `url`, a stable machine-readable `code`, and a substring the
  message must contain. Asserting the code (not merely that parsing failed)
  is what stops three parsers from agreeing to reject for three different reasons.

## Rules worth knowing before editing

- **`sslmode=disable` is legal only for a loopback host** (`localhost`,
  `127.0.0.0/8`, `::1`). This is what makes verified TLS the default by
  construction rather than by convention.
- **A space never appears in a URL.** A space is created only by SPACE_CREATE,
  and a read or write in a space that was never created is refused with
  "space not found", so a space in a connection string would be a second,
  unchecked way to name one. Spaces are named per request. `/ns/space` and
  `?space=` are both hard refusals that say so.
- **Unknown and duplicated parameters are refused**, never ignored.
- The credential is never percent-decoded: base64url is a subset of userinfo,
  so a `%` in a credential means someone mangled it.

## Two recorded judgement calls

**A colon in the single path segment is `space_in_path`, not `invalid_namespace`.**
`brain://KEY@host/acme:u1` is ill-formed either way, and both codes are
defensible. It reports `space_in_path` because that names the mistake the author
actually made — they tried to select a space — and the message then tells them
spaces are chosen per request. `invalid_namespace` would be technically true and
practically useless.

**The debug rendering is not pinned to one string.** Rust's `Debug`, Python's
`repr` and a JavaScript `toString` have genuinely different conventions, so
forcing a single spelling would buy churn rather than agreement. The requirement
is a property instead: no rendering of a parsed URL may contain `secret_canary`.
The redacted form shows the `brain_` prefix and no secret characters at all
(`brain_…`): a connection URL is built to be logged, so even a few characters of
the bearer secret would land in log aggregators. The canary is the first four
secret characters of the corpus credential, so any rendering that leaks even the
start of the secret will contain it. Each language asserts that property in its
own idiom.
