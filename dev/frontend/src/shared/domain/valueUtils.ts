/**
 * Small unknown-value coercion helpers shared by frontend read models.
 *
 * Kept dependency-free so both the workflow view model and its display /
 * execution helpers can reuse one implementation of the trimming/type checks.
 */

export function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

export function textOrNull(value: unknown): string | null {
  const out = text(value);
  return out || null;
}

export function numberOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function textList(value: unknown): string[] {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : [];
}
