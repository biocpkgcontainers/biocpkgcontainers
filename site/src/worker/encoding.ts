const CHUNK = 0x8000;
const BASE64_RE = /^[A-Za-z0-9+/]*={0,2}$/;

export function utf8(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += CHUNK) {
    binary += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
  }
  return btoa(binary);
}

/** Decodes standard base64, ignoring whitespace such as the line breaks GitHub inserts. */
export function base64ToBytes(text: string): Uint8Array {
  const compact = text.replace(/\s+/g, "");
  if (compact.length % 4 !== 0 || !BASE64_RE.test(compact)) {
    throw new TypeError("invalid base64");
  }
  const binary = atob(compact);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function base64Url(bytes: Uint8Array): string {
  return bytesToBase64(bytes).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** Base64 of the UTF-8 encoding of `text`, as the contents API expects. */
export function encodeContent(text: string): string {
  return bytesToBase64(utf8(text));
}

export function decodeContent(base64: string): string {
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(base64ToBytes(base64));
}

export async function digestHex(algorithm: "SHA-1" | "SHA-256", bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest(algorithm, bytes);
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Object id git assigns to a file with this content. */
export async function gitBlobSha(text: string): Promise<string> {
  const body = utf8(text);
  const header = utf8(`blob ${body.length}\0`);
  const bytes = new Uint8Array(header.length + body.length);
  bytes.set(header);
  bytes.set(body, header.length);
  return digestHex("SHA-1", bytes);
}
