import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { groupRefs } from "../lib/naming";
import { PullCommand } from "./Copy";

/** Label line of a target, with an optional status next to the label. */
export function TargetHead({ label, status, children }: { label: string; status?: ComponentChildren; children?: ComponentChildren }) {
  return (
    <div class="target-image__head">
      <div class="target-image__title">
        <p class="target-image__label">{label}</p>
        {status}
      </div>
      {children}
    </div>
  );
}

function tagOf(ref: string): string {
  return ref.slice(ref.lastIndexOf(":") + 1);
}

/**
 * Pull command for one target, with switches between the names (an id and its aliases)
 * and the tags it is published under.
 */
export function TargetImage({
  label,
  refs,
  status,
  children,
}: {
  label: string;
  refs: readonly string[];
  status?: ComponentChildren;
  /** Shown below the pull command. */
  children?: ComponentChildren;
}) {
  const [selectedGroup, setSelectedGroup] = useState(0);
  const [selectedTag, setSelectedTag] = useState<string | null>(null);
  const groups = groupRefs(refs);
  const group = groups[Math.min(selectedGroup, groups.length - 1)];
  if (group === undefined) {
    return null;
  }
  const current = group.refs.find((ref) => tagOf(ref) === selectedTag) ?? group.refs[0]!;
  return (
    <div class="target-image">
      <TargetHead label={label} status={status}>
        {(groups.length > 1 || group.refs.length > 1) && (
          <div class="target-image__switches">
            {groups.length > 1 && (
              <div class="tag-switch" role="group" aria-label={`Name for ${label}`}>
                {groups.map((option) => (
                  <button
                    key={option.name}
                    type="button"
                    class="tag-switch__option"
                    aria-pressed={option === group}
                    onClick={() => setSelectedGroup(groups.indexOf(option))}
                  >
                    {option.name}
                  </button>
                ))}
              </div>
            )}
            {group.refs.length > 1 && (
              <div class="tag-switch" role="group" aria-label={`Tag for ${label}`}>
                {group.refs.map((ref) => (
                  <button
                    key={ref}
                    type="button"
                    class="tag-switch__option"
                    aria-pressed={ref === current}
                    onClick={() => setSelectedTag(tagOf(ref))}
                  >
                    {tagOf(ref)}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </TargetHead>
      <PullCommand imageRef={current} />
      {children}
    </div>
  );
}
