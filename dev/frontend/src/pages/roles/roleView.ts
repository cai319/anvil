/** 角色工坊的共享视图常量与浏览器辅助函数（与 React 解耦）。 */

export type Tab = "basic" | "instruction" | "tools" | "catalog" | "home" | "permissions" | "runtime" | "evolution";

export const TABS: { key: Tab; label: string }[] = [
  { key: "basic", label: "基本" },
  { key: "instruction", label: "指令" },
  { key: "tools", label: "工具" },
  { key: "catalog", label: "技能/MCP" },
  { key: "home", label: "主页" },
  { key: "permissions", label: "权限" },
  { key: "runtime", label: "运行时" },
  { key: "evolution", label: "演化" },
];

export const EFFORT_LABELS: Record<string, string> = {
  low: "低", medium: "中", high: "高", max: "最高",
};

// slug 会进入 agents/<slug>/ 路径、分支名与 CLI 参数；只允许 ASCII。
export const SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,63}$/;
export const SLUG_HINT = "slug 只能使用小写英文字母、数字、-、_（2-64 位，且以字母或数字开头）；"
  + "不支持中文、大写、空格或其它特殊字符。";

export async function copyText(value: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    // fall through to the legacy path
  }
  try {
    const area = document.createElement("textarea");
    area.value = value;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}
