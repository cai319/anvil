/** Internal agent blocks that are parsed by the engine and must not render. */

// ```anvil-questions / ```anvil-slice-criteria (and future anvil-* fences).
const INTERNAL_FENCE =
  /```[ \t]*anvil-[a-z0-9-]+[^\n]*\r?\n?([\s\S]*?)```/gi;

// Managed prompt blocks that must never be shown as conversation text.
const PAIRED_HTML_BLOCK =
  /<!--\s*ANVIL:([A-Z0-9_]+)_START\s*-->[\s\S]*?<!--\s*ANVIL:\1_END\s*-->/gi;
const HTML_MARKER = /<!--\s*\/?ANVIL:[^>]*-->/gi;
const NAMED_HTML_BLOCK =
  /<!--\s*ANVIL:([A-Z0-9_:]+):BEGIN\s*-->[\s\S]*?<!--\s*ANVIL:\1:END\s*-->/gi;
const PLAN_MARKER = /^\s*\[anvil:[a-z-]+\]\s*/i;

/** Remove internal engine markers/blocks from user-visible text. */
export function stripInternalMarkers(text: string): string {
  return text
    .replace(PAIRED_HTML_BLOCK, "")
    .replace(NAMED_HTML_BLOCK, "")
    .replace(INTERNAL_FENCE, "")
    .replace(HTML_MARKER, "")
    .replace(PLAN_MARKER, "")
    .trim();
}

/** Backwards-compatible alias for the slice-criteria-only call sites. */
export function stripSliceCriteria(text: string): string {
  return stripInternalMarkers(text);
}
