import { bytesToBase64, decodeContent, encodeContent, gitBlobSha } from "../encoding";
import type { Env } from "../env";

export const OWNER = "biocpkgcontainers";
export const BUILDER = "biocpkgcontainers";
export const COMBOS = "combos";
export const SITE = "https://biocpkgcontainers.org";
export const CLIENT_IP = "203.0.113.7";
export const TURNSTILE_SECRET = "turnstile-secret-for-tests";
const API = "https://api.github.com";
const RAW = `https://raw.githubusercontent.com/${OWNER}/${BUILDER}/data/`;
const SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify";
const GHCR = "https://ghcr.io";
export const INSTALLATION_ID = 4242;
export const MAIN_SHA = "a".repeat(40);

/* DER helpers for test keys. */

interface Tlv {
  tag: number;
  contentStart: number;
  end: number;
}

export function readTlv(der: Uint8Array, offset: number): Tlv {
  const tag = der[offset]!;
  const first = der[offset + 1]!;
  if (first < 0x80) {
    return { tag, contentStart: offset + 2, end: offset + 2 + first };
  }
  const count = first & 0x7f;
  let length = 0;
  for (let i = 0; i < count; i++) {
    length = length * 256 + der[offset + 2 + i]!;
  }
  const contentStart = offset + 2 + count;
  return { tag, contentStart, end: contentStart + length };
}

/** The RSAPrivateKey inside a PKCS#8 PrivateKeyInfo. */
export function pkcs8ToPkcs1(pkcs8: Uint8Array): Uint8Array {
  const outer = readTlv(pkcs8, 0);
  const version = readTlv(pkcs8, outer.contentStart);
  const algorithm = readTlv(pkcs8, version.end);
  const key = readTlv(pkcs8, algorithm.end);
  if (outer.tag !== 0x30 || version.tag !== 0x02 || algorithm.tag !== 0x30 || key.tag !== 0x04) {
    throw new Error("unexpected PKCS#8 structure");
  }
  return pkcs8.slice(key.contentStart, key.end);
}

export function toPem(label: string, der: Uint8Array): string {
  const lines = bytesToBase64(der).match(/.{1,64}/g) ?? [];
  return `-----BEGIN ${label}-----\n${lines.join("\n")}\n-----END ${label}-----\n`;
}

export interface TestKey {
  pkcs8: Uint8Array;
  pkcs1Pem: string;
  publicKey: CryptoKey;
}

export async function generateTestKey(modulusLength = 2048): Promise<TestKey> {
  const pair = (await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength, publicExponent: Uint8Array.of(1, 0, 1), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const pkcs8 = new Uint8Array((await crypto.subtle.exportKey("pkcs8", pair.privateKey)) as ArrayBuffer);
  return { pkcs8, pkcs1Pem: toPem("RSA PRIVATE KEY", pkcs8ToPkcs1(pkcs8)), publicKey: pair.publicKey };
}

/* Runtime fakes. */

export class FakeCache {
  readonly entries = new Map<string, Response>();

  async match(request: Request | string): Promise<Response | undefined> {
    const url = typeof request === "string" ? request : request.url;
    return this.entries.get(url)?.clone();
  }

  async put(request: Request | string, response: Response): Promise<void> {
    const url = typeof request === "string" ? request : request.url;
    const body = await response.arrayBuffer();
    this.entries.set(url, new Response(body, { status: response.status, headers: response.headers }));
  }

  async delete(request: Request | string): Promise<boolean> {
    return this.entries.delete(typeof request === "string" ? request : request.url);
  }
}

export class FakeContext {
  readonly pending: Promise<unknown>[] = [];

  waitUntil(promise: Promise<unknown>): void {
    this.pending.push(promise);
  }

  passThroughOnException(): void {}

  async settle(): Promise<void> {
    await Promise.all(this.pending);
  }

  get context(): ExecutionContext {
    return this as unknown as ExecutionContext;
  }
}

export class FakeLimiter {
  readonly keys: string[] = [];

  constructor(public allow = true) {}

  async limit({ key }: { key: string }): Promise<{ success: boolean }> {
    this.keys.push(key);
    return { success: this.allow };
  }
}

/** Static assets; like the single-page-application fallback, unknown paths get the HTML shell. */
export class FakeAssets {
  readonly files = new Map<string, unknown>();
  readonly paths: string[] = [];

  async fetch(input: RequestInfo | URL): Promise<Response> {
    const path = new URL(input instanceof Request ? input.url : String(input)).pathname;
    this.paths.push(path);
    const file = this.files.get(path);
    if (file !== undefined) {
      return new Response(JSON.stringify(file), { headers: { "content-type": "application/json" } });
    }
    return new Response("asset", { headers: { "content-type": "text/html" } });
  }
}

export class FakeKV {
  readonly values = new Map<string, string>();
  readonly gets: string[] = [];
  readonly puts: { key: string; value: string; options: unknown }[] = [];

  async get(key: string): Promise<string | null> {
    this.gets.push(key);
    return this.values.get(key) ?? null;
  }

  async put(key: string, value: string, options?: unknown): Promise<void> {
    this.puts.push({ key, value, options });
    this.values.set(key, value);
  }
}

export function testEnv(pem: string, overrides: Partial<Env> = {}): Env {
  return {
    ASSETS: new FakeAssets() as unknown as Fetcher,
    REQUEST_LIMITER: new FakeLimiter(),
    GLOBAL_LIMITER: new FakeLimiter(),
    READ_LIMITER: new FakeLimiter(),
    GLOBAL_READ_LIMITER: new FakeLimiter(),
    IMAGE_LIMITER: new FakeLimiter(),
    GLOBAL_IMAGE_LIMITER: new FakeLimiter(),
    GITHUB_OWNER: OWNER,
    BUILDER_REPO: BUILDER,
    COMBOS_REPO: COMBOS,
    BUILDER_BRANCH: "devel",
    COMBOS_BRANCH: "main",
    BUILD_WORKFLOW: "build.yml",
    ALLOWED_ORIGINS: SITE,
    TURNSTILE_SITEKEY: "0x4AAAAAAAtest",
    GITHUB_APP_CLIENT_ID: "Iv23testclient",
    GITHUB_APP_PRIVATE_KEY: pem,
    TURNSTILE_SECRET,
    ...overrides,
  };
}

/* Upstream services. */

export interface Call {
  method: string;
  url: URL;
  headers: Headers;
  body: unknown;
}

export interface FakePull {
  number: number;
  state: "open" | "closed";
  title: string;
  html_url: string;
  head: { ref: string; repo: { full_name: string } };
  base: { ref: string };
}

export interface FakeRun {
  id: number;
  status: string;
  conclusion: string | null;
  html_url: string;
  created_at: string;
  display_title: string;
}

type Interceptor = (call: Call) => Response | undefined;

export const RELEASE_NAMES = [
  "A4",
  "Biobase",
  "DESeq2",
  "S4Vectors",
  "a4",
  "abc.data",
  "data.table",
  "ggplot2",
  "limma",
];
export const DEVEL_NAMES = ["Biobase", "DESeq2", "S4Vectors", "limma"];

function headLabel(pull: FakePull): string {
  return `${pull.head.repo.full_name.split("/")[0]}:${pull.head.ref}`;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

/** In-memory GitHub, raw.githubusercontent.com, ghcr.io and Turnstile. */
export class FakeUpstream {
  readonly calls: Call[] = [];
  readonly unexpected: string[] = [];
  /** Combos repository files by branch, then path. */
  readonly branches = new Map<string, Map<string, string>>([["main", new Map()]]);
  readonly pulls: FakePull[] = [];
  readonly runs: FakeRun[] = [];
  readonly data = new Map<string, unknown>([
    ["names-release.json", { schema: 1, bioc_version: "3.23", bioc2u: true, names: RELEASE_NAMES }],
    ["names-devel.json", { schema: 1, bioc_version: "3.24", bioc2u: false, names: DEVEL_NAMES }],
    [
      "meta.json",
      {
        generated: "2026-10-06T03:41:00Z",
        branches: { devel: { bioc_version: "3.24", bioc2u: false }, release: { bioc_version: "3.23", bioc2u: true } },
      },
    ],
  ]);
  /** Public manifests on ghcr.io by `<owner>/<name>:<tag>`. */
  readonly ghcr = new Map<string, unknown>();
  turnstile: { success: boolean; hostname?: string } = { success: true, hostname: "biocpkgcontainers.org" };
  dispatchStatus: 200 | 204 = 200;
  private readonly interceptors: Interceptor[] = [];

  intercept(interceptor: Interceptor): void {
    this.interceptors.push(interceptor);
  }

  file(path: string, branch = "main"): string | undefined {
    return this.branches.get(branch)?.get(path);
  }

  setFile(path: string, text: string, branch = "main"): void {
    const files = this.branches.get(branch) ?? new Map<string, string>();
    files.set(path, text);
    this.branches.set(branch, files);
  }

  callsTo(method: string, pathPattern: RegExp): Call[] {
    return this.calls.filter((call) => call.method === method && pathPattern.test(call.url.pathname));
  }

  /** Requests that change state upstream. */
  writes(): Call[] {
    return this.calls.filter(
      (call) =>
        call.url.origin === API && call.method !== "GET" && !call.url.pathname.startsWith("/app/installations/"),
    );
  }

  readonly fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = new Request(input as RequestInfo, init);
    const url = new URL(request.url);
    let body: unknown = null;
    if (url.href === SITEVERIFY) {
      body = Object.fromEntries((await request.formData()).entries());
    } else if (request.method !== "GET" && request.method !== "HEAD") {
      const text = await request.text();
      body = request.headers.get("content-type")?.includes("application/json") && text ? JSON.parse(text) : text;
    }
    const call: Call = { method: request.method, url, headers: request.headers, body };
    this.calls.push(call);
    for (const interceptor of this.interceptors) {
      const response = interceptor(call);
      if (response) {
        return response;
      }
    }
    const response = await this.route(call);
    if (response === undefined) {
      this.unexpected.push(`${call.method} ${url.href}`);
      return json({ message: "Not Found" }, 404);
    }
    return response;
  };

  private async route(call: Call): Promise<Response | undefined> {
    const { method, url } = call;
    if (url.href.startsWith(RAW) && method === "GET") {
      const value = this.data.get(url.pathname.split("/").pop() ?? "");
      if (value === undefined) {
        return new Response("404: Not Found", { status: 404 });
      }
      return new Response(JSON.stringify(value));
    }
    if (url.href === SITEVERIFY && method === "POST") {
      const form = call.body as Record<string, string>;
      if (form.secret !== TURNSTILE_SECRET) {
        return json({ success: false, "error-codes": ["invalid-input-secret"] });
      }
      if (!this.turnstile.success) {
        return json({ success: false, "error-codes": ["invalid-input-response"] });
      }
      return json(this.turnstile);
    }
    if (url.origin === GHCR && method === "GET") {
      return this.registry(call);
    }
    if (url.origin !== API) {
      return undefined;
    }
    const path = url.pathname;
    const auth = call.headers.get("authorization") ?? "";
    let match: RegExpExecArray | null;

    if ((match = /^\/repos\/biocpkgcontainers\/([^/]+)\/installation$/.exec(path)) && method === "GET") {
      return /^Bearer [\w-]+\.[\w-]+\.[\w-]+$/.test(auth) ? json({ id: INSTALLATION_ID }) : json({}, 401);
    }
    if (path === `/app/installations/${INSTALLATION_ID}/access_tokens` && method === "POST") {
      const { repositories } = call.body as { repositories: string[] };
      const expires = new Date(Date.now() + 3600_000).toISOString();
      return json({ token: `ghs_${repositories.join("_")}`, expires_at: expires }, 201);
    }
    if (!/^Bearer ghs_/.test(auth)) {
      return json({ message: "Bad credentials" }, 401);
    }
    if ((match = /^\/repos\/biocpkgcontainers\/combos\/contents\/(.+)$/.exec(path))) {
      return this.contents(call, decodeURIComponent(match[1]!));
    }
    if (path === "/repos/biocpkgcontainers/combos/git/ref/heads/main" && method === "GET") {
      return json({ ref: "refs/heads/main", object: { sha: MAIN_SHA, type: "commit" } });
    }
    if (path === "/repos/biocpkgcontainers/combos/git/refs" && method === "POST") {
      const { ref } = call.body as { ref: string };
      const branch = ref.replace(/^refs\/heads\//, "");
      if (this.branches.has(branch)) {
        return json({ message: "Reference already exists" }, 422);
      }
      this.branches.set(branch, new Map(this.branches.get("main")));
      return json({ ref }, 201);
    }
    if ((match = /^\/repos\/biocpkgcontainers\/combos\/git\/refs\/heads\/(.+)$/.exec(path)) && method === "PATCH") {
      this.branches.set(match[1]!, new Map(this.branches.get("main")));
      return json({ ref: `refs/heads/${match[1]}` });
    }
    if (path === "/repos/biocpkgcontainers/combos/pulls" && method === "GET") {
      const head = url.searchParams.get("head");
      return json(
        this.pulls.filter((pull) => pull.state === "open" && (head === null || head === headLabel(pull))),
      );
    }
    if (path === "/repos/biocpkgcontainers/combos/pulls" && method === "POST") {
      const { title, head, base } = call.body as { title: string; head: string; base: string };
      if (this.pulls.some((pull) => pull.state === "open" && headLabel(pull) === `${OWNER}:${head}`)) {
        return json({ message: "Validation Failed" }, 422);
      }
      const number = this.pulls.length + 1;
      const pull: FakePull = {
        number,
        state: "open",
        title,
        html_url: `https://github.com/${OWNER}/${COMBOS}/pull/${number}`,
        head: { ref: head, repo: { full_name: `${OWNER}/${COMBOS}` } },
        base: { ref: base },
      };
      this.pulls.push(pull);
      return json(pull, 201);
    }
    const workflows = `/repos/${OWNER}/${BUILDER}/actions/workflows/`;
    if (path === `${workflows}build.yml/dispatches` && method === "POST") {
      if (this.dispatchStatus === 204) {
        return new Response(null, { status: 204 });
      }
      return json({
        workflow_run_id: 9001,
        run_url: `${API}/repos/${OWNER}/${BUILDER}/actions/runs/9001`,
        html_url: `https://github.com/${OWNER}/${BUILDER}/actions/runs/9001`,
      });
    }
    if (path === `${workflows}build.yml/runs` && method === "GET") {
      return json({ total_count: this.runs.length, workflow_runs: this.runs });
    }
    if ((match = new RegExp(`^${workflows}(build|index)\\.yml/enable$`).exec(path)) && method === "PUT") {
      return new Response(null, { status: 204 });
    }
    return undefined;
  }

  private registry(call: Call): Response | undefined {
    const { url } = call;
    if (url.pathname === "/token") {
      const repository = /^repository:(.+):pull$/.exec(url.searchParams.get("scope") ?? "")?.[1];
      if (url.searchParams.get("service") !== "ghcr.io" || repository === undefined) {
        return undefined;
      }
      if (![...this.ghcr.keys()].some((ref) => ref.startsWith(`${repository}:`))) {
        return json({ errors: [{ code: "DENIED", message: "requested access to the resource is denied" }] }, 403);
      }
      return json({ token: `anonymous:${repository}` });
    }
    const match = /^\/v2\/(.+)\/manifests\/([^/]+)$/.exec(url.pathname);
    if (match === null) {
      return undefined;
    }
    if (call.headers.get("authorization") !== `Bearer anonymous:${match[1]}`) {
      return json({ errors: [{ code: "UNAUTHORIZED" }] }, 401);
    }
    const manifest = this.ghcr.get(`${match[1]}:${match[2]}`);
    if (manifest === undefined) {
      return json({ errors: [{ code: "MANIFEST_UNKNOWN" }] }, 404);
    }
    const text = JSON.stringify(manifest);
    return new Response(text, {
      headers: {
        "content-type": "application/vnd.oci.image.index.v1+json",
        "content-length": String(new TextEncoder().encode(text).byteLength),
      },
    });
  }

  private async contents(call: Call, path: string): Promise<Response> {
    const branch = call.url.searchParams.get("ref") ?? (call.body as { branch?: string })?.branch ?? "main";
    const files = this.branches.get(branch);
    if (files === undefined) {
      return json({ message: "No commit found for the ref" }, 404);
    }
    if (call.method === "GET") {
      const text = files.get(path);
      if (text !== undefined) {
        return json({
          type: "file",
          name: path.split("/").pop(),
          path,
          sha: await gitBlobSha(text),
          encoding: "base64",
          content: encodeContent(text).replace(/(.{60})/g, "$1\n"),
        });
      }
      const prefix = `${path}/`;
      const entries = [...files.entries()].filter(
        ([name]) => name.startsWith(prefix) && !name.slice(prefix.length).includes("/"),
      );
      if (entries.length === 0) {
        return json({ message: "Not Found" }, 404);
      }
      return json(
        await Promise.all(
          entries.map(async ([name, text]) => ({
            type: "file",
            name: name.slice(prefix.length),
            path: name,
            sha: await gitBlobSha(text),
          })),
        ),
      );
    }
    if (call.method === "PUT") {
      const { content, sha } = call.body as { content: string; sha?: string };
      const current = files.get(path);
      if (current !== undefined && sha === undefined) {
        return json({ message: "Invalid request.\n\n\"sha\" wasn't supplied." }, 422);
      }
      if (sha !== undefined && (current === undefined || sha !== (await gitBlobSha(current)))) {
        return json({ message: "is at a different sha" }, 409);
      }
      files.set(path, decodeContent(content));
      return json({ content: { path, sha: await gitBlobSha(files.get(path)!) } }, current === undefined ? 201 : 200);
    }
    return json({ message: "Not Found" }, 404);
  }
}
