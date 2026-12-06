// @ts-nocheck
// 该测试在 Node 下读取源码，前端 tsconfig 不包含 @types/node；运行时由 Vitest 转译。
import { describe, expect, it } from "vitest";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import ts from "typescript";

/**
 * JSX 会把文本节点里的换行折叠成一个空格。中文正文在源码里换行后，
 * 渲染结果会出现“人工 恢复”“； 下一步”这类多余空格。这里扫描所有
 * TSX 文本节点，禁止「中文标点/中文」换行后直接接中文或英文单词。
 *
 * 需要换行排版时，把整句放到同一行，或用表达式拼接显式控制空格。
 */
const CJK = /[一-鿿]/;
const BAD_AFTER_PUNCT = /[，。；：、）》」』”’]\n[ \t]*[一-鿿A-Za-z0-9@“「『（《]/g;
const BAD_CJK_CJK = /[一-鿿]\n[ \t]*[一-鿿]/g;

function tsxFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...tsxFiles(path));
    else if (entry.name.endsWith(".tsx")) out.push(path);
  }
  return out;
}

describe("JSX text spacing", () => {
  it("does not insert a space at Chinese line breaks", () => {
    const root = resolve(process.cwd(), "src");
    const violations: string[] = [];
    for (const file of tsxFiles(root)) {
      const source = readFileSync(file, "utf8");
      const sf = ts.createSourceFile(
        file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
      const visit = (node: ts.Node) => {
        if (ts.isJsxText(node) && CJK.test(node.text) && node.text.includes("\n")) {
          BAD_AFTER_PUNCT.lastIndex = 0;
          BAD_CJK_CJK.lastIndex = 0;
          if (BAD_AFTER_PUNCT.test(node.text) || BAD_CJK_CJK.test(node.text)) {
            const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
            violations.push(`${relative(root, file)}:${line}`);
          }
        }
        ts.forEachChild(node, visit);
      };
      visit(sf);
    }
    expect(violations).toEqual([]);
  });
});
