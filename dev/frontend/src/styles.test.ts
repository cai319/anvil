// @ts-nocheck -- source scan needs node:fs; frontend tsconfig has no @types/node.
import { readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = resolve(process.cwd(), "src");
const STYLES = join(SRC, "styles");
/** Budget keeps any single stylesheet reviewable and lazily bounded. */
const MAX_CSS_LINES = 3200;

function normalize(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

function maskComments(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, (match) => match.replace(/[^\n\r]/g, " "));
}

interface RuleOccurrence {
  file: string;
  selector: string;
  body: string;
  context: string[];
}

/** Minimal CSS rule scanner with at-rule context (media/keyframes/layer). */
function parseRules(file: string, text: string): RuleOccurrence[] {
  const masked = maskComments(text);
  const rules: RuleOccurrence[] = [];
  const length = masked.length;
  const skipWs = (index: number, end: number) => {
    let i = index;
    while (i < end && /\s/.test(masked[i])) i += 1;
    return i;
  };
  const parse = (start: number, end: number, context: string[]) => {
    let i = skipWs(start, end);
    let headerStart = i;
    while (i < end) {
      while (i < end && masked[i] !== "{" && masked[i] !== ";") i += 1;
      if (i >= end) return;
      if (masked[i] === ";") {
        i = skipWs(i + 1, end);
        headerStart = i;
        continue;
      }
      const header = normalize(text.slice(headerStart, i));
      let depth = 1;
      let j = i + 1;
      while (j < end && depth > 0) {
        if (masked[j] === "{") depth += 1;
        else if (masked[j] === "}") depth -= 1;
        j += 1;
      }
      const bodyStart = i + 1;
      const bodyEnd = j - 1;
      if (header.startsWith("@") && !header.startsWith("@font-face")) {
        parse(bodyStart, bodyEnd, [...context, header]);
      } else {
        rules.push({
          file,
          selector: header,
          body: normalize(text.slice(bodyStart, bodyEnd)),
          context,
        });
      }
      i = skipWs(j, end);
      headerStart = i;
    }
  };
  parse(0, length, []);
  return rules;
}

function cssFiles(): string[] {
  return readdirSync(STYLES).filter((name) => name.endsWith(".css")).sort();
}

describe("stylesheet split, dedupe and budgets (#490)", () => {
  it("keeps every stylesheet under the line budget", () => {
    const oversized = cssFiles().map((name) => ({
      name,
      lines: readFileSync(join(STYLES, name), "utf8").split("\n").length,
    })).filter((entry) => entry.lines > MAX_CSS_LINES);
    expect(oversized).toEqual([]);
  });

  it("imports every stylesheet from main.tsx", () => {
    const main = readFileSync(join(SRC, "main.tsx"), "utf8");
    const missing = cssFiles().filter((name) => !main.includes(`./styles/${name}`));
    expect(missing).toEqual([]);
  });

  it("has no duplicate selector + declaration blocks within the same applicability context", () => {
    const seen = new Map();
    const duplicates = [];
    for (const name of cssFiles()) {
      const text = readFileSync(join(STYLES, name), "utf8");
      for (const rule of parseRules(name, text)) {
        // Layer wrappers change precedence, not applicability; identical
        // declarations across layers are still redundant copies.
        const applicability = rule.context.filter((entry) => !entry.startsWith("@layer"));
        const key = JSON.stringify([applicability, rule.selector, rule.body]);
        if (seen.has(key)) {
          duplicates.push(`${name}: ${rule.selector} (also in ${seen.get(key)})`);
        } else {
          seen.set(key, name);
        }
      }
    }
    expect(duplicates).toEqual([]);
  });
});
