import { defineConfig } from "vitest/config";

// 前端以 node 环境的纯函数 / React 服务端渲染测试为主，不做浏览器 E2E。
export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
});
