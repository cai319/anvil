/** 构建期注入的人类 token（VITE_ANVIL_TOKEN）。单独成模块便于测试替换。 */
export const ENV_TOKEN: string =
  (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_ANVIL_TOKEN || "";
