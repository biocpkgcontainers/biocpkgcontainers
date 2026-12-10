import type {
  ApiErrorCode,
  Branch,
  ComboRequest,
  ComboRequestResponse,
  ComboResponse,
  ConfigResponse,
  DepsIndex,
  ImageAvailability,
  MetaIndex,
  PackageIndex,
} from "../../src/shared/types";

export class ApiFailure extends Error {
  override name = "ApiFailure";

  constructor(
    readonly status: number,
    message: string,
    readonly code: ApiErrorCode | null = null,
  ) {
    super(message);
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function errorMessage(body: unknown): string | null {
  if (isRecord(body) && isRecord(body.error) && typeof body.error.message === "string") {
    return body.error.message;
  }
  return null;
}

function errorCode(body: unknown): ApiErrorCode | null {
  return isRecord(body) && isRecord(body.error) && body.error.code === "daily_limit" ? "daily_limit" : null;
}

async function requestJson(url: string, init?: RequestInit): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(url, { ...init, headers: { accept: "application/json", ...init?.headers } });
  } catch {
    throw new ApiFailure(0, "The site could not be reached. Check your connection and try again.");
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    if (response.ok) {
      throw new ApiFailure(response.status, "The server sent a response that could not be read.");
    }
  }
  if (!response.ok) {
    throw new ApiFailure(
      response.status,
      errorMessage(body) ?? `The request failed with status ${response.status}.`,
      errorCode(body),
    );
  }
  return body;
}

function shaped<T>(value: unknown, valid: (value: Record<string, unknown>) => boolean, what: string): T {
  if (!isRecord(value) || !valid(value)) {
    throw new ApiFailure(200, `The ${what} has an unexpected format.`);
  }
  return value as T;
}

/** A JSON document fetched once and shared across the app; a failed fetch is retried on the next load. */
export interface Resource<T> {
  key: string;
  load(): Promise<T>;
  peek(): T | undefined;
}

const resources = new Map<string, Resource<unknown>>();

function resource<T>(url: string, parse: (body: unknown) => T): Resource<T> {
  const existing = resources.get(url) as Resource<T> | undefined;
  if (existing) {
    return existing;
  }
  let pending: Promise<T> | null = null;
  let value: T | undefined;
  const created: Resource<T> = {
    key: url,
    load() {
      if (!pending) {
        pending = requestJson(url).then(parse);
        pending.then(
          (data) => {
            value = data;
          },
          () => {
            pending = null;
          },
        );
      }
      return pending;
    },
    peek: () => value,
  };
  resources.set(url, created);
  return created;
}

export function configResource(): Resource<ConfigResponse> {
  return resource("/api/config", (body) =>
    shaped<ConfigResponse>(body, (v) => typeof v.registry === "string" && isRecord(v.images), "site configuration"),
  );
}

export function metaResource(): Resource<MetaIndex> {
  return resource("/api/packages/meta.json", (body) =>
    shaped<MetaIndex>(body, (v) => isRecord(v.branches), "branch list"),
  );
}

export function indexResource(branch: Branch): Resource<PackageIndex> {
  return resource(`/api/packages/index-${branch}.json`, (body) =>
    shaped<PackageIndex>(body, (v) => Array.isArray(v.repos) && Array.isArray(v.packages), "package index"),
  );
}

export function depsResource(branch: Branch): Resource<DepsIndex> {
  return resource(`/api/packages/deps-${branch}.json`, (body) =>
    shaped<DepsIndex>(body, (v) => Array.isArray(v.strong) && Array.isArray(v.suggests), "dependency index"),
  );
}

/** Whether an image can be pulled without signing in, checked once per page load. */
export function imageResource(ref: string): Resource<ImageAvailability> {
  return resource(`/api/images?ref=${encodeURIComponent(ref)}`, (body) =>
    shaped<ImageAvailability>(body, (v) => typeof v.available === "boolean", "image status"),
  );
}

export async function getCombo(id: string, signal?: AbortSignal): Promise<ComboResponse> {
  const body = await requestJson(`/api/combos/${encodeURIComponent(id)}`, { signal });
  return shaped<ComboResponse>(
    body,
    (v) => typeof v.id === "string" && isRecord(v.spec) && Array.isArray(v.images) && Array.isArray(v.runs),
    "combination",
  );
}

export async function postRequest(request: ComboRequest): Promise<ComboRequestResponse> {
  const body = await requestJson("/api/requests", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(request),
  });
  return shaped<ComboRequestResponse>(
    body,
    (v) => typeof v.id === "string" && Array.isArray(v.images) && isRecord(v.build),
    "request result",
  );
}
