import { describe, expect, it } from "vitest";
import worker from "./index";

type Handler = (request: Request) => Promise<Response>;
const handle = worker.fetch as unknown as Handler;

describe("www redirect", () => {
  it.each([
    ["https://www.biocpkgcontainers.org/", "https://biocpkgcontainers.org/"],
    ["https://www.biocpkgcontainers.org/request", "https://biocpkgcontainers.org/request"],
    ["https://www.biocpkgcontainers.org/c/0123?q=a%20b", "https://biocpkgcontainers.org/c/0123?q=a%20b"],
    ["http://www.biocpkgcontainers.org//evil.example/path", "https://biocpkgcontainers.org//evil.example/path"],
  ])("redirects %s", async (from, to) => {
    const response = await handle(new Request(from));
    expect(response.status).toBe(301);
    expect(response.headers.get("location")).toBe(to);
  });
});
