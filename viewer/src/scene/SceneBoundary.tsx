import { Component, type ReactNode } from "react";
export class SceneBoundary extends Component<
  { children: ReactNode },
  { error: string | null }
> {
  override state = { error: null as string | null };
  static getDerivedStateFromError(error: Error) {
    return { error: error.message };
  }
  override render() {
    if (this.state.error)
      return (
        <div className="scene-failure" role="alert">
          <strong>Scene unavailable</strong>
          <p>{this.state.error}</p>
          <p>The replay timeline and inspector remain available.</p>
        </div>
      );
    return this.props.children;
  }
}
