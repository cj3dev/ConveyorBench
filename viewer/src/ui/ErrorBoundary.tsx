import { Component, type ReactNode } from 'react';

/**
 * The page's last line of defence: if a component throws while rendering (a value from a replay that no screen expected),
 * say so and offer the way back, instead of leaving a blank page. The message is shown as text.
 */
export class ErrorBoundary extends Component<{ children: ReactNode }, { message: string | null }> {
  override state: { message: string | null } = { message: null };

  static getDerivedStateFromError(error: unknown): { message: string } {
    return { message: error instanceof Error ? error.message : String(error) };
  }

  override render(): ReactNode {
    if (this.state.message === null) return this.props.children;
    return (
      <div className="overlay" data-testid="page-error" role="alert">
        <div className="card loading">
          <h2 className="fail">This page could not be shown</h2>
          <p className="bad">{this.state.message}</p>
          <a className="btn" href={typeof location === 'undefined' ? '.' : location.pathname}>Back to gallery</a>
        </div>
      </div>
    );
  }
}
