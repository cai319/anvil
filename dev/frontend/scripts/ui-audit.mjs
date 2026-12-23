#!/usr/bin/env node
/**
 * Zero-dependency UI audit for the Anvil frontend.
 *
 * Uses the locally installed Chrome/Chromium via the DevTools Protocol
 * (Node >= 22 provides global fetch + WebSocket). No npm packages.
 *
 * Usage:
 *   node scripts/ui-audit.mjs --snapshot .audit/before.json
 *   node scripts/ui-audit.mjs --compare .audit/before.json --checks
 *
 * Options:
 *   --base <url>       Frontend origin (default http://127.0.0.1:5173)
 *   --token <token>    Human session token (default $ANVIL_TOKEN or ../../data/auth-token)
 *   --appearance <c|d>  Choose compact style in Settings and check persistence
 *   --widths <list>    Comma separated widths (default 1920,2560,3840 at 16:9)
 *   --routes <list>    Comma separated paths (default: full route set)
 *   --screenshots      Also save PNGs under .audit/screenshots
 *   --checks           Run static CSS checks only (no browser needed)
 *   --help
 */

import { spawn } from "node:child_process";
import { mkdir, readdir, readFile, writeFile, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND = resolve(HERE, "..");
const PROJECT = resolve(FRONTEND, "../..");
const STYLES = join(FRONTEND, "src/styles");
const OUT_DIR = join(FRONTEND, ".audit");

const DEFAULT_ROUTES = [
  "/", "/inbox", "/activity", "/templates", "/channels", "/roles",
  "/runtimes", "/knowledge", "/reminders", "/tooling", "/tooling?tab=flags", "/governance",
];
const DEFAULT_WIDTHS = [1920, 2560, 3840];

function parseArgs(argv) {
  const args = {
    base: "http://127.0.0.1:5173",
    widths: DEFAULT_WIDTHS,
    appearance: null,
    routes: null,
    snapshot: null,
    compare: null,
    screenshots: false,
    checks: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    const next = () => argv[++i];
    if (a === "--base") args.base = next();
    else if (a === "--appearance") {
      args.appearance = next();
      if (!["c", "d"].includes(args.appearance)) throw new Error("Expected --appearance c or d");
    }
    else if (a === "--token") args.token = next();
    else if (a === "--widths") args.widths = next().split(",").map(Number).filter(Boolean);
    else if (a === "--routes") args.routes = next().split(",").map((s) => s.trim()).filter(Boolean);
    else if (a === "--snapshot") args.snapshot = next();
    else if (a === "--compare") args.compare = next();
    else if (a === "--screenshots") args.screenshots = true;
    else if (a === "--checks") args.checks = true;
    else if (a === "--help" || a === "-h") {
      console.log("Usage: node scripts/ui-audit.mjs [--snapshot FILE | --compare FILE | --checks] [--base URL] [--widths 390,768,...] [--appearance c|d] [--screenshots]");
      process.exit(0);
    } else {
      console.error(`Unknown argument: ${a}`);
      process.exit(2);
    }
  }
  return args;
}

function findChrome() {
  const candidates = [
    process.env.CHROME_BIN,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    process.env.HOME && join(process.env.HOME, "Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell"),
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p));
}

async function readToken(args) {
  if (args.token) return args.token;
  if (process.env.ANVIL_TOKEN) return process.env.ANVIL_TOKEN;
  const p = join(process.env.ANVIL_DATA_DIR || join(PROJECT, "data"), "auth-token");
  if (existsSync(p)) return (await readFile(p, "utf8")).trim();
  return null;
}

async function apiJson(base, token, path) {
  const res = await fetch(`${base.replace(/\/$/, "")}/api/v1${path}`, {
    headers: { "X-Anvil-Session": token },
  });
  if (!res.ok) return null;
  return res.json();
}

async function resolveRoutes(args, token) {
  if (args.routes) return args.routes;
  const routes = [...DEFAULT_ROUTES];
  const tasks = await apiJson(args.base, token, "/tasks").catch(() => null);
  const task = Array.isArray(tasks) ? tasks[0] : null;
  if (task?.id) {
    const path = `/tasks/${task.id}`;
    routes.push(path, ...["workflow", "deliverables", "findings", "subtasks", "runtime"]
      .map((tab) => `${path}?tab=${tab}`), path + "/replay", path + "/dossier");
  }
  const runs = await apiJson(args.base, token, "/runs").catch(() => null);
  const run = Array.isArray(runs) ? runs[0] : null;
  if (run?.id) routes.push(`/runs/${run.id}`);
  const roles = await apiJson(args.base, token, "/roles").catch(() => null);
  const role = Array.isArray(roles) ? roles[0] : null;
  if (role?.slug) routes.push(`/agents/${role.slug}`);
  return routes;
}

// ---------------------------------------------------------------- CDP client

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.events = new Map();
    ws.addEventListener("message", (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.message} (${msg.error.code})`));
        else resolve(msg.result);
      } else if (msg.method) {
        const waiters = this.events.get(msg.method);
        if (waiters?.length) {
          const w = waiters.shift();
          w(msg.params);
        }
      }
    });
  }

  send(method, params = {}, timeoutMs = 20000) {
    return new Promise((resolve, reject) => {
      const id = ++this.id;
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP timeout: ${method}`));
      }, timeoutMs);
      this.pending.set(id, {
        resolve: (v) => { clearTimeout(timer); resolve(v); },
        reject: (e) => { clearTimeout(timer); reject(e); },
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  once(method, timeoutMs = 15000) {
    return new Promise((resolve, reject) => {
      const list = this.events.get(method) ?? [];
      let timer = setTimeout(() => {
        const i = list.indexOf(onEvent);
        if (i >= 0) list.splice(i, 1);
        reject(new Error(`CDP event timeout: ${method}`));
      }, timeoutMs);
      const onEvent = (params) => { clearTimeout(timer); resolve(params); };
      list.push(onEvent);
      this.events.set(method, list);
    });
  }

  close() { try { this.ws.close(); } catch { /* ignore */ } }
}

async function waitForChrome(port, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) return r.json();
    } catch { /* not ready */ }
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error("Chrome DevTools endpoint did not become ready");
}

async function launchChrome() {
  const bin = findChrome();
  if (!bin) throw new Error("Chrome/Chromium not found; set CHROME_BIN");
  const port = 9300 + (process.pid % 400);
  const profile = join(tmpdir(), `anvil-ui-audit-${process.pid}`);
  const child = spawn(bin, [
    "--headless=new",
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-gpu",
    "--disable-extensions",
    "--hide-scrollbars",
    "about:blank",
  ], { stdio: "ignore", detached: false });
  await waitForChrome(port);
  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  let page = list.find((t) => t.type === "page");
  if (!page) {
    page = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
  }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    const timer = setTimeout(() => rej(new Error("WebSocket open timeout")), 10000);
    ws.addEventListener("open", () => { clearTimeout(timer); res(); }, { once: true });
    ws.addEventListener("error", (e) => { clearTimeout(timer); rej(new Error(`WebSocket error: ${e.message || e.type}`)); }, { once: true });
  });
  const cdp = new Cdp(ws);
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  return {
    cdp,
    async dispose() {
      cdp.close();
      child.kill("SIGTERM");
      await rm(profile, { recursive: true, force: true }).catch(() => {});
    },
  };
}

// ------------------------------------------------------------- page metrics

const METRICS_EXPR = `(() => {
  const vw = window.innerWidth;
  const root = document.documentElement;
  const main = document.querySelector('main');
  const styles = (el) => {
    if (!el) return null;
    const s = getComputedStyle(el);
    return {
      fontSize: s.fontSize, fontWeight: s.fontWeight, lineHeight: s.lineHeight,
      color: s.color, background: s.backgroundColor,
      border: s.borderTopWidth + ' ' + s.borderTopStyle + ' ' + s.borderTopColor,
      radius: s.borderTopLeftRadius, padding: s.padding, gap: s.gap,
      shadow: s.boxShadow, fontFamily: s.fontFamily.split(',')[0].trim(),
    };
  };
  const sample = (sel) => {
    const el = document.querySelector(sel);
    return el ? { selector: sel, styles: styles(el), rect: ((r) => ({w: Math.round(r.width), h: Math.round(r.height)}))(el.getBoundingClientRect()) } : null;
  };
  const tiny = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el.closest('svg')) continue;
    const text = (el.textContent || '').trim();
    if (!text) continue;
    const hasElementChild = Array.from(el.children).some((c) => (c.textContent || '').trim());
    if (hasElementChild) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const fs = parseFloat(getComputedStyle(el).fontSize);
    if (fs && fs < 12) {
      tiny.push({ tag: el.tagName.toLowerCase(), cls: el.className && String(el.className).slice(0, 60), size: fs, text: text.slice(0, 40) });
      if (tiny.length >= 40) break;
    }
  }
  // A fixed-height shell can hide overflow even when document.scrollWidth
  // matches the viewport. Report selectors only, never page content.
  const layout = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('.app-shell *')) {
    if (!el.clientWidth || !el.clientHeight || el.closest('svg')) continue;
    if (el.checkVisibility && !el.checkVisibility()) continue;
    const s = getComputedStyle(el);
    // The compact records layout exposes the labels beside each cell and
    // retains a visually hidden header for assistive technology. A pan/zoom
    // viewport intentionally clips its canvas, but still check node contents.
    if (el.matches('.records > thead') && s.clipPath !== 'none') continue;
    if (el.matches('.react-flow, .react-flow__renderer, .react-flow__pane')) continue;
    const dx = el.scrollWidth - el.clientWidth;
    const dy = el.scrollHeight - el.clientHeight;
    const clipped = (v) => v === 'hidden' || v === 'clip';
    const label = el.matches('button, a, label, h1, h2, h3, h4, td, th, [role="tab"]');
    const x = dx > 2 && (el === main || el.matches('.sidebar, .table-scroll:has(.records), .finding-stat') ||
      (clipped(s.overflowX) && s.textOverflow !== 'ellipsis') ||
      (label && s.overflowX === 'visible'));
    const y = dy > 2 && clipped(s.overflowY) && s.webkitLineClamp === 'none';
    if (!x && !y) continue;
    const selector = [el.parentElement, el].map(e => e.className || e.localName).join(' > ');
    if (!seen.has(selector)) layout.push({ selector, dx, dy });
    seen.add(selector);
  }
  for (const table of document.querySelectorAll('table.records')) {
    const labels = Array.from(table.tHead.rows[0].cells, th => th.textContent.trim());
    for (const row of table.tBodies[0].rows) {
      if (row.cells[0]?.colSpan > 1) continue;
      if (row.cells.length !== labels.length ||
          labels.some((label, i) => row.cells[i].dataset.label !== label)) {
        layout.push({ selector: table.className, reason: 'record labels differ from headers' });
        break;
      }
    }
  }
  return {
    layout,
    shellReady: !!main,
    loading: !!main?.querySelector('.loading-state') || !!main?.innerText.includes('加载中…'),
    title: document.title,
    viewport: { width: vw, height: window.innerHeight },
    overflowX: root.scrollWidth > vw + 1,
    scrollWidth: root.scrollWidth,
    mainScrollWidth: main ? main.scrollWidth : null,
    mainScrollLeft: main ? main.scrollLeft : null,
    body: styles(document.body),
    samples: [
      sample('.app-shell'), sample('.sidebar'), sample('.app-header'), sample('.content'),
      sample('.page-title') || sample('h1'), sample('button'), sample('input'),
      sample('.card'), sample('.tabs'), sample('.empty'),
    ].filter(Boolean),
    tinyText: tiny,
    tinyTextCount: tiny.length,
  };
})()`;

async function evaluate(cdp, expression) {
  const r = await cdp.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || "evaluate failed");
  return r.result?.value;
}

async function settle(cdp, ms = 600) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const ready = await evaluate(cdp, "document.readyState").catch(() => null);
    if (ready === "complete") break;
    await new Promise((r) => setTimeout(r, 100));
  }
  // Wait for the app shell or an auth/error card, then let async data settle.
  const appDeadline = Date.now() + 10000;
  while (Date.now() < appDeadline) {
    const ok = await evaluate(cdp, "!!document.querySelector('.app-shell, .session, .card')").catch(() => false);
    if (ok) break;
    await new Promise((r) => setTimeout(r, 100));
  }
  // Lazy routes show a `.page-loading` placeholder; wait for it to clear.
  const lazyDeadline = Date.now() + 5000;
  while (Date.now() < lazyDeadline) {
    const loading = await evaluate(cdp, "!!document.querySelector('.page-loading')").catch(() => false);
    if (!loading) break;
    await new Promise((r) => setTimeout(r, 100));
  }
  await new Promise((r) => setTimeout(r, ms));
}

async function runAudit(args) {
  const token = await readToken(args);
  if (!token) throw new Error("No human token; pass --token or set ANVIL_TOKEN");
  const routes = await resolveRoutes(args, token);
  const chrome = await launchChrome();
  const { cdp } = chrome;
  const results = [];

  try {
    await cdp.send("Page.navigate", { url: args.base });
    await settle(cdp, 300);
    await evaluate(cdp, `localStorage.setItem('anvil-session', ${JSON.stringify(token)}); localStorage.setItem('anvil-session-user', '1'); true`);
    await cdp.send("Page.reload", { ignoreCache: true });
    await settle(cdp, 800);

    if (args.appearance) {
      await evaluate(cdp, "document.querySelector('.settings-trigger').click()");
      await evaluate(cdp, `document.querySelector('.appearance-settings input[value="${args.appearance}"]').click()`);
      await settle(cdp, 150);
      if (args.screenshots) {
        const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
        await mkdir(join(OUT_DIR, "screenshots"), { recursive: true });
        await writeFile(join(OUT_DIR, "screenshots", "settings-" + args.appearance + ".png"), Buffer.from(shot.data, "base64"));
      }
      await evaluate(cdp, "document.querySelector('.appearance-settings .primary').click()");
      await cdp.send("Page.reload", { ignoreCache: true });
      await settle(cdp, 800);
      const persisted = await evaluate(cdp, "document.querySelector('.app-shell')?.dataset.appearance");
      if (persisted !== args.appearance) throw new Error("Appearance did not persist");
    }
    for (const width of args.widths) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width, height: width === 1295 || width === 1796 ? 1195 : width >= 1280 ? Math.round(width * 9 / 16) : 900,
        deviceScaleFactor: 1, mobile: width < 600,
      });
      for (const route of routes) {
        console.log(`  [${width}] ${route}`);
        // SPA navigation: keeps the authenticated context and avoids the
        // occasional full-navigation stall in headless Chrome.
        const expr = `(() => {
          const target = ${JSON.stringify(route)};
          if (location.pathname + location.search !== target) history.pushState({}, '', target);
          window.dispatchEvent(new PopStateEvent('popstate'));
          document.querySelector('main')?.scrollTo(0, 0);
          window.scrollTo(0, 0);
          return true;
        })()`;
        try {
          await evaluate(cdp, expr);
        } catch {
          await cdp.send("Page.navigate", { url: args.base + route }, 60000);
        }
        await settle(cdp, 900);
        for (let attempt = 0; attempt < 48; attempt++) {
          const loading = await evaluate(cdp, "!!document.querySelector('main .loading-state') || document.querySelector('main')?.innerText.includes('加载中…')");
          if (!loading) break;
          await new Promise((resolve) => setTimeout(resolve, 250));
        }
        const metrics = await evaluate(cdp, METRICS_EXPR);
        if (args.appearance && metrics.shellReady) {
          // Verify the actual painted surfaces. A later page rule may mask the theme.
          const mismatches = await evaluate(cdp, `(() => {
            const dark = document.querySelector(".app-shell").dataset.appearance === "d";
            const paper = "rgb(255, 245, 223)";
            const surfaces = {
              "main": dark ? "rgb(20, 19, 26)" : "rgb(247, 239, 227)",
              ".task-page .task-main, .roles-page .roles-detail": paper,
              ".ops-summary, .ops-help, .ops-search": paper,
            };
            return Object.entries(surfaces).flatMap(([selector, expected]) =>
              Array.from(document.querySelectorAll(selector)).filter(el => el.offsetWidth)
                .map(el => getComputedStyle(el).backgroundColor)
                .filter(value => value !== expected).map(value => ({ selector, expected, value })));
          })()`);
          if (mismatches.length) throw new Error(route + " palette mismatch " + JSON.stringify(mismatches));
        }
        if (args.appearance && route === "/") {
          const state = await evaluate(cdp, `(() => {
            const avatars = Array.from(document.querySelectorAll(".role-avatar[data-role-tone]"));
            return {
              layout: document.querySelector(".lobby-page")?.dataset.layout,
              shadow: avatars.some(el => getComputedStyle(el).boxShadow !== "none"),
              clear: avatars.some(el => getComputedStyle(el).backgroundColor === "rgba(0, 0, 0, 0)"),
              names: !!document.querySelector(".ledger-roles .ledger-person")
            };
          })()`);
          if (state.layout !== (args.appearance === "d" ? "board" : "ledger") ||
              state.shadow || state.clear || state.names) throw new Error("Unexpected lobby " + JSON.stringify(state));
        }
        results.push({ width, route, metrics });
        if (args.screenshots) {
          const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
          const dir = join(OUT_DIR, "screenshots");
          await mkdir(dir, { recursive: true });
          const name = `${args.appearance ? args.appearance + "-" : ""}${width}-${route.replace(/[^a-z0-9]+/gi, "_") || "root"}.png`;
          await writeFile(join(dir, name), Buffer.from(shot.data, "base64"));
          // Capture content below tall task headers and template toolbars.
          const focused = await evaluate(cdp, `(() => {
            const panel = document.querySelector('.wf-graph-scroll, .wft-canvas') || document.querySelector('.task-tab-body');
            if (!panel) return false;
            panel.scrollIntoView({block: 'start', behavior: 'instant'});
            return true;
          })()`);
          if (focused) {
            const detail = await cdp.send("Page.captureScreenshot", { format: "png" });
            await writeFile(join(dir, "panel-" + name), Buffer.from(detail.data, "base64"));
          }
        }
      }
    }
    return { base: args.base, routes, widths: args.widths, results };
  } finally {
    await chrome.dispose();
  }
}

// ------------------------------------------------------------- comparisons

function diffReports(before, after) {
  const diffs = [];
  const key = (r) => `${r.width}:${r.route}`;
  const bmap = new Map(before.results.map((r) => [key(r), r.metrics]));
  const amap = new Map(after.results.map((r) => [key(r), r.metrics]));
  for (const k of new Set([...bmap.keys(), ...amap.keys()])) {
    const b = bmap.get(k);
    const a = amap.get(k);
    if (!b || !a) { diffs.push(`${k}: route missing on one side`); continue; }
    const flat = (obj, prefix = "") => {
      const out = {};
      if (obj && typeof obj === "object") {
        for (const [kk, vv] of Object.entries(obj)) {
          if (Array.isArray(vv)) out[`${prefix}${kk}`] = JSON.stringify(vv);
          else if (vv && typeof vv === "object") Object.assign(out, flat(vv, `${prefix}${kk}.`));
          else out[`${prefix}${kk}`] = vv;
        }
      }
      return out;
    };
    const fb = flat(b);
    const fa = flat(a);
    for (const kk of new Set([...Object.keys(fb), ...Object.keys(fa)])) {
      if (JSON.stringify(fb[kk]) !== JSON.stringify(fa[kk])) {
        diffs.push(`${k} ${kk}: ${JSON.stringify(fb[kk])} -> ${JSON.stringify(fa[kk])}`);
      }
    }
  }
  return diffs;
}

// ------------------------------------------------------------- static checks

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

function selectorsOf(css) {
  const out = new Set();
  const text = stripComments(css);
  for (const m of text.matchAll(/([^{}]+)\{/g)) {
    for (const raw of m[1].split(",")) {
      const s = raw.trim().replace(/\s+/g, " ");
      if (s && !s.startsWith("@") && !s.startsWith(":root")) out.add(s);
    }
  }
  return out;
}

async function staticChecks() {
  const files = (await readdir(STYLES)).filter((name) => name.endsWith(".css")).sort();
  const report = { files: {}, totals: { hex: 0, rgba: 0, important: 0, unlayered: [] }, breakpoints: new Set(), duplicates: {} };
  const selectorMap = new Map();

  for (const name of files) {
    const p = join(STYLES, name);
    if (!existsSync(p)) continue;
    const raw = await readFile(p, "utf8");
    const css = stripComments(raw);
    const hex = name === "tokens.css" ? [] : [...css.matchAll(/#[0-9a-fA-F]{3,8}\b/g)].map((m) => m[0]);
    const rgba = [...css.matchAll(/rgba?\([^)]*\)/g)].map((m) => m[0]);
    const important = [...css.matchAll(/!important/g)].length;
    const breakpoints = [...new Set([...css.matchAll(/@media[^{]*?(?:width|height)\s*:\s*(\d+)px/g)].map((m) => Number(m[1])))];
    const layered = /@layer\s+[\w-]+\s*\{/.test(raw);
    report.files[name] = {
      lines: raw.split("\n").length,
      hex: hex.length,
      rgba: rgba.length,
      important,
      breakpoints: breakpoints.sort((a, b) => a - b),
      layered,
      unlayeredRules: !layered && name !== "tokens.css" ? (css.match(/\{/g) || []).length : 0,
    };
    report.totals.hex += hex.length;
    report.totals.rgba += rgba.length;
    report.totals.important += important;
    if (!layered && name !== "tokens.css") report.totals.unlayered.push(name);
    for (const b of breakpoints) report.breakpoints.add(b);
    for (const s of selectorsOf(raw)) {
      const list = selectorMap.get(s) ?? [];
      list.push(name);
      selectorMap.set(s, list);
    }
    if (hex.length) report.files[name].hexSamples = [...new Set(hex)].slice(0, 12);
  }

  let triple = 0;
  for (const [s, list] of selectorMap) {
    if (list.length >= 2) {
      report.duplicates[s] = list;
      if (list.length >= 3) triple += 1;
    }
  }
  report.totals.duplicateSelectors = Object.keys(report.duplicates).length;
  report.totals.selectorsIn3Plus = triple;
  report.breakpoints = [...report.breakpoints].sort((a, b) => a - b);

  console.log("== CSS static audit ==");
  for (const [name, f] of Object.entries(report.files)) {
    console.log(`${name.padEnd(22)} lines=${String(f.lines).padStart(5)} hex=${String(f.hex).padStart(3)} rgba=${String(f.rgba).padStart(3)} !important=${String(f.important).padStart(2)} layered=${f.layered}`);
  }
  console.log(`totals: hex=${report.totals.hex} rgba=${report.totals.rgba} important=${report.totals.important} duplicates>=2=${report.totals.duplicateSelectors} selectors>=3 files=${triple}`);
  console.log(`breakpoints (${report.breakpoints.length}): ${report.breakpoints.join(", ")}`);
  console.log(`unlayered: ${report.totals.unlayered.join(", ") || "none"}`);
  return report;
}

// ---------------------------------------------------------------------- main

async function main() {
  const args = parseArgs(process.argv.slice(2));
  await mkdir(OUT_DIR, { recursive: true });
  if (args.checks) { await staticChecks(); return; }

  if (args.snapshot) {
    console.log(`Snapshotting ${args.base} ...`);
    const report = await runAudit(args);
    await writeFile(resolve(FRONTEND, args.snapshot), JSON.stringify(report, null, 2));
    console.log(`Wrote ${args.snapshot} (${report.results.length} page/width samples)`);
    await staticChecks();
    return;
  }

  if (args.compare) {
    const before = JSON.parse(await readFile(resolve(FRONTEND, args.compare), "utf8"));
    const after = await runAudit(args);
    const diffs = diffReports(before, after);
    if (diffs.length === 0) console.log("No computed-style/metric differences.");
    else {
      console.log(`Found ${diffs.length} difference(s):`);
      for (const d of diffs.slice(0, 200)) console.log(` - ${d}`);
      if (diffs.length > 200) console.log(` ... ${diffs.length - 200} more`);
      process.exitCode = 1;
    }
    await staticChecks();
    return;
  }

  console.error("Nothing to do. Use --snapshot <file>, --compare <file>, or --checks.");
  process.exit(2);
}

main().catch((err) => {
  console.error(err.stack || err.message || err);
  process.exit(1);
});
