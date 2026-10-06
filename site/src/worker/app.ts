import type { Env } from "./env";
import { GitHub, repoPath } from "./github";
import { ApiFailure, logError } from "./http";
import { importSigningKey, signJwt } from "./keys";

export type Permissions = Readonly<Record<string, "read" | "write">>;

export const COMBOS_PERMISSIONS: Permissions = { contents: "write", pull_requests: "write" };
export const BUILDER_PERMISSIONS: Permissions = { actions: "write" };

const JWT_BACKDATE_SECONDS = 60;
const JWT_LIFETIME_SECONDS = 540;
const JWT_REUSE_SECONDS = 300;
const TOKEN_REFRESH_MARGIN_MS = 5 * 60 * 1000;

interface CachedToken {
  token: string;
  expiresAt: number;
}

let signingKey: { pem: string; key: Promise<CryptoKey> } | undefined;
let appToken: (CachedToken & { clientId: string }) | undefined;
const installationIds = new Map<string, number>();
const installationTokens = new Map<string, CachedToken>();

function keyFor(pem: string): Promise<CryptoKey> {
  if (signingKey?.pem !== pem) {
    signingKey = { pem, key: importSigningKey(pem) };
  }
  return signingKey.key;
}

/** JWT identifying the GitHub App, reused for a few minutes within an isolate. */
export async function appJwt(env: Env, now = Date.now()): Promise<string> {
  const clientId = env.GITHUB_APP_CLIENT_ID;
  const pem = env.GITHUB_APP_PRIVATE_KEY;
  if (!clientId || !pem) {
    throw new ApiFailure(503, "requests are not available");
  }
  if (appToken && appToken.clientId === clientId && appToken.expiresAt > now) {
    return appToken.token;
  }
  let key: CryptoKey;
  try {
    key = await keyFor(pem);
  } catch (error) {
    signingKey = undefined;
    logError("app_key_invalid", { error: String(error) });
    throw new ApiFailure(503, "requests are not available");
  }
  const seconds = Math.floor(now / 1000);
  const token = await signJwt(key, {
    iat: seconds - JWT_BACKDATE_SECONDS,
    exp: seconds + JWT_LIFETIME_SECONDS,
    iss: clientId,
  });
  appToken = { token, clientId, expiresAt: now + JWT_REUSE_SECONDS * 1000 };
  return token;
}

async function installationId(env: Env, repo: string): Promise<number> {
  const cacheKey = `${env.GITHUB_OWNER}/${repo}`;
  const cached = installationIds.get(cacheKey);
  if (cached !== undefined) {
    return cached;
  }
  const app = new GitHub(`Bearer ${await appJwt(env)}`);
  const path = repoPath(env.GITHUB_OWNER, repo, "installation");
  const { status, data } = await app.request<{ id?: unknown }>("GET", path, { expect: [200, 404] });
  if (status === 404 || typeof data?.id !== "number" || !Number.isSafeInteger(data.id)) {
    logError("app_not_installed", { repo: cacheKey, status });
    throw new ApiFailure(503, "requests are not available");
  }
  installationIds.set(cacheKey, data.id);
  return data.id;
}

/** Installation token limited to one repository and the given permissions. */
export async function installationToken(env: Env, repo: string, permissions: Permissions): Promise<string> {
  const now = Date.now();
  const cacheKey = `${env.GITHUB_OWNER}/${repo}:${JSON.stringify(permissions)}`;
  const cached = installationTokens.get(cacheKey);
  if (cached && cached.expiresAt - TOKEN_REFRESH_MARGIN_MS > now) {
    return cached.token;
  }
  const id = await installationId(env, repo);
  const app = new GitHub(`Bearer ${await appJwt(env)}`);
  const { status, data } = await app.request<{ token?: unknown; expires_at?: unknown }>(
    "POST",
    `/app/installations/${id}/access_tokens`,
    { body: { repositories: [repo], permissions }, expect: [201, 404, 422] },
  );
  const expiresAt = typeof data?.expires_at === "string" ? Date.parse(data.expires_at) : Number.NaN;
  if (status !== 201 || typeof data?.token !== "string" || !Number.isFinite(expiresAt)) {
    installationIds.delete(`${env.GITHUB_OWNER}/${repo}`);
    logError("app_token_failed", { repo: `${env.GITHUB_OWNER}/${repo}`, status });
    throw new ApiFailure(503, "requests are not available");
  }
  installationTokens.set(cacheKey, { token: data.token, expiresAt });
  return data.token;
}

export async function repoClient(env: Env, repo: string, permissions: Permissions): Promise<GitHub> {
  return GitHub.withToken(await installationToken(env, repo, permissions));
}
