import { noteDiagnostic } from "../api/frontendMetrics";
import { Component, type ErrorInfo, type ReactNode } from "react";
import { boundaryErrorMessage, shouldResetBoundary } from "./errorBoundaryModel";

/**
 * Keeps the application shell alive when a render throws.
 *
 * - `level="top"` wraps <App />: a crash still shows a retry card instead of a
 *   blank page.
 * - `level="page"` wraps the routed page: the sidebar/header stay mounted and
 *   only the page body is replaced, so navigation keeps working.
 */
export class ErrorBoundary extends Component<
  { children: ReactNode; level?: "top" | "page"; resetKey?: unknown },
  { error: unknown }
> {
  state: { error: unknown } = { error: null };

  static getDerivedStateFromError(error: unknown) {
    return { error };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    noteDiagnostic("render_failed");
    console.error("[anvil] error boundary caught a render error", error, info.componentStack);
  }

  componentDidUpdate(previous: { resetKey?: unknown }) {
    // 切换路由/任务后自动恢复，避免上一次崩溃永久占住页面。
    if (this.state.error !== null && shouldResetBoundary(previous.resetKey, this.props.resetKey)) {
      this.setState({ error: null });
    }
  }

  private reset = () => this.setState({ error: null });

  render() {
    if (this.state.error === null) return this.props.children;
    const message = boundaryErrorMessage(this.state.error);
    if (this.props.level === "top") {
      return (
        <div className="session" style={{ maxWidth: 640, margin: "12vh auto" }}>
          <div className="card" role="alert">
            <h1>Anvil 页面出错</h1>
            <p className="error">{message}</p>
            <div className="card-actions">
              <button className="primary" onClick={this.reset}>重试</button>
              <button onClick={() => window.location.reload()}>刷新页面</button>
            </div>
          </div>
        </div>
      );
    }
    return (
      <div className="panel-error" role="alert">
        <p className="error">此页面渲染出错：{message}</p>
        <button type="button" onClick={this.reset}>重试</button>
      </div>
    );
  }
}
