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
  return (
    <div
      role={variant === 'error' ? 'alert' : 'status'}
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
