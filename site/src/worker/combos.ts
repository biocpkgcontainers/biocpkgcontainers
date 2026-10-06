import {
  aliasFileText,
  ALIAS_RE,
  canonical,
  comboFileText,
  isComboId,
  normalizeTargets,
  parseComboFile,
} from "../shared/spec";
import type { PendingAlias, Spec, Target, TargetImages } from "../shared/types";
import { decodeContent, encodeContent, gitBlobSha } from "./encoding";
import type { Env } from "./env";
import { repoPath, type GitHub } from "./github";
import { ApiFailure, logError } from "./http";

const SPECS_DIR = "specs";
const ALIASES_DIR = "aliases";
const ALIAS_BRANCH_PREFIX = "alias/";
const ALIAS_FILE_RE = /^([a-z0-9-]+)\.json$/;
const ALIAS_TITLE_RE = /^Add alias ([a-z0-9-]{3,40}) for combo ([0-9a-f]{16})$/;
const COMBOS_UNREADABLE = "the combos repository returned unexpected data";

interface ContentFile {
  type?: unknown;
  sha?: unknown;
  content?: unknown;
}

interface DirectoryEntry {
  type?: unknown;
  name?: unknown;
  sha?: unknown;
}

interface PullRequest {
  html_url?: unknown;
  title?: unknown;
  head?: { ref?: unknown; repo?: { full_name?: unknown } | null };
}

export interface StoredCombo {
  sha: string;
  spec: Spec;
  targets: Target[];
}

export interface SavedCombo {
  created: boolean;
  /** Targets this request added to the combo. */
  added: Target[];
  targets: Target[];
}

function targetKey(target: Target): string {
  return `${target.branch}/${target.variant}`;
}

function contentsPath(env: Env, ...segments: string[]): string {
  return repoPath(env.GITHUB_OWNER, env.COMBOS_REPO, "contents", ...segments);
}

function onBranch(path: string, branch: string): string {
  return `${path}?ref=${encodeURIComponent(branch)}`;
}

async function readFile(gh: GitHub, path: string): Promise<{ sha: string; text: string } | null> {
  const { status, data } = await gh.request<ContentFile>("GET", path, { expect: [200, 404] });
  if (status === 404) {
    return null;
  }
  if (data?.type !== "file" || typeof data.sha !== "string" || typeof data.content !== "string") {
    logError("combos_unexpected", { path });
    throw new ApiFailure(502, COMBOS_UNREADABLE);
  }
  try {
    return { sha: data.sha, text: decodeContent(data.content) };
  } catch {
    logError("combos_undecodable", { path });
    throw new ApiFailure(502, COMBOS_UNREADABLE);
  }
}

function parseJson<T>(text: string, path: string, parse: (raw: unknown) => T): T {
  try {
    return parse(JSON.parse(text));
  } catch (error) {
    logError("combos_invalid_file", { path, error: String(error) });
    throw new ApiFailure(502, COMBOS_UNREADABLE);
  }
}

export async function readCombo(gh: GitHub, env: Env, id: string): Promise<StoredCombo | null> {
  const path = onBranch(contentsPath(env, SPECS_DIR, `${id}.json`), env.COMBOS_BRANCH);
  const file = await readFile(gh, path);
  if (file === null) {
    return null;
  }
  const { targets, ...spec } = parseJson(file.text, path, parseComboFile);
  return { sha: file.sha, spec, targets };
}

/**
 * Creates `specs/<id>.json`, or adds the requested targets to an existing one.
 * A write that loses a race with another request is retried once on fresh content.
 * `beforeCreate` runs before the file is created and may refuse by throwing.
 */
export async function saveCombo(
  gh: GitHub,
  env: Env,
  id: string,
  spec: Spec,
  targets: readonly Target[],
  beforeCreate?: () => Promise<void>,
): Promise<SavedCombo> {
  const path = contentsPath(env, SPECS_DIR, `${id}.json`);
  for (let attempt = 0; attempt < 2; attempt++) {
    const stored = await readCombo(gh, env, id);
    if (stored === null) {
      await beforeCreate?.();
      const { status } = await gh.request("PUT", path, {
        body: {
          message: `Add combo ${id}`,
          content: encodeContent(comboFileText(spec, targets)),
          branch: env.COMBOS_BRANCH,
        },
        expect: [201, 409, 422],
      });
      if (status === 201) {
        return { created: true, added: [...targets], targets: [...targets] };
      }
      continue;
    }
    if (canonical(stored.spec) !== canonical(spec)) {
      logError("combo_id_collision", { id });
      throw new ApiFailure(409, `combo ${id} already exists with a different spec`);
    }
    const existing = new Set(stored.targets.map(targetKey));
    const added = targets.filter((target) => !existing.has(targetKey(target)));
    if (added.length === 0) {
      return { created: false, added: [], targets: stored.targets };
    }
    const merged = normalizeTargets([...stored.targets, ...added]);
    const { status } = await gh.request("PUT", path, {
      body: {
        message: `Update targets of combo ${id}`,
        content: encodeContent(comboFileText(spec, merged)),
        sha: stored.sha,
        branch: env.COMBOS_BRANCH,
      },
      expect: [200, 409, 422],
    });
    if (status === 200) {
      return { created: false, added, targets: merged };
    }
  }
  throw new ApiFailure(409, "the combo was changed by another request; try again");
}

/** Combo id an alias points to on the combos branch, or null when it is not approved. */
export async function approvedAliasTarget(gh: GitHub, env: Env, alias: string): Promise<string | null> {
  const path = onBranch(contentsPath(env, ALIASES_DIR, `${alias}.json`), env.COMBOS_BRANCH);
  const file = await readFile(gh, path);
  if (file === null) {
    return null;
  }
  return parseJson(file.text, path, (raw) => {
    const combo = (raw as { combo?: unknown } | null)?.combo;
    if (!isComboId(combo)) {
      throw new TypeError("alias file has no combo id");
    }
    return combo;
  });
}

function aliasBranch(alias: string): string {
  return `${ALIAS_BRANCH_PREFIX}${alias}`;
}

function aliasTitle(alias: string, id: string): string {
  return `Add alias ${alias} for combo ${id}`;
}

/** An alias proposed for a combo by an open pull request. */
export type AliasRequest = PendingAlias & { id: string };

/** An alias file on the combos branch. */
export interface AliasFile {
  name: string;
  sha: string;
}

/** Alias and combo id proposed by an open pull request, if it is one this service opened. */
function proposal(env: Env, pull: PullRequest): AliasRequest | null {
  const ref = pull.head?.ref;
  const repo = pull.head?.repo?.full_name;
  const own = `${env.GITHUB_OWNER}/${env.COMBOS_REPO}`.toLowerCase();
  if (typeof ref !== "string" || typeof repo !== "string" || repo.toLowerCase() !== own) {
    return null;
  }
  const match = typeof pull.title === "string" ? ALIAS_TITLE_RE.exec(pull.title) : null;
  if (match === null || match[1] === undefined || match[2] === undefined || typeof pull.html_url !== "string") {
    return null;
  }
  if (ref !== aliasBranch(match[1]) || !ALIAS_RE.test(match[1])) {
    return null;
  }
  return { name: match[1], id: match[2], pr_url: pull.html_url };
}

async function openPulls(gh: GitHub, env: Env, head?: string): Promise<PullRequest[]> {
  const query = new URLSearchParams({ state: "open", base: env.COMBOS_BRANCH, per_page: "100" });
  if (head !== undefined) {
    query.set("head", `${env.GITHUB_OWNER}:${head}`);
  }
  const path = `${repoPath(env.GITHUB_OWNER, env.COMBOS_REPO, "pulls")}?${query}`;
  const { data } = await gh.request<unknown>("GET", path);
  return Array.isArray(data) ? (data as PullRequest[]) : [];
}

/** The open pull request proposing an alias, with the combo id it proposes. */
export async function pendingAliasRequest(
  gh: GitHub,
  env: Env,
  alias: string,
): Promise<{ id: string | null; pr_url: string } | null> {
  const pulls = await openPulls(gh, env, aliasBranch(alias));
  for (const pull of pulls) {
    const proposed = proposal(env, pull);
    if (proposed?.name === alias) {
      return { id: proposed.id, pr_url: proposed.pr_url };
    }
  }
  const other = pulls.find((pull) => typeof pull.html_url === "string");
  return other ? { id: null, pr_url: other.html_url as string } : null;
}

function yesNo(value: boolean): string {
  return value ? "yes" : "no";
}

export function aliasPullBody(
  alias: string,
  id: string,
  spec: Spec,
  targets: readonly Target[],
  images: readonly TargetImages[],
): string {
  return [
    `Adds the alias \`${alias}\` for combo \`${id}\` (\`${SPECS_DIR}/${id}.json\`).`,
    "",
    "| Package | Dependencies | Suggests |",
    "| --- | --- | --- |",
    ...spec.packages.map((p) => `| ${p.name} | ${yesNo(p.deps)} | ${yesNo(p.suggests)} |`),
    "",
    "Targets:",
    "",
    ...targets.map((t) => `- ${t.branch} / ${t.variant}`),
    "",
    "Images published under the alias after merge:",
    "",
    ...images.flatMap((image) => image.refs).map((ref) => `- \`${ref}\``),
    "",
  ].join("\n");
}

async function resetBranch(gh: GitHub, env: Env, branch: string, sha: string): Promise<void> {
  const refs = repoPath(env.GITHUB_OWNER, env.COMBOS_REPO, "git", "refs");
  const created = await gh.request("POST", refs, {
    body: { ref: `refs/heads/${branch}`, sha },
    expect: [201, 422],
  });
  if (created.status === 422) {
    // A branch left over from a closed request starts again from the combos branch.
    const ref = repoPath(env.GITHUB_OWNER, env.COMBOS_REPO, "git", "refs", "heads", ...branch.split("/"));
    await gh.request("PATCH", ref, { body: { sha, force: true } });
  }
}

/** Points `aliases/<alias>.json` on `branch` to `id`; false when concurrent writes kept it from doing so. */
async function writeAliasFile(gh: GitHub, env: Env, branch: string, alias: string, id: string): Promise<boolean> {
  const path = contentsPath(env, ALIASES_DIR, `${alias}.json`);
  const text = aliasFileText(id);
  for (let attempt = 0; attempt < 2; attempt++) {
    const file = await readFile(gh, onBranch(path, branch));
    if (file?.text === text) {
      return true;
    }
    const { status } = await gh.request("PUT", path, {
      body: {
        message: aliasTitle(alias, id),
        content: encodeContent(text),
        branch,
        ...(file === null ? {} : { sha: file.sha }),
      },
      expect: [200, 201, 409, 422],
    });
    if (status === 200 || status === 201) {
      return true;
    }
  }
  return false;
}

/**
 * Opens a pull request adding `aliases/<alias>.json`; returns its URL. Concurrent requests
 * for an alias share its branch, so once the pull request exists the file is set to the
 * combo its title names, and a request for another combo fails with 409.
 */
export async function proposeAlias(gh: GitHub, env: Env, alias: string, id: string, body: string): Promise<string> {
  const branch = aliasBranch(alias);
  const base = await gh.request<{ object?: { sha?: unknown } }>(
    "GET",
    repoPath(env.GITHUB_OWNER, env.COMBOS_REPO, "git", "ref", "heads", ...env.COMBOS_BRANCH.split("/")),
  );
  const sha = base.data?.object?.sha;
  if (typeof sha !== "string") {
    logError("combos_unexpected", { ref: env.COMBOS_BRANCH });
    throw new ApiFailure(502, COMBOS_UNREADABLE);
  }
  await resetBranch(gh, env, branch, sha);
  await writeAliasFile(gh, env, branch, alias, id);
  const pull = await gh.request<{ html_url?: unknown }>(
    "POST",
    repoPath(env.GITHUB_OWNER, env.COMBOS_REPO, "pulls"),
    { body: { title: aliasTitle(alias, id), head: branch, base: env.COMBOS_BRANCH, body }, expect: [201, 422] },
  );
  const proposed =
    pull.status === 201 && typeof pull.data?.html_url === "string"
      ? { id, pr_url: pull.data.html_url }
      : await pendingAliasRequest(gh, env, alias);
  if (proposed === null || proposed.id === null) {
    logError("alias_pull_failed", { alias, status: pull.status });
    throw new ApiFailure(502, "could not open the alias request; try again later");
  }
  if (!(await writeAliasFile(gh, env, branch, alias, proposed.id))) {
    logError("alias_branch_conflict", { alias, combo: proposed.id });
    throw new ApiFailure(502, "could not open the alias request; try again later");
  }
  if (proposed.id !== id) {
    throw new ApiFailure(409, `alias ${alias} is already requested for another combo`);
  }
  return proposed.pr_url;
}

/** Alias files on the combos branch with their blob ids. */
export async function aliasFiles(gh: GitHub, env: Env): Promise<AliasFile[]> {
  const path = onBranch(contentsPath(env, ALIASES_DIR), env.COMBOS_BRANCH);
  const listing = await gh.request<unknown>("GET", path, { expect: [200, 404] });
  if (listing.status === 404 || !Array.isArray(listing.data)) {
    return [];
  }
  const files: AliasFile[] = [];
  for (const entry of listing.data as DirectoryEntry[]) {
    const name = typeof entry.name === "string" ? ALIAS_FILE_RE.exec(entry.name)?.[1] : undefined;
    if (entry.type === "file" && name !== undefined && ALIAS_RE.test(name) && typeof entry.sha === "string") {
      files.push({ name, sha: entry.sha });
    }
  }
  return files;
}

/**
 * Approved aliases of a combo. Alias files have canonical content, so the files that
 * point to `id` are exactly those whose blob id equals that of `aliasFileText(id)`.
 */
export async function approvedAliases(files: readonly AliasFile[], id: string): Promise<string[]> {
  const expected = await gitBlobSha(aliasFileText(id));
  return files
    .filter((file) => file.sha === expected)
    .map((file) => file.name)
    .sort();
}

/** Aliases proposed by the open pull requests this service opened. */
export async function aliasRequests(gh: GitHub, env: Env): Promise<AliasRequest[]> {
  const pulls = await openPulls(gh, env);
  return pulls.map((pull) => proposal(env, pull)).filter((proposed): proposed is AliasRequest => proposed !== null);
}

export function pendingAliases(requests: readonly AliasRequest[], id: string): PendingAlias[] {
  return requests.filter((request) => request.id === id).map(({ name, pr_url }) => ({ name, pr_url }));
}
