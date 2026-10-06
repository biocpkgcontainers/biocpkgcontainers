import { useEffect, useRef, useState } from "preact/hooks";

const SCRIPT_URL = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";

interface TurnstileOptions {
  sitekey: string;
  action?: string;
  theme?: "auto" | "light" | "dark";
  size?: "normal" | "flexible" | "compact";
  callback?: (token: string) => void;
  "expired-callback"?: () => void;
  "error-callback"?: () => void;
}

interface TurnstileApi {
  render(container: HTMLElement, options: TurnstileOptions): string | undefined;
  reset(widgetId: string): void;
  remove(widgetId: string): void;
}

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

let loading: Promise<TurnstileApi> | null = null;

function loadTurnstile(): Promise<TurnstileApi> {
  if (window.turnstile) {
    return Promise.resolve(window.turnstile);
  }
  if (!loading) {
    loading = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = SCRIPT_URL;
      script.async = true;
      script.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error("turnstile missing")));
      script.onerror = () => {
        script.remove();
        loading = null;
        reject(new Error("turnstile failed to load"));
      };
      document.head.append(script);
    });
  }
  return loading;
}

type WidgetState = "loading" | "ready" | "verified" | "error";

// The flexible widget is at least 300px wide; the compact one is 150px.
const FLEXIBLE_MIN_WIDTH = 300;

/**
 * Cloudflare Turnstile in explicit render mode. `onToken` receives a token, or
 * null when it expires or fails; changing `resetKey` asks for a new token.
 */
export function Turnstile({
  sitekey,
  onToken,
  resetKey,
}: {
  sitekey: string;
  onToken: (token: string | null) => void;
  resetKey: number;
}) {
  const root = useRef<HTMLDivElement>(null);
  const container = useRef<HTMLDivElement>(null);
  const widget = useRef<string | undefined>(undefined);
  const callback = useRef(onToken);
  callback.current = onToken;
  const [state, setState] = useState<WidgetState>("loading");

  useEffect(() => {
    let active = true;
    loadTurnstile().then(
      (api) => {
        if (!active || !container.current) {
          return;
        }
        const width = root.current?.clientWidth ?? 0;
        widget.current = api.render(container.current, {
          sitekey,
          action: "request",
          theme: "auto",
          size: width >= FLEXIBLE_MIN_WIDTH ? "flexible" : "compact",
          callback: (token) => {
            setState("verified");
            callback.current(token);
          },
          "expired-callback": () => {
            setState("ready");
            callback.current(null);
          },
          "error-callback": () => {
            setState("error");
            callback.current(null);
          },
        });
        setState("ready");
      },
      () => active && setState("error"),
    );
    return () => {
      active = false;
      if (widget.current !== undefined) {
        window.turnstile?.remove(widget.current);
        widget.current = undefined;
      }
    };
  }, [sitekey]);

  useEffect(() => {
    if (resetKey > 0 && widget.current !== undefined) {
      callback.current(null);
      setState("ready");
      window.turnstile?.reset(widget.current);
    }
  }, [resetKey]);

  return (
    <div ref={root} class="turnstile" data-state={state}>
      <div ref={container} class="turnstile__widget" />
      {state === "loading" && <p class="turnstile__note">Loading the verification check.</p>}
      {state === "error" && (
        <p class="turnstile__note turnstile__note--error" role="alert">
          The verification check could not run. Reload the page, or allow challenges.cloudflare.com if a content blocker
          is active.
        </p>
      )}
    </div>
  );
}
