import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// 前端以 node 环境的纯函数 / React 服务端渲染测试为主，不做浏览器 E2E。
// 组件/hook 交互测试在文件顶部用 `// @vitest-environment jsdom` 声明 jsdom（#489）。
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
});
