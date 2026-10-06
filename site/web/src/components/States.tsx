import type { ComponentChildren } from "preact";
import type { ApiFailure } from "../api";
import { Icon } from "./Icon";
import { Mark } from "./Mark";

export function Skeleton({ lines = 3, label }: { lines?: number; label: string }) {
  return (
    <div class="skeleton" role="status" aria-label={label}>
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} class="skeleton__line" data-variant={i % 3} />
      ))}
    </div>
  );
}

export function EmptyState({
  title,
  children,
  action,
}: {
  title: string;
  children?: ComponentChildren;
  action?: ComponentChildren;
}) {
  return (
    <div class="empty">
      <Mark size={40} class="mark--outline" />
      <p class="empty__title">{title}</p>
      {children && <div class="empty__body">{children}</div>}
      {action && <div class="empty__action">{action}</div>}
    </div>
  );
}

export function ErrorState({
  title,
  error,
  onRetry,
}: {
  title: string;
  error: ApiFailure;
  onRetry?: () => void;
}) {
  return (
    <div class="error-state" role="alert">
      <Icon name="alert" size={20} />
      <div>
        <p class="error-state__title">{title}</p>
        <p class="error-state__body">{error.message}</p>
        {onRetry && (
          <button type="button" class="btn btn--quiet btn--small" onClick={onRetry}>
            <Icon name="refresh" size={16} />
            Try again
          </button>
        )}
      </div>
    </div>
  );
}
