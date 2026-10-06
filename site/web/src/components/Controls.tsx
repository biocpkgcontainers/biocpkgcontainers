import type { ComponentChildren } from "preact";
import { sourceOf } from "../lib/search";
import { Icon } from "./Icon";

export function Switch({
  checked,
  label,
  name,
  onChange,
  describedBy,
}: {
  checked: boolean;
  label: string;
  /** Accessible name when `label` alone is ambiguous; it starts with `label`. */
  name?: string;
  onChange: (checked: boolean) => void;
  describedBy?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      class="switch"
      aria-checked={checked}
      aria-label={name}
      aria-describedby={describedBy}
      onClick={() => onChange(!checked)}
    >
      <span class="switch__track" aria-hidden="true">
        <span class="switch__thumb" />
      </span>
      <span class="switch__label">{label}</span>
    </button>
  );
}

const REPO_LABELS: Record<string, string> = {
  BioCsoft: "Bioc software",
  BioCann: "Bioc annotation",
  BioCexp: "Bioc experiment",
  BioCworkflows: "Bioc workflow",
  BioCbooks: "Bioc book",
  CRAN: "CRAN",
};

export function repoLabel(repo: string | undefined): string {
  return repo ? (REPO_LABELS[repo] ?? repo) : "Unknown source";
}

export function RepoBadge({ repo }: { repo: string | undefined }) {
  return (
    <span class="badge" data-source={sourceOf(repo)}>
      {repoLabel(repo)}
    </span>
  );
}

export type Tone = "neutral" | "accent" | "highlight" | "danger" | "running";

export function Chip({ tone = "neutral", children }: { tone?: Tone; children: ComponentChildren }) {
  return (
    <span class="chip" data-tone={tone}>
      {children}
    </span>
  );
}

export function Notice({
  tone = "highlight",
  id,
  children,
}: {
  tone?: "highlight" | "danger" | "info";
  id?: string;
  children: ComponentChildren;
}) {
  return (
    <p class="notice" data-tone={tone} id={id}>
      <Icon name={tone === "info" ? "info" : "alert"} size={16} />
      <span>{children}</span>
    </p>
  );
}

export function ExternalLink({ href, children, class: className }: { href: string; children: ComponentChildren; class?: string }) {
  return (
    <a class={className ? `external ${className}` : "external"} href={href} target="_blank" rel="noopener noreferrer">
      {children}
      <Icon name="external" size={14} />
      <span class="visually-hidden"> (opens in a new tab)</span>
    </a>
  );
}
