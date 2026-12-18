/**
 * 交付件打开动作：任务交付件页与 finding 关联产物区共用。
 *
 * file 类走鉴权端点取 blob，并拦截会执行脚本的类型；url 类只允许 http(s)。
 */
import { api } from "../../../app/api";
import { isSafeDeliverablePreview } from "./deliverablesView";

export const UNSAFE_PREVIEW_MESSAGE =
  "该文件类型不支持内嵌打开（可能执行脚本），请复制路径后用本地工具查看";

/** 只允许 http(s) 链接在新窗口打开，避免 javascript: 等协议被执行。 */
export function openSafeUrl(url: string | null | undefined): void {
  if (!url || !/^https?:\/\//i.test(url)) return;
  window.open(url, "_blank", "noopener,noreferrer");
}

/**
 * 通过鉴权端点读取 file 类交付件并在新窗口预览。
 *
 * 不能内嵌预览的主动内容类型直接抛错，由调用方展示提示。
 */
export async function openDeliverableFile(
  taskId: string, deliverableId: string,
): Promise<void> {
  const blob = await api.openDeliverableFile(taskId, deliverableId);
  if (!isSafeDeliverablePreview(blob.type)) throw new Error(UNSAFE_PREVIEW_MESSAGE);
  const url = URL.createObjectURL(blob);
  window.open(url, "_blank", "noopener,noreferrer");
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export function copyText(ref: string): void {
  void navigator.clipboard?.writeText(ref).catch(() => {});
}
