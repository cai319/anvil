import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./shared/ui/ErrorBoundary";
import { installAssetRecovery } from "./assetRecovery";
import {
  installRequestTimingDebug,
  markFirstLoadStarted,
  setRequestTimingEnabled,
} from "./shared/api/requestTiming";
import { startFrontendChainReporting } from "./shared/api/frontendMetrics";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/pages.css";
import "./styles/components.css";
import "./styles/components-detail.css";
import "./styles/layout.css";
import "./styles/type-scale.css";
import "./styles/type-scale-panels.css";
import "./styles/knowledge-detail.css";
import "./styles/finding-detail.css";
import "./styles/quality-reviews.css";
import "./styles/inbox.css";
import "./styles/workbench.css";
import "./styles/ledger.css";
import "./styles/appearance.css";
import "./styles/refresh.css";

installAssetRecovery();

// v1.70 M0：仅开发构建启用 __anvilPerf（请求数 / 首屏计时），生产默认关闭。
// 计数从首屏启动开始，控制台用 __anvilPerf.markFirstLoadReady() / stats() 取值。
if (import.meta.env.DEV) {
  installRequestTimingDebug();
  setRequestTimingEnabled(true);
  markFirstLoadStarted();
}

// #491: periodically report frontend request-chain deltas to /system/metrics.
startFrontendChainReporting();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary level="top">
      <App />
    </ErrorBoundary>
  </StrictMode>
);
