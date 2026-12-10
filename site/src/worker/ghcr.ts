import { USER_AGENT } from "./github";
import { logError } from "./http";

const GHCR = "https://ghcr.io";
const TIMEOUT_MS = 5_000;
const MAX_MANIFEST_BYTES = 64 * 1024;
const REF_RE = /^ghcr\.io\/([^/:]+)\/([^/:]+):([^/:]+)$/;
const OWNER_RE = /^[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?$/;
const NAME_RE = /^[a-z0-9]+(?:[._-][a-z0-9]+)*$/;
const MAX_NAME_LENGTH = 128;
const TAG_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/;
const CREATED_ANNOTATION = "org.opencontainers.image.created";
const MANIFEST_ACCEPT = [
  "application/vnd.oci.image.index.v1+json",
  "application/vnd.oci.image.manifest.v1+json",
  "application/vnd.docker.distribution.manifest.list.v2+json",
  "application/vnd.docker.distribution.manifest.v2+json",
].join(", ");
/** Statuses GHCR answers for a repository or tag that is private or absent. */
const DENIED = [401, 403, 404];

export interface ImageProbe {
  available: boolean;
  created: string | null;
}

const UNAVAILABLE: ImageProbe = { available: false, created: null };

interface ImageRef {
  repository: string;
  tag: string;
}

function parseRef(ref: string): ImageRef | null {
  const match = REF_RE.exec(ref);
  const [, owner = "", name = "", tag = ""] = match ?? [];
  if (!OWNER_RE.test(owner) || name.length > MAX_NAME_LENGTH || !NAME_RE.test(name) || !TAG_RE.test(tag)) {
    return null;
  }
  return { repository: `${owner}/${name}`, tag };
}

/** Whether `ref` is a `ghcr.io/<owner>/<name>:<tag>` reference that can be probed. */
export function isImageRef(ref: string): boolean {
  return parseRef(ref) !== null;
}

function ghcrFetch(url: string, headers: Record<string, string> = {}): Promise<Response> {
  return fetch(url, {
    headers: { "user-agent": USER_AGENT, ...headers },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
}

async function discard(response: Response): Promise<void> {
  await response.body?.cancel();
}

/** Anonymous pull token, which GHCR issues only for public repositories. */
async function pullToken(repository: string): Promise<string | null> {
  const response = await ghcrFetch(`${GHCR}/token?service=ghcr.io&scope=repository:${repository}:pull`);
  if (DENIED.includes(response.status)) {
    await discard(response);
    return null;
  }
  if (response.status !== 200) {
    await discard(response);
    throw new Error(`token request returned ${response.status}`);
  }
  const token = ((await response.json()) as { token?: unknown } | null)?.token;
  if (typeof token !== "string" || token === "") {
    throw new Error("token response has no token");
  }
  return token;
}

/** The creation time annotated on a manifest or index; image configs are not fetched. */
async function createdAnnotation(response: Response): Promise<string | null> {
  const length = Number(response.headers.get("content-length"));
  if (!Number.isFinite(length) || length <= 0 || length > MAX_MANIFEST_BYTES) {
    await discard(response);
    return null;
  }
  try {
    const manifest = (await response.json()) as { annotations?: Record<string, unknown> } | null;
    const created = manifest?.annotations?.[CREATED_ANNOTATION];
    const time = typeof created === "string" ? Date.parse(created) : Number.NaN;
    return Number.isFinite(time) ? new Date(time).toISOString() : null;
  } catch {
    return null;
  }
}

async function probe(ref: ImageRef, token: string): Promise<ImageProbe> {
  const response = await ghcrFetch(`${GHCR}/v2/${ref.repository}/manifests/${ref.tag}`, {
    accept: MANIFEST_ACCEPT,
    authorization: `Bearer ${token}`,
  });
  if (DENIED.includes(response.status)) {
    await discard(response);
    return UNAVAILABLE;
  }
  if (response.status !== 200) {
    await discard(response);
    throw new Error(`manifest request returned ${response.status}`);
  }
  return { available: true, created: await createdAnnotation(response) };
}

/**
 * Whether each image reference can be pulled anonymously from ghcr.io. All references are
 * probed at once with one token request per repository and one manifest request per reference;
 * a reference that is not a valid ghcr.io reference, or whose probe fails, is unavailable.
 */
export function probeImages(refs: readonly (string | undefined)[]): Promise<ImageProbe[]> {
  const tokens = new Map<string, Promise<string | null>>();
  return Promise.all(
    refs.map(async (ref) => {
      const parsed = ref === undefined ? null : parseRef(ref);
      if (parsed === null) {
        logError("ghcr_ref_invalid", { ref: ref ?? null });
        return UNAVAILABLE;
      }
      let token = tokens.get(parsed.repository);
      if (token === undefined) {
        token = pullToken(parsed.repository);
        tokens.set(parsed.repository, token);
      }
      try {
        const value = await token;
        return value === null ? UNAVAILABLE : await probe(parsed, value);
      } catch (error) {
        logError("ghcr_probe_failed", { ref, error: String(error) });
        return UNAVAILABLE;
      }
    }),
  );
}
