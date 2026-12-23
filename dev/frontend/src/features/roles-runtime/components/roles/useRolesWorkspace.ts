import { useEffect, useRef, useState } from "react";
import {
  api,
  isOnboardingRole,
  type Role,
  type RoleDraft,
  type RoleEvaluationAggregate,
  type RolePublishPointer,
  type RoleVersion,
  type RsiCandidate,
  type RsiStatus,
  type Runtime,
} from "../../../../app/api";
import { queries } from "../../../../app/queries";
import { confirmDialog } from "../../../../shared/ui/dialogs";
import { SLUG_HINT, SLUG_RE, copyText, type Tab } from "./roleView";

/**
 * 角色工坊的数据与动作状态。
 *
 * 状态、副作用与 API 调用全部集中在这里，保证拆分视图模块后调用序列不变。
 */
export function useRolesWorkspace() {
  const [roles, setRoles] = useState<Role[]>([]);
  // 首次成功加载完成前不推断“空”，避免角色列表先闪“暂无角色”。
  const [rolesLoaded, setRolesLoaded] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("basic");
  const [config, setConfig] = useState<Record<string, any> | null>(null);
  const [slug, setSlug] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [autoBrief, setAutoBrief] = useState("");
  const [autoBusy, setAutoBusy] = useState(false);
  const [catalog, setCatalog] = useState<{
    skills: { name: string; description: string }[];
    mcp_servers: {
      name: string; description?: string; hint?: string;
      transport?: string; tool_count?: number;
    }[];
  } | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [selSkills, setSelSkills] = useState<string[]>([]);
  const [selMcp, setSelMcp] = useState<string[]>([]);
  const [profile, setProfile] = useState<{ system_prompt: string; responsibilities: string[] }>({ system_prompt: "", responsibilities: [] });
  const [brief, setBrief] = useState("");
  const [genResult, setGenResult] = useState<{ working_mode?: string; skill_description?: string } | null>(null);
  const [genBusy, setGenBusy] = useState(false);
  const [newAvatar, setNewAvatar] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [homeFiles, setHomeFiles] = useState<string[]>([]);
  const [homeFile, setHomeFile] = useState<{ path: string; content: string } | null>(null);
  const [message, setMessage] = useState("");
  // 操作结果提示与「给角色发指令」输入框分离，避免成功文案写进输入框。
  const [notice, setNotice] = useState<string | null>(null);
  const [versions, setVersions] = useState<RoleVersion[]>([]);
  const [versionKind, setVersionKind] = useState<"evolution" | "config">("evolution");
  const [versionStatus, setVersionStatus] = useState("");
  const [versionSelected, setVersionSelected] = useState<number[]>([]);
  const [versionPageItems, setVersionPageItems] = useState<RoleVersion[]>([]);
  const [versionTotal, setVersionTotal] = useState(0);
  const [versionPage, setVersionPage] = useState(0);
  const [versionSummary, setVersionSummary] = useState<{
    active_evolution?: number | null;
    published?: RolePublishPointer | null;
    draft?: RoleDraft | null;
    counts?: {
      kind?: Record<string, number>; status?: Record<string, number>;
      deleted?: number;
    };
  } | null>(null);
  const [workingSet, setWorkingSet] = useState<{
    base_version: number | null; count: number; hash: string;
    cards: { path: string; sha256: string; human_modified: boolean }[];
  } | null>(null);
  const [copiedSlug, setCopiedSlug] = useState(false);
  const copyTimerRef = useRef<number | null>(null);
  const [candidates, setCandidates] = useState<RsiCandidate[]>([]);
  const [rsiStatus, setRsiStatus] = useState<RsiStatus | null>(null);
  const [evalSuite, setEvalSuite] = useState("default");
  const [evalBusy, setEvalBusy] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importPreview, setImportPreview] = useState<Record<string, any> | null>(null);
  const [importMode, setImportMode] = useState("new_role");
  const [importSlug, setImportSlug] = useState("");
  const [importAllow, setImportAllow] = useState(false);
  const [importBusy, setImportBusy] = useState(false);
  const [metrics, setMetrics] = useState<{ runs: number; tasks_total: number; tasks_done: number; input_tokens: number; output_tokens: number; total_tokens: number; today_total_tokens: number } | null>(null);
  const [evaluations, setEvaluations] = useState<RoleEvaluationAggregate | null>(null);
  const [toolsForm, setToolsForm] = useState({ preset: "", max_tool_tokens: "", allowlist: "[]" });
  const [runtimes, setRuntimes] = useState<Runtime[]>([]);
  const [runtimeId, setRuntimeId] = useState("");
  const [roleModel, setRoleModel] = useState("");
  const [roleRuntimeId, setRoleRuntimeId] = useState("");
  const [roleEffort, setRoleEffort] = useState("high");
  const generateSeq = useRef(0);

  const refresh = () => queries.roles().then((items) => {
    // Cindy（内置 onboarding 助理）始终置顶；其余角色保持接口返回顺序。
    const ordered = [...items].sort(
      (a, b) => Number(isOnboardingRole(b)) - Number(isOnboardingRole(a)));
    setRoles(ordered);
    setRolesLoaded(true);
    setSelected((prev) => {
      // 默认选中列表第一个角色；刷新后保留当前选择（角色被删除时回退到第一个）。
      if (prev && ordered.some((r) => r.slug === prev)) return prev;
      return ordered[0]?.slug ?? null;
    });
  }).catch((e) => setError(String(e)));

  useEffect(() => {
    refresh();
  }, []);

  // 运行时候选：优先默认运行时，否则第一个 ready。
  useEffect(() => {
    (async () => {
      try {
        const items = await api.listRuntimes();
        setRuntimes(items);
        let preferred = items.find((r) => r.status === "ready")?.id || items[0]?.id || "";
        try {
          const def = await api.getDefaultRuntime();
          if (def.id && items.some((r) => r.id === def.id)) preferred = def.id;
        } catch {
          // 旧后端没有默认运行时接口
        }
        setRuntimeId((prev) => prev || preferred);
      } catch {
        // 运行时接口不可用时仍允许查看已有角色
      }
    })();
  }, []);

  useEffect(() => {
    setAvatarOpen(false);
    if (!selected) return;
    let cancelled = false;
    // 切换角色时立刻清空上一个角色的状态，避免串数据 / 旧请求回填。
    generateSeq.current += 1;
    setConfig(null);
    setRoleRuntimeId("");
    setRoleModel("");
    setCatalog(null);
    setCatalogLoading(false);
    setSelSkills([]);
    setSelMcp([]);
    setProfile({ system_prompt: "", responsibilities: [] });
    const roleDef = roles.find((r) => r.slug === selected)?.definition as Record<string, any> | undefined;
    setGenResult(
      roleDef && (roleDef.working_mode || roleDef.skill_description)
        ? { working_mode: roleDef.working_mode, skill_description: roleDef.skill_description }
        : null,
    );
    setBrief("");
    setGenBusy(false);
    setVersions([]);
    setVersionSummary(null);
    setCopiedSlug(false);
    setCandidates([]);
    setRsiStatus(null);
    setMetrics(null);
    setEvaluations(null);
    setHomeFiles([]);
    setHomeFile(null);
    setMessage("");
    setNotice(null);
    setToolsForm({ preset: "", max_tool_tokens: "", allowlist: "[]" });
    setError(null);
    api.getEffectiveConfig(selected).then((c) => {
      if (cancelled) return;
      setConfig(c);
      const rt = (c.projection as Record<string, any> | undefined)?.runtime;
      setRoleRuntimeId(typeof rt === "string" ? rt : (rt?.id ?? ""));
      setRoleModel(typeof rt === "object" ? String(rt?.model ?? "") : "");
      setRoleEffort(String((typeof rt === "object" && rt?.effort) || "high"));
      const tools = (c.projection as Record<string, any> | undefined)?.tools ?? {};
      setToolsForm({
        preset: tools.preset ?? "",
        max_tool_tokens: tools.max_tool_tokens == null ? "" : String(tools.max_tool_tokens),
        allowlist: JSON.stringify(tools.allowlist ?? [], null, 2),
      });
    }).catch((e) => { if (!cancelled) setError(String(e)); });
    api.getRoleProfile(selected).then((p) => { if (!cancelled) setProfile(p); }).catch(() => {});
    api.getRoleVersions(selected)
      .then((v) => { if (!cancelled) setVersions(Array.isArray(v) ? v : []); })
      .catch(() => {});
    api.getRoleVersionSummary(selected)
      .then((s) => { if (!cancelled) setVersionSummary(s as typeof versionSummary); })
      .catch(() => {});
    api.listRsiCandidates(selected)
      .then((r) => { if (!cancelled) setCandidates(Array.isArray(r?.items) ? r.items : []); })
      .catch(() => {});
    api.getRsiStatus(selected)
      .then((s) => { if (!cancelled) setRsiStatus(s); })
      .catch(() => {});
    setVersionSelected([]);
    setVersionPage(0);
    setWorkingSet(null);
    api.getRoleWorkingSet(selected).then((w) => { if (!cancelled) setWorkingSet(w); }).catch(() => {});
    api.getRoleMetrics(selected).then((m) => { if (!cancelled) setMetrics(m); }).catch(() => {});
    api.getRoleEvaluations(selected).then((e) => { if (!cancelled) setEvaluations(e); }).catch(() => {});
    api.getRoleHome(selected).then((h) => { if (!cancelled) setHomeFiles(h.files); }).catch(() => {});
    return () => { cancelled = true; };
  }, [selected]);

  useEffect(() => () => {
    if (copyTimerRef.current != null) window.clearTimeout(copyTimerRef.current);
  }, []);

  useEffect(() => {
    if (!selected) {
      setVersionPageItems([]);
      setVersionTotal(0);
      return;
    }
    let cancelled = false;
    api.getRoleVersionsPage(selected, {
      kind: versionKind,
      status: versionStatus || undefined,
      limit: 50,
      offset: versionPage * 50,
    }).then((page) => {
      if (cancelled) return;
      // 兼容旧后端：分页参数未生效时可能返回数组；不能让 undefined 进入渲染。
      const items = Array.isArray(page) ? page : (page?.items ?? []);
      setVersionPageItems(Array.isArray(items) ? items : []);
      setVersionTotal(Array.isArray(page) ? items.length : (page?.total ?? items.length));
    }).catch(() => {
      if (!cancelled) {
        setVersionPageItems([]);
        setVersionTotal(0);
      }
    });
    return () => { cancelled = true; };
  }, [selected, versionKind, versionStatus, versionPage]);

  // 切到「技能/MCP」tab 时，拉运行时可用目录 + 该角色当前选择。
  // 默认 selections 为空；每个角色独立保存，切换角色时先清空，避免旧状态残留。
  useEffect(() => {
    if (tab !== "catalog" || !selected) return;
    let cancelled = false;
    setCatalog(null);
    setSelSkills([]);
    setSelMcp([]);
    const rtId = (config?.projection as Record<string, any> | undefined)?.runtime?.id;
    if (!rtId) {
      setCatalogLoading(false);
      return () => { cancelled = true; };
    }
    setCatalogLoading(true);
    Promise.allSettled([
      api.getRuntimeCatalog(rtId).then((c) => { if (!cancelled) setCatalog(c); })
        .catch((e) => { if (!cancelled) setError(String(e)); }),
      api.getRoleCatalog(selected).then((r) => {
        if (!cancelled) { setSelSkills(r.skills); setSelMcp(r.mcp); }
      }).catch((e) => { if (!cancelled) setError(String(e)); }),
    ]).finally(() => { if (!cancelled) setCatalogLoading(false); });
    return () => { cancelled = true; };
  }, [tab, selected, config]);

  const create = async () => {
    if (!slug || !displayName) return;
    if (!SLUG_RE.test(slug)) {
      setError(SLUG_HINT);
      return;
    }
    if (!runtimeId) {
      setError("请先选择一个可用运行时（可先在「运行时」页扫描）");
      return;
    }
    try {
      const r = await api.createRole(slug, displayName, runtimeId, newAvatar);
      setSlug("");
      setDisplayName("");
      setNewAvatar(null);
      await refresh();
      setSelected(r.slug);
      setTab("basic");
      setCreateOpen(false);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  };

  const autoCreate = async () => {
    if (!autoBrief.trim()) return;
    setAutoBusy(true);
    setError(null);
    try {
      const r = await api.autoCreateRole(autoBrief.trim(), runtimeId || undefined, newAvatar);
      setAutoBrief("");
      setNewAvatar(null);
      setGenResult(null);
      setProfile({ system_prompt: "", responsibilities: [] });
      setBrief("");
      await refresh();
      setSelected(r.slug);
      setTab("basic");
      setCreateOpen(false);
      setError(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setAutoBusy(false);
    }
  };

  const remove = async (r: Role) => {
    const ok = await confirmDialog({
      title: "删除角色？",
      message: `将删除「${r.display_name}（${r.slug}）」，该操作不可恢复。`
        + " 若该角色仍有活跃会话/运行，请先释放；删除会被拒绝。",
      confirmLabel: "删除角色",
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteRole(r.slug);
      if (selected === r.slug) setSelected(null);
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const saveCatalog = async () => {
    if (!selected) return;
    try {
      await api.updateRoleCatalog(selected, selSkills, selMcp);
    } catch (e) {
      setError(String(e));
    }
  };

  const selectAllCatalog = () => {
    if (!catalog) return;
    setSelSkills(catalog.skills.map((s) => s.name));
    setSelMcp(catalog.mcp_servers.map((m) => m.name));
  };

  const clearCatalog = () => {
    setSelSkills([]);
    setSelMcp([]);
  };

  const saveRuntime = async () => {
    if (!selected || !roleRuntimeId) return;
    try {
      await api.updateRoleRuntime(selected, roleRuntimeId, roleEffort, roleModel.trim());
      setNotice("运行时设置已保存。已启动的进程不会切换模型。");
      const c = await api.getEffectiveConfig(selected);
      setConfig(c);
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const toggleSel = (list: string[], v: string, set: (x: string[]) => void) =>
    set(list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

  const generate = async () => {
    if (!selected || !brief.trim()) return;
    const seq = ++generateSeq.current;
    setGenBusy(true);
    setError(null);
    try {
      const r = await api.generateRole(selected, brief.trim());
      if (seq !== generateSeq.current) return; // 已切换角色，丢弃旧响应
      setGenResult(r);
      const hasSystemPrompt = typeof r.system_prompt === "string" && r.system_prompt.trim().length > 0;
      const hasResponsibilities = Array.isArray(r.responsibilities)
        && r.responsibilities.some((x) => String(x).trim().length > 0);
      // 只覆盖有值的字段；生成结果不完整时保留人工已填/已保存的内容。
      setProfile((prev) => ({
        ...prev,
        ...(hasSystemPrompt ? { system_prompt: r.system_prompt as string } : {}),
        ...(hasResponsibilities ? { responsibilities: r.responsibilities as string[] } : {}),
      }));
      const missing: string[] = [];
      if (!hasSystemPrompt) missing.push("系统提示");
      if (!hasResponsibilities) missing.push("职责");
      if (typeof r.working_mode !== "string" || !r.working_mode.trim()) missing.push("工作模式");
      if (typeof r.skill_description !== "string" || !r.skill_description.trim()) missing.push("技能描述");
      if (missing.length) {
        setError(`生成结果不完整：${missing.join("、")} 为空；系统提示与职责已保留原内容。`);
      }
    } catch (e) {
      if (seq === generateSeq.current) setError(String(e));
    } finally {
      if (seq === generateSeq.current) setGenBusy(false);
    }
  };

  const saveProfile = async () => {
    if (!selected) return;
    try {
      await api.updateRoleProfile(selected, profile.system_prompt, profile.responsibilities);
      // Saving only records a draft/config revision; the publish pointer stays.
      await refreshVersions();
    } catch (e) {
      setError(String(e));
    }
  };
  const reloadEffectiveConfig = async () => {
    if (!selected) return;
    const c = await api.getEffectiveConfig(selected);
    setConfig(c);
  };
  const copySlug = async (value: string) => {
    if (!(await copyText(value))) {
      setError("复制失败，请手动选择 Slug 文本。");
      return;
    }
    setCopiedSlug(true);
    if (copyTimerRef.current != null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => setCopiedSlug(false), 1500);
  };

  const projection = (config?.projection ?? {}) as Record<string, any>;
  const currentRuntime = typeof projection.runtime === "string"
    ? projection.runtime
    : projection.runtime?.id ?? "—";
  const current = roles.find((r) => r.slug === selected);
  const permissionHome = String(
    projection.workspace?.home || current?.home_path || "—");
  const permissionRepos = Array.isArray(projection.workspace?.repos)
    ? projection.workspace.repos
    : [];
  const permissionRepoText = permissionRepos.map((r: any) => (
    typeof r === "string"
      ? r
      : `${r.name ?? r.repo ?? r.slug ?? ""}${r.access ? `（${r.access}）` : ""}`
  )).filter(Boolean).join("、");
  const slugInvalid = slug.length > 0 && !SLUG_RE.test(slug);
  const visibleVersions = versionPageItems;
  const configCount = versionSummary?.counts?.kind?.config ?? 0;
  const deletedCount = versionSummary?.counts?.deleted ?? 0;
  const rsiRoleEnabled = Boolean(
    (current?.definition as Record<string, any> | undefined)?.rsi?.enabled);
  const currentEvolution = versions.find(
    (v) => (v.kind || "evolution") === "evolution" && v.status === "active");
  const latestConfig = versions.find(
    (v) => (v.kind || "evolution") === "config" && v.status !== "deleted");
  // Published/effective snapshot vs the most recently saved draft.
  const published = versionSummary?.published ?? null;
  const draft = versionSummary?.draft ?? null;
  const toggleVersion = (version: number) => {
    setVersionSelected((prev) => prev.includes(version)
      ? prev.filter((x) => x !== version)
      : [...prev, version]);
  };
  const refreshVersions = async () => {
    if (!selected) return;
    const [v, w, page, summary, status] = await Promise.all([
      api.getRoleVersions(selected),
      api.getRoleWorkingSet(selected),
      api.getRoleVersionsPage(selected, {
        kind: versionKind, status: versionStatus || undefined,
        limit: 50, offset: versionPage * 50,
      }),
      api.getRoleVersionSummary(selected),
      api.getRsiStatus(selected).catch(() => null),
    ]);
    setRsiStatus(status);
    const items = Array.isArray(page) ? page : (page?.items ?? []);
    setVersions(Array.isArray(v) ? v : []);
    setVersionSummary(summary as typeof versionSummary);
    setWorkingSet(w ?? null);
    setVersionPageItems(Array.isArray(items) ? items : []);
    setVersionTotal(Array.isArray(page) ? items.length : (page?.total ?? items.length));
    setVersionSelected([]);
  };
  const publishRole = async () => {
    if (!selected) return;
    try {
      // Pass the pointer we saw: a concurrent publish becomes a 409 instead of
      // silently overwriting a newer release.
      const r = await api.publishRole(
        selected, versionSummary?.published?.version ?? null);
      setError(null);
      setNotice(
        `已发布 v${r.version}（manifest `
        + `${r.manifest_digest.replace("sha256:", "").slice(0, 10)}）`);
      await refreshVersions();
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };
  const refreshCandidates = async () => {
    if (!selected) return;
    try {
      const r = await api.listRsiCandidates(selected);
      setCandidates(Array.isArray(r?.items) ? r.items : []);
    } catch (e) {
      setError(String(e));
    }
  };
  const downloadVersion = async (version: number) => {
    if (!selected) return;
    try {
      const blob = await api.exportRoleVersion(selected, version);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `role-${selected}-v${version}.anvil.zip`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(String(e));
    }
  };
  const purgeSelected = async () => {
    if (!selected || versionSelected.length === 0) return;
    try {
      const dry = await api.purgeRoleVersions(selected, versionSelected, true);
      const skipped = dry.skipped.length
        ? `\n跳过：${dry.skipped.map((x) => `v${x.version}(${x.reason})`).join("、")}`
        : "";
      if (dry.deleted.length === 0) {
        setError(`没有可删除版本${skipped}`);
        return;
      }
      if (!(await confirmDialog({
        title: "批量删除版本",
        message: `将删除 ${dry.deleted.length} 个版本（soft delete + 删快照）${skipped}`,
        confirmLabel: "删除",
        danger: true,
      }))) return;
      await api.purgeRoleVersions(selected, versionSelected, false);
      await refreshVersions();
    } catch (e) {
      setError(String(e));
    }
  };
  const dedupeConfigVersions = async () => {
    if (!selected) return;
    try {
      const dry = await api.dedupeConfigVersions(selected, true);
      if (dry.candidates === 0) {
        setNotice("没有重复的配置修订。");
        return;
      }
      const skipped = dry.skipped.length
        ? `\n跳过：${dry.skipped.map((x) => `v${x.version}(${x.reason})`).join("、")}`
        : "";
      if (!(await confirmDialog({
        title: "清理重复配置修订",
        message: `检测到 ${dry.duplicate_groups} 组重复；将 soft delete `
          + `${dry.deleted.length} 条旧修订，每组保留最新一条（共保留 ${dry.kept.length} 条）。`
          + skipped,
        confirmLabel: "清理重复项",
        danger: true,
      }))) return;
      await api.dedupeConfigVersions(selected, false);
      await refreshVersions();
      setNotice("重复配置修订已清理（soft delete，可审计）。");
    } catch (e) {
      setError(String(e));
    }
  };

  return {
    roles,
    rolesLoaded,
    selected,
    setSelected,
    tab,
    setTab,
    slug,
    setSlug,
    displayName,
    setDisplayName,
    autoBrief,
    setAutoBrief,
    autoBusy,
    catalog,
    catalogLoading,
    selSkills,
    setSelSkills,
    selMcp,
    setSelMcp,
    profile,
    setProfile,
    brief,
    setBrief,
    genResult,
    genBusy,
    newAvatar,
    setNewAvatar,
    createOpen,
    setCreateOpen,
    avatarOpen,
    setAvatarOpen,
    error,
    setError,
    homeFiles,
    homeFile,
    setHomeFile,
    message,
    setMessage,
    notice,
    setNotice,
    versions,
    versionKind,
    setVersionKind,
    versionStatus,
    setVersionStatus,
    versionSelected,
    versionPageItems,
    versionTotal,
    versionPage,
    setVersionPage,
    versionSummary,
    workingSet,
    copiedSlug,
    candidates,
    rsiStatus,
    evalSuite,
    setEvalSuite,
    evalBusy,
    setEvalBusy,
    importOpen,
    setImportOpen,
    importFile,
    setImportFile,
    importPreview,
    setImportPreview,
    importMode,
    setImportMode,
    importSlug,
    setImportSlug,
    importAllow,
    setImportAllow,
    importBusy,
    setImportBusy,
    metrics,
    evaluations,
    toolsForm,
    setToolsForm,
    runtimes,
    runtimeId,
    setRuntimeId,
    roleRuntimeId,
    setRoleRuntimeId,
    roleModel, setRoleModel,
    roleEffort,
    setRoleEffort,
    refresh,
    create,
    autoCreate,
    remove,
    saveCatalog,
    selectAllCatalog,
    clearCatalog,
    saveRuntime,
    toggleSel,
    generate,
    saveProfile,
    reloadEffectiveConfig,
    copySlug,
    projection,
    currentRuntime,
    current,
    permissionHome,
    permissionRepoText,
    slugInvalid,
    visibleVersions,
    configCount,
    deletedCount,
    rsiRoleEnabled,
    currentEvolution,
    latestConfig,
    published,
    draft,
    publishRole,
    toggleVersion,
    refreshVersions,
    refreshCandidates,
    downloadVersion,
    purgeSelected,
    dedupeConfigVersions,
  };
}

export type RolesWorkspace = ReturnType<typeof useRolesWorkspace>;
