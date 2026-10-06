import { useCallback, useEffect, useMemo, useState } from "preact/hooks";
import { ApiFailure, configResource, type Resource } from "./api";
import { DEFAULT_NAMING, type Naming } from "./lib/project";

export type Async<T> =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; error: ApiFailure };

export function dataOf<T>(state: Async<T>): T | null {
  return state.status === "ready" ? state.data : null;
}

function asFailure(error: unknown): ApiFailure {
  return error instanceof ApiFailure ? error : new ApiFailure(0, "Something went wrong while loading this page.");
}

/** Loads a shared resource; a null resource leaves the state idle. */
export function useResource<T>(resource: Resource<T> | null): Async<T> & { retry: () => void } {
  const initial = (): Async<T> => {
    if (!resource) {
      return { status: "idle" };
    }
    const data = resource.peek();
    return data === undefined ? { status: "loading" } : { status: "ready", data };
  };
  const [state, setState] = useState<Async<T>>(initial);
  const [attempt, setAttempt] = useState(0);
  const key = resource?.key ?? null;

  useEffect(() => {
    const now = initial();
    setState(now);
    if (!resource || now.status === "ready") {
      return;
    }
    let current = true;
    resource.load().then(
      (data) => current && setState({ status: "ready", data }),
      (error: unknown) => current && setState({ status: "error", error: asFailure(error) }),
    );
    return () => {
      current = false;
    };
    // Resources are interned per key.
  }, [key, attempt]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { ...state, retry };
}

export function usePrefersReducedMotion(): boolean {
  const query = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
  const [reduced, setReduced] = useState(query?.matches ?? false);
  useEffect(() => {
    if (!query) {
      return;
    }
    const update = () => setReduced(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  return reduced;
}

export function useDocumentTitle(title: string): void {
  useEffect(() => {
    document.title = title === "" ? "biocpkgcontainers" : `${title} | biocpkgcontainers`;
  }, [title]);
}

/** Image naming from the site configuration, or the built-in defaults until it loads. */
export function useNaming(): Naming {
  const config = dataOf(useResource(configResource()));
  return useMemo(() => (config ? { registry: config.registry, images: config.images } : DEFAULT_NAMING), [config]);
}
