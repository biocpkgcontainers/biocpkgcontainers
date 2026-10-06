import { ApiFailure } from "./http";

const RETRY_AFTER_SECONDS = "60";
const IPV4_RE = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;
const HEXTET_RE = /^[0-9a-f]{1,4}$/i;

/** The eight 16-bit groups of an IPv6 address, or null when it is not one. */
function ipv6Groups(address: string): number[] | null {
  const halves = address.split("::");
  if (halves.length > 2) {
    return null;
  }
  const sides: number[][] = [];
  for (const [i, half] of halves.entries()) {
    const tokens = half === "" ? [] : half.split(":");
    const groups: number[] = [];
    for (const [j, token] of tokens.entries()) {
      const v4 = i === halves.length - 1 && j === tokens.length - 1 ? IPV4_RE.exec(token) : null;
      if (v4 !== null) {
        const bytes = v4.slice(1).map(Number);
        if (bytes.some((byte) => byte > 255)) {
          return null;
        }
        groups.push(bytes[0]! * 256 + bytes[1]!, bytes[2]! * 256 + bytes[3]!);
      } else if (HEXTET_RE.test(token)) {
        groups.push(parseInt(token, 16));
      } else {
        return null;
      }
    }
    sides.push(groups);
  }
  const [head = [], tail = []] = sides;
  const missing = 8 - head.length - tail.length;
  if (sides.length === 1 ? missing !== 0 : missing < 1) {
    return null;
  }
  return [...head, ...new Array<number>(missing).fill(0), ...tail];
}

/**
 * Rate-limit key of the client: its IPv4 address, or the /64 network of its IPv6 address,
 * since one IPv6 subscriber is usually assigned a whole /64.
 */
export function clientKey(request: Request): string {
  const address = request.headers.get("cf-connecting-ip")?.trim() ?? "";
  if (address === "") {
    return "unknown";
  }
  const groups = address.includes(":") ? ipv6Groups(address) : null;
  if (groups === null) {
    return address;
  }
  if (groups.slice(0, 5).every((group) => group === 0) && (groups[5] === 0 || groups[5] === 0xffff)) {
    const [high, low] = [groups[6]!, groups[7]!];
    return [high >> 8, high & 0xff, low >> 8, low & 0xff].join(".");
  }
  return `${groups.slice(0, 4).map((group) => group.toString(16)).join(":")}::/64`;
}

/**
 * Applies the limits in order and stops at the first refusal, so a client over its own
 * limit does not use up the shared ones after it.
 */
export async function enforceLimits(limits: ReadonlyArray<readonly [RateLimit, string]>): Promise<void> {
  for (const [limiter, key] of limits) {
    const { success } = await limiter.limit({ key });
    if (!success) {
      throw new ApiFailure(429, "too many requests; try again in a minute", { "retry-after": RETRY_AFTER_SECONDS });
    }
  }
}
