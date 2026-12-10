import { enableWorkflows } from "./builds";
import { handleImageAvailability } from "./availability";
import { handleConfig } from "./config";
import { dataFile, isDataFile } from "./data";
import { appConfigured, type Env } from "./env";
import { ApiFailure, failureResponse, logError } from "./http";
import { handleComboRequest } from "./requests";
import { handleComboStatus } from "./status";

export type { Env } from "./env";

const READ_METHODS = ["GET", "HEAD"] as const;
const PACKAGE_FILE_RE = /^\/api\/packages\/([^/]+)$/;
const COMBO_RE = /^\/api\/combos\/([^/]+)$/;

function allow(request: Request, methods: readonly string[]): void {
  if (!methods.includes(request.method)) {
    throw new ApiFailure(405, "method not allowed", { allow: methods.join(", ") });
  }
}

async function route(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  if (path === "/api/config") {
    allow(request, READ_METHODS);
    return handleConfig(env);
  }
  if (path === "/api/images") {
    allow(request, READ_METHODS);
    return handleImageAvailability(request, env, ctx);
  }
  if (path === "/api/requests") {
    allow(request, ["POST"]);
    return handleComboRequest(request, env, ctx);
  }
  const file = PACKAGE_FILE_RE.exec(path)?.[1];
  if (file !== undefined) {
    allow(request, READ_METHODS);
    if (!isDataFile(file)) {
      throw new ApiFailure(404, "not found");
    }
    return dataFile(env, ctx, url.origin, file);
  }
  const id = COMBO_RE.exec(path)?.[1];
  if (id !== undefined) {
    allow(request, READ_METHODS);
    return handleComboStatus(request, env, ctx, id);
  }
  throw new ApiFailure(404, "not found");
}

export default {
  async fetch(request, env, ctx) {
    if (!new URL(request.url).pathname.startsWith("/api/")) {
      return env.ASSETS.fetch(request);
    }
    try {
      return await route(request, env, ctx);
    } catch (error) {
      if (error instanceof ApiFailure) {
        return failureResponse(error);
      }
      logError("unhandled", { error: error instanceof Error ? (error.stack ?? error.message) : String(error) });
      return failureResponse(new ApiFailure(503, "temporarily unavailable; try again later"));
    }
  },

  async scheduled(_controller, env, ctx) {
    if (!appConfigured(env)) {
      return;
    }
    ctx.waitUntil(
      enableWorkflows(env).catch((error: unknown) => {
        logError("enable_workflows_failed", { error: String(error) });
      }),
    );
  },
} satisfies ExportedHandler<Env>;
