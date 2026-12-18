// @ts-nocheck -- source scan needs node:fs; frontend tsconfig has no @types/node.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = resolve(process.cwd(), "src");
const FEATURES = ["tasks", "inbox", "workflow", "roles-runtime", "knowledge", "templates"];
const SHARED = ["domain", "api", "data", "live", "ui"];

function walk(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walk(path));
    else if (/\.(ts|tsx)$/.test(entry.name)) out.push(path);
  }
  return out;
}

function importSpecifiers(source) {
  const specs = [];
  const re = /(?:from\s*|import\s*\(\s*|vi\.(?:do)?mock\s*\(\s*)["']([^"']+)["']/g;
  let match;
  while ((match = re.exec(source))) specs.push(match[1]);
  return specs;
}

function resolvesTo(file, spec, needle) {
  if (!spec.startsWith(".")) return false;
  const target = resolve(file, "..", spec);
  const rel = relative(SRC, target).replace(/\\/g, "/");
  return rel === needle || rel.startsWith(`${needle}/`);
}

/** #488: feature/shared layers and generated API artifacts are structural contracts. */
describe("frontend feature + shared module boundaries", () => {
  it("lays out the six feature modules and five shared layers", () => {
    for (const feature of FEATURES) {
      const base = join(SRC, "features", feature);
      expect(existsSync(base)).toBe(true);
      for (const layer of ["api", "model", "hooks", "components"]) {
        expect(existsSync(join(base, layer)), `${feature}/${layer}`).toBe(true);
      }
    }
    for (const layer of SHARED) {
      expect(existsSync(join(SRC, "shared", layer)), `shared/${layer}`).toBe(true);
    }
  });

  it("keeps shared layers independent of features and the app composition root", () => {
    const violations = [];
    for (const file of walk(join(SRC, "shared"))) {
      if (file.endsWith(".test.ts") || file.endsWith(".test.tsx")) continue;
      const source = readFileSync(file, "utf8");
      for (const spec of importSpecifiers(source)) {
        if (resolvesTo(file, spec, "features") || resolvesTo(file, spec, "app")) {
          violations.push(`${relative(SRC, file)} -> ${spec}`);
        }
      }
    }
    expect(violations).toEqual([]);
  });

  it("keeps generated API artifacts at the generator-owned paths", () => {
    for (const rel of [
      "api/schema.d.ts",
      "api/apiClient.generated.ts",
      "api/sseEvents.generated.ts",
      "generated/statusVocabulary.ts",
    ]) {
      expect(existsSync(join(SRC, rel)), rel).toBe(true);
    }
  });


  it("splits task-detail controllers by tab and large views into feature modules", () => {
    for (const rel of [
      "features/tasks/hooks/useTaskDetailCore.ts",
      "features/tasks/hooks/useTaskDetailChatTab.ts",
      "features/tasks/hooks/useTaskDetailWorkflowTab.ts",
      "features/tasks/hooks/useTaskDetailArtifactsTab.ts",
      "features/tasks/hooks/useTaskDetailData.ts",
      "features/tasks/components/taskDetail/ChatComposer.tsx",
      "features/tasks/components/taskDetail/ChatMessageItem.tsx",
      "features/inbox/hooks/useInboxController.ts",
      "features/inbox/components/InboxItemActions.tsx",
      "features/inbox/components/InboxItemDetail.tsx",
      "features/workflow/model/workflowGraphModel.ts",
      "features/workflow/components/WorkflowGraphCanvas.tsx",
      "features/workflow/components/WorkflowGraphDetail.tsx",
    ]) {
      expect(existsSync(join(SRC, rel)), rel).toBe(true);
    }
  });

  it("keeps task-detail controller loaders free of catch-to-empty fallbacks", () => {
    const files = [
      "features/tasks/hooks/useTaskDetailData.ts",
      "features/tasks/hooks/useTaskDetailCore.ts",
      "features/tasks/hooks/useTaskDetailChatTab.ts",
      "features/tasks/hooks/useTaskDetailWorkflowTab.ts",
      "features/tasks/hooks/useTaskDetailArtifactsTab.ts",
      "features/inbox/hooks/useInboxController.ts",
      "features/tasks/hooks/useGateReviewPacket.ts",
    ];
    const violations = [];
    for (const rel of files) {
      const source = readFileSync(join(SRC, rel), "utf8");
      if (/\.catch\(\s*\(\s*[^)]*\)\s*=>\s*(?:\{\s*\}|\[\]|null|\{\s*\})/.test(source)) {
        violations.push(rel);
      }
    }
    expect(violations).toEqual([]);
  });

  it("keeps shared code free of unknown-cast escapes", () => {
    const violations = [];
    for (const file of walk(join(SRC, "shared"))) {
      if (file.endsWith(".test.ts") || file.endsWith(".test.tsx")) continue;
      const source = readFileSync(file, "utf8");
      if (/as unknown as|as any\b/.test(source)) violations.push(relative(SRC, file));
    }
    expect(violations).toEqual([]);
  });
});
