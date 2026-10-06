import { useEffect, useRef, useState } from "preact/hooks";
import { pullCommand } from "../lib/naming";
import { Icon } from "./Icon";

type CopyState = "idle" | "copied" | "failed";

async function writeClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

function selectContents(element: Element | null): void {
  const selection = window.getSelection();
  if (!element || !selection) {
    return;
  }
  const range = document.createRange();
  range.selectNodeContents(element);
  selection.removeAllRanges();
  selection.addRange(range);
}

/**
 * Copies `text`; when the clipboard is unavailable, selects `fallback` so the
 * visitor can copy it with the keyboard.
 */
export function CopyButton({ text, label, fallback }: { text: string; label: string; fallback?: () => Element | null }) {
  const [state, setState] = useState<CopyState>("idle");
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = async () => {
    const ok = await writeClipboard(text);
    if (!ok) {
      selectContents(fallback?.() ?? null);
    }
    setState(ok ? "copied" : "failed");
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState("idle"), 2000);
  };

  return (
    <button type="button" class="copy" data-state={state} onClick={copy} aria-label={label}>
      <Icon name={state === "copied" ? "check" : "copy"} size={16} />
      <span class="copy__text" aria-hidden="true">
        {state === "copied" ? "Copied" : state === "failed" ? "Selected" : "Copy"}
      </span>
      <span class="visually-hidden" role="status">
        {state === "copied" ? "Copied to the clipboard" : state === "failed" ? "Copy is blocked; the text is selected" : ""}
      </span>
    </button>
  );
}

/** A shell command with a copy button; the prompt glyph is not part of the copied text. */
export function Command({ command, label }: { command: string; label: string }) {
  const code = useRef<HTMLElement>(null);
  return (
    <div class="command">
      <code ref={code} class="command__text">
        {command}
      </code>
      <CopyButton text={command} label={label} fallback={() => code.current} />
    </div>
  );
}

/** `docker pull` line for an image reference; references that are not plain tags show as text only. */
export function PullCommand({ imageRef }: { imageRef: string }) {
  const command = pullCommand(imageRef);
  if (command === null) {
    return <code class="ref">{imageRef}</code>;
  }
  return <Command command={command} label={`Copy docker pull command for ${imageRef}`} />;
}

/** An image reference with a copy button. */
export function RefLine({ imageRef }: { imageRef: string }) {
  const code = useRef<HTMLElement>(null);
  return (
    <div class="ref-line">
      <code ref={code} class="ref">
        {imageRef}
      </code>
      <CopyButton text={imageRef} label={`Copy image reference ${imageRef}`} fallback={() => code.current} />
    </div>
  );
}
