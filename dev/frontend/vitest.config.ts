import { defineConfig } from "vitest/config";

// 前端只测纯函数（选择器/解析/状态映射），不做组件级测试。
export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
  },
});
