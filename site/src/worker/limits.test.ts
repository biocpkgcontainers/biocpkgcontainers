import { describe, expect, it } from "vitest";
import { clientKey } from "./limits";

function keyOf(address?: string): string {
  const headers: Record<string, string> = address === undefined ? {} : { "cf-connecting-ip": address };
  return clientKey(new Request("https://biocpkgcontainers.org/api/requests", { headers }));
}

describe("clientKey", () => {
  it.each([
    ["203.0.113.7", "203.0.113.7"],
    ["2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"],
    ["2001:DB8:0001:0002:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"],
    ["2001:db8::1", "2001:db8:0:0::/64"],
    ["2001:db8:1:2::", "2001:db8:1:2::/64"],
    ["::2001:db8:1:2:3", "0:0:0:2001::/64"],
    ["2001:db8:1:2::192.0.2.1", "2001:db8:1:2::/64"],
    ["::ffff:203.0.113.7", "203.0.113.7"],
    ["::ffff:cb00:7107", "203.0.113.7"],
  ])("keys %s as %s", (address, key) => {
    expect(keyOf(address)).toBe(key);
  });

  it.each(["1::2::3", "1:2:3:4:5:6:7", "1:2:3:4:5:6:7:8:9", "1:2:3:4:5:6:7::8", "2001:db8::g", "::ffff:256.0.0.1"])(
    "keys the malformed address %s as itself",
    (address) => {
      expect(keyOf(address)).toBe(address);
    },
  );

  it("keys a request without an address as unknown", () => {
    expect(keyOf()).toBe("unknown");
    expect(keyOf("")).toBe("unknown");
  });
});
