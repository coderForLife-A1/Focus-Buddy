import { AlertTriangle, Loader2, X } from "lucide-react";
import { BTN_PRIMARY, SEMANTIC_STATUS_STYLES } from "../lib/uiTheme";

export function InlineSpinner({ label = "Loading..." }) {
  return (
    <div className="inline-flex items-center gap-2 text-sm text-zinc-400" role="status" aria-live="polite">
      <Loader2 className="h-4 w-4 animate-spin text-sky-300" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function SkeletonGrid({ count = 4, columns = "sm:grid-cols-2 lg:grid-cols-4" }) {
  return (
    <div className={`grid gap-3 ${columns}`} aria-busy="true" aria-label="Loading content">
      {Array.from({ length: count }).map((_, index) => (
        <div
          key={index}
          className="h-20 animate-pulse rounded-2xl border border-white/10 bg-white/5"
        />
      ))}
    </div>
  );
}

export function ErrorBanner({ message, onDismiss, className = "" }) {
  if (!message) return null;
  return (
    <div
      role="alert"
      className={`flex items-start justify-between gap-3 rounded-2xl border px-4 py-3 text-sm ${SEMANTIC_STATUS_STYLES.error} ${className}`}
    >
      <div className="flex items-start gap-2.5">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-300" aria-hidden="true" />
        <span>{message}</span>
      </div>
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss error"
          className="rounded-lg p-1 text-rose-200/80 transition hover:bg-rose-400/20 hover:text-rose-100"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}

export function EmptyStateCard({
  title,
  description,
  actionLabel,
  onAction,
  className = "",
}) {
  return (
    <div
      className={`flex flex-col items-start justify-between gap-3 rounded-2xl border border-dashed border-white/15 bg-white/[0.02] p-5 sm:flex-row sm:items-center ${className}`}
    >
      <div>
        <p className="text-sm font-medium text-zinc-200">{title}</p>
        {description ? <p className="mt-1 text-xs text-zinc-400">{description}</p> : null}
      </div>
      {actionLabel && onAction ? (
        <button type="button" onClick={onAction} className={`${BTN_PRIMARY} shrink-0`}>
          {actionLabel}
        </button>
      ) : null}
    </div>
  );
}
