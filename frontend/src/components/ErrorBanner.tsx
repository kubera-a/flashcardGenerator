import type { ReactNode } from 'react';

// Minimal inline banner for surfacing recoverable errors and successes from
// API mutations. Picked over a toast lib to avoid adding a dependency for what
// is essentially a styled <div>; a toast lib can replace this without changing
// callers if push notifications become important.
//
// Usage:
//   <ErrorBanner message={err} variant="error" onDismiss={() => setErr(null)} />

export type BannerVariant = 'error' | 'success' | 'info';

interface Props {
  message: ReactNode;
  variant?: BannerVariant;
  onDismiss?: () => void;
}

export function ErrorBanner({ message, variant = 'error', onDismiss }: Props) {
  if (!message) return null;
  // Cycle 1 Finding #3 — explicit `aria-live` and `aria-atomic` belt-and-braces
  // the implicit values from `role`. Some screen-reader / browser combos honor
  // one but not the other; `aria-atomic="true"` ensures the *full* message is
  // re-announced when `message` changes (not just the diff).
  return (
    <div
      role={variant === 'error' ? 'alert' : 'status'}
      aria-live={variant === 'error' ? 'assertive' : 'polite'}
      aria-atomic="true"
      className={`error-banner error-banner--${variant}`}
    >
      <span className="error-banner__message">{message}</span>
      {onDismiss && (
        <button
          type="button"
          className="error-banner__dismiss"
          aria-label="Dismiss"
          onClick={onDismiss}
        >
          &times;
        </button>
      )}
    </div>
  );
}
