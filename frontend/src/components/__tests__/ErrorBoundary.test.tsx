import { afterEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ErrorBoundary } from '../ErrorBoundary';

// Cycle 1 Finding #2 — Boundary fallback was previously untested. These tests
// pin (a) the throw → fallback handoff (role="alert" + error.message visible)
// and (b) the soft-recovery path (Try again → re-render of children).

function Boom({ shouldThrow }: { shouldThrow: boolean }) {
  if (shouldThrow) throw new Error('synthetic-failure');
  return <div>recovered</div>;
}

// React logs caught errors via `console.error`. Suppress to keep test output
// quiet — restored in afterEach so other tests' errors are still visible.
let consoleErrorSpy: ReturnType<typeof vi.spyOn>;

describe('ErrorBoundary', () => {
  afterEach(() => {
    consoleErrorSpy?.mockRestore();
  });

  it('renders the fallback markup with role=alert and the error message when a child throws', () => {
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    render(
      <ErrorBoundary>
        <Boom shouldThrow />
      </ErrorBoundary>,
    );

    const fallback = screen.getByRole('alert');
    expect(fallback).toBeInTheDocument();
    expect(fallback).toHaveTextContent(/something went wrong/i);
    expect(screen.getByText('synthetic-failure')).toBeInTheDocument();
    // Both recovery buttons are present.
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /reload page/i })).toBeInTheDocument();
  });

  it('recovers via "Try again": clears the error and re-renders children when they no longer throw', async () => {
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const user = userEvent.setup();

    // Stateful test wrapper: a button outside the boundary flips the
    // throw-flag, then we click Try again to reset the boundary.
    function Harness() {
      const [shouldThrow, setShouldThrow] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setShouldThrow(false)}>flip</button>
          <ErrorBoundary>
            <Boom shouldThrow={shouldThrow} />
          </ErrorBoundary>
        </>
      );
    }

    render(<Harness />);

    // Fallback is shown initially.
    expect(screen.getByRole('alert')).toBeInTheDocument();

    // Flip the prop in parent state first (triggers a re-render attempt that
    // would still throw, *but* the boundary keeps the fallback because its
    // error state is still set). Then Try again resets the boundary; on the
    // next render Boom sees shouldThrow=false and renders 'recovered'.
    await user.click(screen.getByRole('button', { name: /flip/i }));
    await user.click(screen.getByRole('button', { name: /try again/i }));

    expect(screen.getByText('recovered')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('uses a custom fallback when provided', () => {
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const customFallback = (error: Error, reset: () => void) => (
      <div>
        <span>custom-fallback: {error.message}</span>
        <button type="button" onClick={reset}>custom-reset</button>
      </div>
    );

    render(
      <ErrorBoundary fallback={customFallback}>
        <Boom shouldThrow />
      </ErrorBoundary>,
    );

    expect(screen.getByText(/custom-fallback: synthetic-failure/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /custom-reset/i })).toBeInTheDocument();
    // Default fallback shouldn't be present.
    expect(screen.queryByRole('button', { name: /reload page/i })).not.toBeInTheDocument();
  });
});
