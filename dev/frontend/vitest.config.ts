import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// 纯函数测试默认跑在 node；组件/hook 测试在文件顶部用
// `// @vitest-environment jsdom` 声明 jsdom。
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
