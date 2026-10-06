import { base64ToBytes, base64Url, utf8 } from "./encoding";

const SEQUENCE = 0x30;
const OCTET_STRING = 0x04;
const VERSION_ZERO = Uint8Array.of(0x02, 0x01, 0x00);
/** AlgorithmIdentifier for rsaEncryption (1.2.840.113549.1.1.1) with NULL parameters. */
const RSA_ENCRYPTION = Uint8Array.of(
  0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x01, 0x05, 0x00,
);
const PEM_RE = /^-----BEGIN (RSA PRIVATE KEY|PRIVATE KEY)-----([A-Za-z0-9+/=\s]+)-----END \1-----$/;
const RS256 = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" } as const;

/** DER definite-length encoding. */
export function derLength(length: number): Uint8Array {
  if (!Number.isSafeInteger(length) || length < 0) {
    throw new RangeError(`invalid DER length ${length}`);
  }
  if (length < 0x80) {
    return Uint8Array.of(length);
  }
  const bytes: number[] = [];
  for (let rest = length; rest > 0; rest = Math.floor(rest / 256)) {
    bytes.unshift(rest % 256);
  }
  return Uint8Array.of(0x80 | bytes.length, ...bytes);
}

function derElement(tag: number, ...contents: Uint8Array[]): Uint8Array {
  const size = contents.reduce((total, part) => total + part.length, 0);
  const length = derLength(size);
  const element = new Uint8Array(1 + length.length + size);
  element[0] = tag;
  element.set(length, 1);
  let offset = 1 + length.length;
  for (const part of contents) {
    element.set(part, offset);
    offset += part.length;
  }
  return element;
}

/** Wraps a PKCS#1 RSAPrivateKey in a PKCS#8 PrivateKeyInfo. */
export function pkcs1ToPkcs8(pkcs1: Uint8Array): Uint8Array {
  return derElement(SEQUENCE, VERSION_ZERO, RSA_ENCRYPTION, derElement(OCTET_STRING, pkcs1));
}

/** PKCS#8 DER of an RSA private key given as PKCS#1 or PKCS#8 PEM. */
export function pemToPkcs8(pem: string): Uint8Array {
  // Secrets pasted through some tools carry literal "\n" sequences.
  const match = PEM_RE.exec(pem.replace(/\\n/g, "\n").trim());
  if (match === null || match[1] === undefined || match[2] === undefined) {
    throw new TypeError("private key is not a PKCS#1 or PKCS#8 PEM");
  }
  const der = base64ToBytes(match[2]);
  return match[1] === "RSA PRIVATE KEY" ? pkcs1ToPkcs8(der) : der;
}

export function importSigningKey(pem: string): Promise<CryptoKey> {
  return crypto.subtle.importKey("pkcs8", pemToPkcs8(pem), RS256, false, ["sign"]);
}

export async function signJwt(key: CryptoKey, claims: Readonly<Record<string, unknown>>): Promise<string> {
  const header = base64Url(utf8(JSON.stringify({ alg: "RS256", typ: "JWT" })));
  const payload = base64Url(utf8(JSON.stringify(claims)));
  const input = `${header}.${payload}`;
  const signature = await crypto.subtle.sign(RS256, key, utf8(input));
  return `${input}.${base64Url(new Uint8Array(signature))}`;
}
