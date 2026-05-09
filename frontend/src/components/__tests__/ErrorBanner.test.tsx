import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ErrorBanner } from '../ErrorBanner';

// Cycle 1 Finding #3 — pin the accessibility contract for ErrorBanner: the
// `role` and explicit `aria-live`/`aria-atomic` attributes must match the
// variant. A future "let's just always use role=status" refactor would
// regress error-announcement urgency; this test catches that.

describe('ErrorBanner', () => {
  it('renders an error variant with role=alert and aria-live=assertive', () => {
    render(<ErrorBanner message="something broke" variant="error" />);
    const banner = screen.getByRole('alert');
    expect(banner).toHaveTextContent('something broke');
    expect(banner).toHaveAttribute('aria-live', 'assertive');
    expect(banner).toHaveAttribute('aria-atomic', 'true');
    expect(banner).toHaveClass('error-banner--error');
  });

  it('renders a success variant with role=status and aria-live=polite', () => {
    render(<ErrorBanner message="all good" variant="success" />);
    const banner = screen.getByRole('status');
    expect(banner).toHaveTextContent('all good');
    expect(banner).toHaveAttribute('aria-live', 'polite');
    expect(banner).toHaveAttribute('aria-atomic', 'true');
    expect(banner).toHaveClass('error-banner--success');
  });

  it('renders an info variant with role=status and aria-live=polite', () => {
    render(<ErrorBanner message="heads up" variant="info" />);
    const banner = screen.getByRole('status');
    expect(banner).toHaveAttribute('aria-live', 'polite');
    expect(banner).toHaveClass('error-banner--info');
  });

  it('returns null for falsy message (no banner shown)', () => {
    const { container } = render(<ErrorBanner message="" variant="error" />);
    expect(container.firstChild).toBeNull();
  });

  it('fires onDismiss when the dismiss button is clicked', async () => {
    const user = userEvent.setup();
    const onDismiss = vi.fn();
    render(<ErrorBanner message="ephemeral" variant="info" onDismiss={onDismiss} />);

    await user.click(screen.getByRole('button', { name: /dismiss/i }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it('omits the dismiss button when onDismiss is not provided', () => {
    render(<ErrorBanner message="permanent" variant="error" />);
    expect(screen.queryByRole('button', { name: /dismiss/i })).not.toBeInTheDocument();
  });
});
