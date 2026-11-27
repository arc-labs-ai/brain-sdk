import type { ClientConfig } from "./client.js";
import { BrainHttpClient, type BrainHttpClientOptions } from "./http/client.js";
import { BrainUrlError } from "./errors.js";

export type BrainUrlEndpoint = "wire" | "http";
export type BrainUrlSslMode = "verify-full" | "require" | "disable";

export interface BrainUrlParts {
  readonly host: string;
  readonly port: number;
  readonly endpoint: BrainUrlEndpoint;
  readonly config: ClientConfig;
}

export interface BrainUrl {
  readonly endpoint: BrainUrlEndpoint;
  readonly host: string;
  readonly port: number;
  readonly namespace: string | null;
  readonly sslmode: BrainUrlSslMode;
  readonly connectTimeoutMs: number | null;
  readonly requestTimeoutMs: number | null;
  readonly toParts: () => BrainUrlParts;
  readonly toHttpOptions: () => BrainHttpClientOptions;
  readonly toString: () => string;
}

const CREDENTIAL_PREFIX = "brain_";
const MIN_SECRET_CHARS = 20;

function refuse(code: string, message: string): never {
  throw new BrainUrlError(code, message);
}

function unsupportedScheme(message: string): never {
  return refuse("unsupported_scheme", message);
}

function parsePort(raw: string | undefined): number | undefined {
  if (raw === undefined) return undefined;
  if (!/^\d+$/.test(raw)) refuse("invalid_port", "port must be numeric");
  const port = Number(raw);
  if (!Number.isSafeInteger(port) || port < 1 || port > 65535) {
    refuse("invalid_port", "port must be between 1 and 65535");
  }
  return port;
}

function isLoopback(host: string): boolean {
  if (host === "localhost" || host === "::1") return true;
  const octets = host.split(".");
  return (
    octets.length === 4 &&
    octets.every((octet) => /^\d+$/.test(octet) && Number(octet) >= 0 && Number(octet) <= 255) &&
    octets[0] === "127"
  );
}

function parseAuthority(raw: string): { credential: string; host: string; port?: number } {
  const at = raw.lastIndexOf("@");
  if (at < 0) refuse("missing_credential", "connection URL requires a credential");
  const credential = raw.slice(0, at);
  if (credential.includes(":")) {
    refuse("credential_two_slot", "Brain URLs have no username; use one credential");
  }
  if (credential.includes("%")) {
    refuse("credential_encoding", "credential must not use percent encoding");
  }
  if (!credential.startsWith(CREDENTIAL_PREFIX)) {
    refuse("credential_prefix", "credential must start with brain_");
  }
  const secret = credential.slice(CREDENTIAL_PREFIX.length);
  if (secret.length < MIN_SECRET_CHARS) {
    refuse("credential_too_short", "credential is truncated: secret is too short");
  }
  if (!/^[A-Za-z0-9._~-]+$/.test(secret)) {
    refuse("credential_encoding", "credential must not use percent or reserved encoding");
  }

  const authority = raw.slice(at + 1);
  if (authority.length === 0) refuse("missing_host", "connection URL requires a host");
  let host: string;
  let portRaw: string | undefined;
  if (authority.startsWith("[")) {
    const close = authority.indexOf("]");
    if (close < 0) refuse("missing_host", "connection URL requires a host");
    host = authority.slice(1, close).toLowerCase();
    const suffix = authority.slice(close + 1);
    if (suffix.length > 0) {
      if (!suffix.startsWith(":")) refuse("invalid_port", "port must be numeric");
      portRaw = suffix.slice(1);
    }
    if (!host?.includes(":")) refuse("missing_host", "connection URL requires a host");
  } else {
    const colon = authority.indexOf(":");
    if (colon >= 0) {
      host = authority.slice(0, colon).toLowerCase();
      portRaw = authority.slice(colon + 1);
      if (authority.slice(colon + 1).includes(":")) refuse("invalid_port", "port must be numeric");
    } else {
      host = authority.toLowerCase();
    }
    if (!host) refuse("missing_host", "connection URL requires a host");
    if (!/^[a-z0-9.-]+$/.test(host)) refuse("missing_host", "connection URL requires a valid host");
  }
  const port = parsePort(portRaw);
  return port === undefined ? { credential, host } : { credential, host, port };
}

function parseTimeout(name: string, value: string): number {
  if (!/^\d+$/.test(value)) refuse("invalid_timeout", `${name} must be a positive integer`);
  const timeout = Number(value);
  if (!Number.isSafeInteger(timeout) || timeout <= 0) {
    refuse("invalid_timeout", `${name} must be a positive integer`);
  }
  return timeout;
}

export function parseBrainUrl(value: string): BrainUrl {
  const schemeMatch = /^([^:/?#]+):\/\//.exec(value);
  if (schemeMatch === null) unsupportedScheme("Brain URL requires a brain or brain+https scheme");
  const scheme = schemeMatch[1]?.toLowerCase();
  if (scheme !== "brain" && scheme !== "brain+https") {
    unsupportedScheme("unsupported scheme; use brain or brain+https");
  }
  if (value.includes("#")) refuse("fragment_present", "connection URL must not contain a fragment");

  const rest = value.slice(schemeMatch[0].length);
  const authorityEnd = rest.search(/[/?]/);
  const authority = authorityEnd < 0 ? rest : rest.slice(0, authorityEnd);
  const { credential, host, port: explicitPort } = parseAuthority(authority);
  const suffix = authorityEnd < 0 ? "" : rest.slice(authorityEnd);
  const queryIndex = suffix.indexOf("?");
  const path = queryIndex < 0 ? suffix : suffix.slice(0, queryIndex);
  const query = queryIndex < 0 ? "" : suffix.slice(queryIndex + 1);
  let namespace: string | null = null;
  if (path !== "" && path !== "/") {
    if (!path.startsWith("/") || path.slice(1).includes("/")) {
      refuse("space_in_path", "spaces are selected per request, not in a connection URL");
    }
    namespace = path.slice(1);
    if (namespace.includes(":")) {
      refuse("space_in_path", "spaces are selected per request, not in a connection URL");
    }
    if (!/^[A-Za-z0-9_-]+$/.test(namespace)) {
      refuse("invalid_namespace", "namespace must contain only letters, digits, - or _");
    }
  }

  let sslmode: BrainUrlSslMode = "verify-full";
  let connectTimeoutMs: number | null = null;
  let requestTimeoutMs: number | null = null;
  const seen = new Set<string>();
  if (query !== "") {
    for (const parameter of query.split("&")) {
      const equals = parameter.indexOf("=");
      const name = equals < 0 ? parameter : parameter.slice(0, equals);
      const paramValue = equals < 0 ? "" : parameter.slice(equals + 1);
      if (seen.has(name)) refuse("duplicate_param", `duplicate parameter: ${name}`);
      seen.add(name);
      if (name === "space")
        refuse("space_param", "spaces are selected per request, not in a connection URL");
      if (name !== "sslmode" && name !== "connect_timeout_ms" && name !== "request_timeout_ms") {
        refuse("unknown_param", `unknown parameter ${name}; namespace belongs in the path`);
      }
      if (name === "sslmode") {
        if (paramValue !== "verify-full" && paramValue !== "require" && paramValue !== "disable") {
          refuse("sslmode_unsupported", "sslmode must be verify-full, require, or disable");
        }
        sslmode = paramValue;
      } else if (name === "connect_timeout_ms") {
        connectTimeoutMs = parseTimeout(name, paramValue);
      } else {
        requestTimeoutMs = parseTimeout(name, paramValue);
      }
    }
  }

  if (sslmode === "disable" && !isLoopback(host)) {
    refuse("plaintext_remote_host", "sslmode=disable is allowed only for a loopback host");
  }
  const endpoint: BrainUrlEndpoint = scheme === "brain" ? "wire" : "http";
  const port =
    explicitPort ??
    (sslmode === "disable" && endpoint === "http" ? 80 : endpoint === "wire" ? 18080 : 443);
  const redacted = `${CREDENTIAL_PREFIX}${credential.slice(CREDENTIAL_PREFIX.length, CREDENTIAL_PREFIX.length + 8)}…`;
  const renderedHost = host.includes(":") ? `[${host}]` : host;
  const params = [`sslmode=${sslmode}`];
  if (connectTimeoutMs !== null) params.push(`connect_timeout_ms=${connectTimeoutMs}`);
  if (requestTimeoutMs !== null) params.push(`request_timeout_ms=${requestTimeoutMs}`);
  const display = `${scheme}://${redacted}@${renderedHost}:${port}${namespace === null ? "" : `/${namespace}`}?${params.join("&")}`;
  const token = new TextEncoder().encode(credential);
  const tls = sslmode === "disable" ? undefined : { servername: host };
  const config: ClientConfig = {
    auth: { kind: "token", token: token.slice() },
    ...(tls === undefined ? {} : { tls }),
    ...(connectTimeoutMs === null ? {} : { connectTimeoutMs }),
    ...(requestTimeoutMs === null ? {} : { requestTimeoutMs }),
  };
  const toParts = (): BrainUrlParts => ({
    host,
    port,
    endpoint,
    config: { ...config, auth: { kind: "token", token: token.slice() } },
  });
  const toHttpOptions = (): BrainHttpClientOptions => {
    if (endpoint !== "http") {
      refuse(
        "unsupported_scheme",
        "the wire scheme addresses the native data plane; brain+https:// addresses the HTTP edge",
      );
    }
    const hostForBaseUrl = host.includes(":") ? `[${host}]` : host;
    return {
      apiKey: credential,
      baseUrl: `${sslmode === "disable" ? "http" : "https"}://${hostForBaseUrl}:${port}`,
      ...(requestTimeoutMs === null ? {} : { timeoutMs: requestTimeoutMs }),
    };
  };
  return Object.freeze({
    endpoint,
    host,
    port,
    namespace,
    sslmode,
    connectTimeoutMs,
    requestTimeoutMs,
    toParts,
    toHttpOptions,
    toString: (): string => display,
  });
}

export function brainUrlFromEnv(): BrainUrl {
  const value = process.env.BRAIN_URL;
  if (value === undefined) refuse("missing_url", "BRAIN_URL is not set");
  return parseBrainUrl(value);
}

/**
 * Build an HTTP client from a parsed connection URL.
 *
 * This lives here, not on `BrainHttpClient`, because the HTTP tier must stay
 * loadable where `node:` is not: nothing reachable from `src/http/index.ts`
 * may touch a Node builtin, and this module reaches the wire tier's types.
 * The dependency therefore points inward — `url.ts` imports `http/`, never the
 * reverse. See `test/http-standalone/http-standalone.test.ts`.
 */
export function brainHttpClientFromUrl(url: BrainUrl): BrainHttpClient {
  return new BrainHttpClient(url.toHttpOptions());
}

/** Build an HTTP client from `BRAIN_URL`. */
export function brainHttpClientFromEnv(): BrainHttpClient {
  return brainHttpClientFromUrl(brainUrlFromEnv());
}
