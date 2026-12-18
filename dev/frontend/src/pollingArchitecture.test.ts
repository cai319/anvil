// @ts-nocheck -- source scan needs node:fs; frontend tsconfig has no @types/node.
import { readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = resolve(process.cwd(), "src");

function walk(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(path));
    else if (/\.(ts|tsx)$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)) {
      out.push(path);
    }
  }
  return out;
}

/** #490: UI polling must go through the shared SSE/RefreshCoordinator. */
describe("frontend polling architecture", () => {
  it("has no ad-hoc setInterval polling in features or pages", () => {
    const violations = [];
    for (const root of ["features", "pages"]) {
      for (const file of walk(join(SRC, root))) {
        const source = readFileSync(file, "utf8");
        if (/\bsetInterval\s*\(/.test(source)) {
          violations.push(relative(SRC, file));
        }
      }
    }
    expect(violations).toEqual([]);
  });

  it("routes check jobs, PoC jobs and background job banners through useLiveRefresh", () => {
    for (const rel of [
      "features/tasks/components/CheckJobsPanel.tsx",
      "features/tasks/components/PocJobsPanel.tsx",
      "features/tasks/components/BackgroundJobBanner.tsx",
    ]) {
      const source = readFileSync(join(SRC, rel), "utf8");
      expect(source, rel).toContain("useLiveRefresh");
      expect(source, rel).toMatch(/pollMs\s*:/);
    }
  });
});
