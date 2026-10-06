import { comboId } from "../shared/spec";
import type { AliasStatus, Branch, BuildDispatch, ComboRequestResponse, Spec, Target } from "../shared/types";
import { BUILDER_PERMISSIONS, COMBOS_PERMISSIONS, repoClient } from "./app";
import { dispatchBuild } from "./builds";
import { aliasPullBody, approvedAliasTarget, pendingAliasRequest, proposeAlias, saveCombo } from "./combos";
import { branchNames, branchVersions, hasName } from "./data";
import { isAllowedOrigin, requestsEnabled, type Env } from "./env";
import type { GitHub } from "./github";
import { ApiFailure, jsonResponse, logError, NO_STORE, readBoundedText } from "./http";
import { comboImages } from "./images";
import { clientKey, enforceLimits } from "./limits";
import { checkDailyLimit, countNewCombo, newComboCounter } from "./quota";
import { forgetStatus } from "./status";
import { verifyTurnstile } from "./turnstile";
import { parseComboRequest } from "./validate";

const MAX_BODY_BYTES = 16 * 1024;
const MAX_LISTED_UNKNOWN = 10;

type AliasPlan =
  | { name: string; state: "approved" }
  | { name: string; state: "pending"; pr_url: string }
  | { name: string; state: "new" };

function checkHeaders(request: Request, env: Env): void {
  if (!isAllowedOrigin(env, request.headers.get("origin"))) {
    throw new ApiFailure(403, "origin not allowed");
  }
  const type = request.headers.get("content-type") ?? "";
  if (type.split(";")[0]?.trim().toLowerCase() !== "application/json") {
    throw new ApiFailure(415, "content type must be application/json");
  }
}

/** Every package must be installable on every requested branch, and bioc2u must exist there. */
async function checkAvailability(
  env: Env,
  ctx: ExecutionContext,
  origin: string,
  spec: Spec,
  targets: readonly Target[],
): Promise<void> {
  const branches = [...new Set(targets.map((t) => t.branch))];
  const indexes = await Promise.all(branches.map((branch) => branchNames(env, ctx, origin, branch)));
  const byBranch = new Map<Branch, (typeof indexes)[number]>(branches.map((branch, i) => [branch, indexes[i]!]));
  for (const target of targets) {
    if (target.variant === "bioc2u" && !byBranch.get(target.branch)?.bioc2u) {
      throw new ApiFailure(400, `bioc2u images are not available for ${target.branch}`);
    }
  }
  for (const branch of branches) {
    const names = byBranch.get(branch)?.names ?? [];
    const unknown = spec.packages.map((p) => p.name).filter((name) => !hasName(names, name));
    if (unknown.length > 0) {
      const listed = unknown.slice(0, MAX_LISTED_UNKNOWN).join(", ");
      const more = unknown.length > MAX_LISTED_UNKNOWN ? ` and ${unknown.length - MAX_LISTED_UNKNOWN} more` : "";
      throw new ApiFailure(400, `not available for ${branch}: ${listed}${more}`);
    }
  }
}

/** Decides what to do with a requested alias before anything is written. */
async function planAlias(gh: GitHub, env: Env, alias: string, id: string): Promise<AliasPlan> {
  const approved = await approvedAliasTarget(gh, env, alias);
  if (approved === id) {
    return { name: alias, state: "approved" };
  }
  if (approved !== null) {
    throw new ApiFailure(409, `alias ${alias} is already used by another combo`);
  }
  const pending = await pendingAliasRequest(gh, env, alias);
  if (pending === null) {
    return { name: alias, state: "new" };
  }
  if (pending.id !== id) {
    throw new ApiFailure(409, `alias ${alias} is already requested for another combo`);
  }
  return { name: alias, state: "pending", pr_url: pending.pr_url };
}

export async function handleComboRequest(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  checkHeaders(request, env);
  const text = await readBoundedText(request, MAX_BODY_BYTES);
  if (!requestsEnabled(env)) {
    throw new ApiFailure(503, "requests are not available");
  }
  await enforceLimits([
    [env.REQUEST_LIMITER, clientKey(request)],
    [env.GLOBAL_LIMITER, "global"],
  ]);
  const input = parseComboRequest(text);
  if (!(await verifyTurnstile(env, input.turnstile, request.headers.get("cf-connecting-ip")))) {
    throw new ApiFailure(403, "verification failed; reload the page and try again");
  }
  const origin = new URL(request.url).origin;
  const [, versions] = await Promise.all([
    checkAvailability(env, ctx, origin, input.spec, input.targets),
    branchVersions(env, ctx, origin),
  ]);
  const id = await comboId(input.spec);
  const combos = await repoClient(env, env.COMBOS_REPO, COMBOS_PERMISSIONS);
  const plan = input.alias === null ? null : await planAlias(combos, env, input.alias, id);

  const counter = newComboCounter(env);
  const saved = await saveCombo(
    combos,
    env,
    id,
    input.spec,
    input.targets,
    counter === null ? undefined : () => checkDailyLimit(counter),
  );
  if (saved.created && counter !== null) {
    ctx.waitUntil(
      countNewCombo(counter).catch((error: unknown) => {
        logError("daily_count_failed", { id, error: String(error) });
      }),
    );
  }
  const build: BuildDispatch =
    saved.added.length === 0
      ? { dispatched: false, run_url: null, reason: "up_to_date" }
      : await dispatchBuild(await repoClient(env, env.BUILDER_REPO, BUILDER_PERMISSIONS), env, id, saved.added);
  await forgetStatus(origin, id, build.dispatched ? ["runs"] : []);

  let alias: AliasStatus | null = null;
  if (plan?.state === "new") {
    const images = comboImages(env, [plan.name], saved.targets, versions);
    const body = aliasPullBody(plan.name, id, input.spec, saved.targets, images);
    alias = { name: plan.name, state: "pending", pr_url: await proposeAlias(combos, env, plan.name, id, body) };
    await forgetStatus(origin, id, ["alias-requests"]);
  } else if (plan !== null) {
    alias = { name: plan.name, state: plan.state, pr_url: plan.state === "pending" ? plan.pr_url : null };
  }

  const ids = alias?.state === "approved" ? [id, alias.name] : [id];
  const response: ComboRequestResponse = {
    id,
    created: saved.created,
    targets: saved.targets,
    images: comboImages(env, ids, saved.targets, versions),
    status_url: `/c/${id}`,
    build,
    alias,
  };
  return jsonResponse(response, NO_STORE);
}
