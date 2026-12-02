import { INSECURE_TRANSPORT_MESSAGE } from "../credential-transport.js";

/**
 * The base error type the HTTP client raises. Mirrors the Rust `BrainHttpError`
 * and the Python `BrainHttpError`: `status` + `code` + `message`.
 */
export class BrainHttpError extends Error {
  /** HTTP status (or `0` for a client-side failure). */
  readonly status: number;
  /** Stable error code from the edge (`"transport"` for network failures). */
  readonly code: string;
  /** Per-field problems on a field-level refusal from either server shape,
   * when the server reports them — e.g. `{ field: "email", message: "must be a
   * valid email" }`. */
  readonly fieldErrors: ReadonlyArray<{ field: string; code?: string; message: string }>;
  /** Engine-specific code from the edge envelope, when present. */
  readonly engineCode?: string | undefined;

  constructor(
    status: number,
    code: string,
    message: string,
    options?: ErrorOptions & {
      fieldErrors?: ReadonlyArray<{ field: string; code?: string; message: string }>;
      engineCode?: string | undefined;
    },
  ) {
    super(message, options);
    this.name = "BrainHttpError";
    this.status = status;
    this.code = code;
    this.fieldErrors = options?.fieldErrors ?? [];
    this.engineCode = options?.engineCode;
  }
}

/** A provider key was refused before sending because the transport is insecure. */
export class InsecureTransport extends BrainHttpError {
  constructor() {
    super(0, "insecure_transport", INSECURE_TRANSPORT_MESSAGE);
    this.name = "InsecureTransport";
  }
}
