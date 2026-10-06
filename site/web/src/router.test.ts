import { describe, expect, it } from "vitest";
import { parseRoute } from "./router";

describe("parseRoute", () => {
  it.each([
    ["/", { name: "home" }],
    ["", { name: "home" }],
    ["/request", { name: "request" }],
    ["/request/", { name: "request" }],
    ["/c/0123456789abcdef", { name: "combo", id: "0123456789abcdef" }],
    ["/c/0123456789abcdef/", { name: "combo", id: "0123456789abcdef" }],
  ])("parses %s", (path, route) => {
    expect(parseRoute(path)).toEqual(route);
  });

  it.each([
    "/c/0123456789ABCDEF",
    "/c/0123456789abcde",
    "/c/0123456789ab",
    "/c/my-alias",
    "/c/0123456789abcdef/extra",
    "/requests",
    "/c/",
    "/index.html",
  ])("treats %s as not found", (path) => {
    expect(parseRoute(path)).toEqual({ name: "not-found", path: path.replace(/\/+$/, "") });
  });
});
