import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { installAssetRecovery } from "./assetRecovery";
import {
  installRequestTimingDebug,
  markFirstLoadStarted,
  setRequestTimingEnabled,
} from "./api/requestTiming";
import { startFrontendChainReporting } from "./api/frontendMetrics";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/pages.css";
import "./styles/components.css";
import "./styles/layout.css";
import "./styles/type-scale.css";
import "./styles/knowledge-detail.css";
import "./styles/finding-detail.css";
import "./styles/inbox.css";
import "./styles/refresh.css";

installAssetRecovery();

// v1.70 M0：仅开发构建启用 __anvilPerf（请求数 / 首屏计时），生产默认关闭。
// 计数从首屏启动开始，控制台用 __anvilPerf.markFirstLoadReady() / stats() 取值。
const devEnv = (import.meta as unknown as { env?: { DEV?: boolean } }).env;
if (devEnv?.DEV) {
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
