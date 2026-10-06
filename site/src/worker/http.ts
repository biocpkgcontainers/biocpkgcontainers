import type { ApiError, ApiErrorCode, ApiErrorStatus } from "../shared/types";

export const NO_STORE = "no-store";

const SECURITY_HEADERS: Readonly<Record<string, string>> = {
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
  "cross-origin-resource-policy": "same-origin",
  "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
};

/** An error whose status and message are safe to return to the client. */
export class ApiFailure extends Error {
  override name = "ApiFailure";

  constructor(
    readonly status: ApiErrorStatus,
    message: string,
    readonly headers: Readonly<Record<string, string>> = {},
    readonly code: ApiErrorCode | null = null,
  ) {
    super(message);
  }
}

export function apiHeaders(cacheControl: string, extra: Readonly<Record<string, string>> = {}): Headers {
  return new Headers({
    "content-type": "application/json",
    "cache-control": cacheControl,
    ...SECURITY_HEADERS,
    ...extra,
  });
}

export function jsonResponse(body: unknown, cacheControl: string, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: apiHeaders(cacheControl) });
}

export function failureResponse(failure: ApiFailure): Response {
  const body: ApiError = { error: { code: failure.code ?? failure.status, message: failure.message } };
  return new Response(JSON.stringify(body), {
    status: failure.status,
    headers: apiHeaders(NO_STORE, failure.headers),
  });
}

export function logError(event: string, details: Readonly<Record<string, unknown>>): void {
  console.error(JSON.stringify({ event, ...details }));
}

/** Reads a UTF-8 request body, rejecting anything longer than `limit` bytes. */
export async function readBoundedText(request: Request, limit: number): Promise<string> {
  const tooLarge = new ApiFailure(413, `request body must not exceed ${limit} bytes`);
  const declared = request.headers.get("content-length");
  if (declared !== null && Number(declared) > limit) {
    throw tooLarge;
  }
  if (request.body === null) {
    return "";
  }
  const reader = (request.body as ReadableStream<Uint8Array>).getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel();
      throw tooLarge;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes);
  } catch {
    throw new ApiFailure(400, "request body is not valid UTF-8");
  }
}
