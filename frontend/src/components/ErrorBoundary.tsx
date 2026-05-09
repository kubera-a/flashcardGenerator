import { Component, type ErrorInfo, type ReactNode } from 'react';

// React 19 still does not provide a hook-based error boundary; the official
// recommendation is a class component implementing `getDerivedStateFromError`
// + `componentDidCatch`. Using a plain class here (rather than pulling in
// `react-error-boundary`) keeps the dependency surface small.

interface Props {
  children: ReactNode;
  fallback?: (error: Error, reset: () => void) => ReactNode;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // Surface to console; in a hosted environment this is where we'd
    // call out to a logging endpoint instead.
    console.error('ErrorBoundary caught:', error, info.componentStack);
  }

  reset = (): void => {
    this.setState({ error: null });
  };

  render(): ReactNode {
    const { error } = this.state;
    if (error) {
      if (this.props.fallback) {
        return this.props.fallback(error, this.reset);
      }
      // Two recovery paths (Cycle 1 Finding #2):
      //   "Try again" — soft recover; re-mounts children. Best for transient
      //   render errors (stale prop, mid-flight cache invalidation).
      //   "Reload page" — hard escape hatch when in-memory state is wedged.
      // Default to soft so users don't lose react-query cache / form drafts.
      return (
        <div role="alert" className="error-boundary-fallback">
          <h2>Something went wrong</h2>
          <p className="error-boundary-fallback__message">{error.message}</p>
          <div className="error-boundary-fallback__actions">
            <button
              type="button"
              className="btn btn-primary"
              onClick={this.reset}
            >
              Try again
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => window.location.reload()}
            >
              Reload page
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
