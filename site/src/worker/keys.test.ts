import { beforeAll, describe, expect, it } from "vitest";
import { base64ToBytes, utf8 } from "./encoding";
import { derLength, importSigningKey, pemToPkcs8, pkcs1ToPkcs8, signJwt } from "./keys";
import { generateTestKey, pkcs8ToPkcs1, toPem, type TestKey } from "./test/fakes";

const RSA_PKCS8_HEADER = [
  0x02, 0x01, 0x00, 0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01, 0x01, 0x05, 0x00,
];

function fromBase64Url(text: string): Uint8Array {
  const base64 = text.replace(/-/g, "+").replace(/_/g, "/");
  return base64ToBytes(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="));
}

describe("derLength", () => {
  it.each([
    [0, [0x00]],
    [127, [0x7f]],
    [128, [0x81, 0x80]],
    [255, [0x81, 0xff]],
    [256, [0x82, 0x01, 0x00]],
    [1190, [0x82, 0x04, 0xa6]],
    [65535, [0x82, 0xff, 0xff]],
    [65536, [0x83, 0x01, 0x00, 0x00]],
  ])("encodes %i", (length, expected) => {
    expect([...derLength(length)]).toEqual(expected);
  });

  it("rejects negative lengths", () => {
    expect(() => derLength(-1)).toThrow(RangeError);
  });
});

describe("PKCS#1 to PKCS#8", () => {
  const keys: Record<number, TestKey> = {};

  beforeAll(async () => {
    [keys[2048], keys[4096]] = await Promise.all([generateTestKey(2048), generateTestKey(4096)]);
  }, 60_000);

  it.each([2048, 4096])("rebuilds the exported PKCS#8 of a %i-bit key", (bits) => {
    const { pkcs8 } = keys[bits]!;
    const pkcs1 = pkcs8ToPkcs1(pkcs8);
    const wrapped = pkcs1ToPkcs8(pkcs1);
    expect(wrapped).toEqual(pkcs8);

    const length = pkcs1.length;
    expect(length).toBeGreaterThan(255);
    expect(length).toBeLessThan(65536);
    const total = length + 22;
    expect([...wrapped.subarray(0, 4)]).toEqual([0x30, 0x82, total >> 8, total & 0xff]);
    expect([...wrapped.subarray(4, 22)]).toEqual(RSA_PKCS8_HEADER);
    expect([...wrapped.subarray(22, 26)]).toEqual([0x04, 0x82, length >> 8, length & 0xff]);
  });

  it("wraps short keys with short-form lengths", () => {
    const pkcs1 = Uint8Array.of(0x30, 0x03, 0x02, 0x01, 0x00);
    expect([...pkcs1ToPkcs8(pkcs1)]).toEqual([0x30, 0x19, ...RSA_PKCS8_HEADER, 0x04, 0x05, ...pkcs1]);
  });

  it("accepts PKCS#1 and PKCS#8 PEM, including escaped line breaks", () => {
    const { pkcs8 } = keys[2048]!;
    const pkcs1Pem = toPem("RSA PRIVATE KEY", pkcs8ToPkcs1(pkcs8));
    expect(pemToPkcs8(pkcs1Pem)).toEqual(pkcs8);
    expect(pemToPkcs8(toPem("PRIVATE KEY", pkcs8))).toEqual(pkcs8);
    expect(pemToPkcs8(pkcs1Pem.replace(/\n/g, "\\n"))).toEqual(pkcs8);
  });

  it("rejects other PEM blocks", () => {
    expect(() => pemToPkcs8(toPem("EC PRIVATE KEY", Uint8Array.of(1, 2, 3)))).toThrow(TypeError);
    expect(() => pemToPkcs8("not a key")).toThrow(TypeError);
  });
});

describe("JWT", () => {
  let key: TestKey;

  beforeAll(async () => {
    key = await generateTestKey();
  }, 60_000);

  it("is an RS256 JWT that verifies with the public key", async () => {
    const signing = await importSigningKey(key.pkcs1Pem);
    const claims = { iat: 1_700_000_000, exp: 1_700_000_600, iss: "Iv23testclient" };
    const token = await signJwt(signing, claims);

    const parts = token.split(".");
    expect(parts).toHaveLength(3);
    parts.forEach((part) => expect(part).toMatch(/^[A-Za-z0-9_-]+$/));
    const [header, payload, signature] = parts.map(fromBase64Url) as [Uint8Array, Uint8Array, Uint8Array];
    expect(JSON.parse(new TextDecoder().decode(header))).toEqual({ alg: "RS256", typ: "JWT" });
    expect(JSON.parse(new TextDecoder().decode(payload))).toEqual(claims);
    expect(signature).toHaveLength(256);

    const valid = await crypto.subtle.verify(
      "RSASSA-PKCS1-v1_5",
      key.publicKey,
      signature,
      utf8(`${parts[0]}.${parts[1]}`),
    );
    expect(valid).toBe(true);
  });
});
