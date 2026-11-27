import React, { useEffect, useState } from "react";
import {
  CheckCircle2,
  Cloud,
  Download,
  ExternalLink,
  FileDiff,
  FolderSearch,
  History,
  Laptop,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Terminal,
} from "lucide-react";
import { apiFetch } from "../lib/api";
import type { CloudAccount, FoundryProject, FoundryResource, Watermark, WorkspaceMode } from "../types/api";
import { ActionButton, HelpTip, MaskedSecretInput, ModuleGuideBanner, UndoToastBar } from "./ActionPrimitives";

interface ScanFinding {
  id: string;
  category: string;
  severity: "critical" | "high" | "medium";
  file_path: string;
  line?: number;
  title: string;
  detail: string;
  remediable: boolean;
}

interface VaultVersion {
  version_id: string;
  version_tag: string;
  label: string;
  scope: string;
  created_at: string;
  files_count: number;
  tracked_files: string[];
}

export const LocalRadarAndVaultView: React.FC = () => {
  const [scope, setScope] = useState<"sandbox" | "user_home">("sandbox");
  const [loading, setLoading] = useState(false);
  const [report, setReport] = useState<{
    local_posture_score: number;
    scanned_root: string;
    scanned_files_count: number;
    findings: ScanFinding[];
    local_ai: {
      os: string;
      arch: string;
      running_services: Array<{ engine: string; label: string; port: number; bind_address: string; exposed_lan: boolean; endpoint: string; models: string[] }>;
      cached_weights: Array<{ source: string; cache_dir: string; models: string[]; size_mb: number }>;
    };
    vault_versions: VaultVersion[];
  } | null>(null);

  const [diffPreview, setDiffPreview] = useState<Array<{ file_path: string; mode_change: string; unified_diff: string }> | null>(null);
  const [commitLabel, setCommitLabel] = useState("收敛散落明文 Key 并加固 0600 权限");
  const [notice, setNotice] = useState<string | null>(null);

  const runScan = async (targetScope = scope) => {
    setLoading(true);
    setDiffPreview(null);
    try {
      const res = await apiFetch<NonNullable<typeof report>>("/api/v1/local/scan", {
        method: "POST",
        body: JSON.stringify({ scan_scope: targetScope }),
      });
      setReport(res);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void runScan("sandbox");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const previewDiff = async () => {
    const res = await apiFetch<{ diffs: Array<{ file_path: string; mode_change: string; unified_diff: string }> }>("/api/v1/local/harden", {
      method: "POST",
      body: JSON.stringify({ scan_scope: scope, preview_only: true, commit_label: commitLabel }),
    });
    setDiffPreview(res.diffs);
  };

  const applyHardening = async () => {
    const res = await apiFetch<{ version: VaultVersion }>("/api/v1/local/harden", {
      method: "POST",
      body: JSON.stringify({ scan_scope: scope, preview_only: false, commit_label: commitLabel }),
    });
    setNotice(`已完成加固并创建加密快照 ${res.version.version_tag} (${res.version.version_id})，可随时一键回滚！`);
    setDiffPreview(null);
    await runScan(scope);
  };

  const rollbackToVersion = async (versionId: string) => {
    const res = await apiFetch<{ version_tag: string; restored_files: string[]; removed_files: string[] }>("/api/v1/local/vault/rollback", {
      method: "POST",
      body: JSON.stringify({ version_id: versionId }),
    });
    setNotice(`已无损回滚至 ${res.version_tag}（还原 ${res.restored_files.length} 个文件，清理新增 ${res.removed_files.length} 个文件）！`);
    await runScan(scope);
  };

  return (
    <div className="space-y-6">
      <ModuleGuideBanner
        storageKey="local_radar_vault"
        title="本机 AI 环境体检与多版本时间机器 (Config Vault)"
        summary="无需依赖 az CLI 即可探测本机运行的模型与缓存，并在不破坏现有配置的前提下提供随时可回滚的安全加固"
        steps={[
          { label: "① 100% 本地只读扫描", detail: "检测明文 Key 散落、.gitignore 缺失、0644 权限过宽及局域网裸奔端口，明文绝不出本机。" },
          { label: "② 先看 Diff 再签字", detail: "先预览红绿对比差异，保留全部注释与无关别名，确认后生成 SHA-256 校验快照。" },
          { label: "③ 多版本穿梭回滚", detail: "支持在网页或断网终端执行 fg-cli vault rollback v1 秒级恢复任意历史版本。" },
        ]}
      />

      {/* Scope Switcher Banner */}
      <div className="apple-card p-5 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <Laptop className="h-5 w-5 text-[#0071E3]" />
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">本机 Foundry / AI 模型雷达与配置时间机器 (Config Vault)</h3>
            <p className="text-[12px] text-[#86868B]">
              免外部 CLI 发现本机模型服务与缓存 · 只读扫描明文泄露与权限隐患 · Git 级多版本快照随时一键回滚
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
          <button
            type="button"
            onClick={() => {
              setScope("sandbox");
              void runScan("sandbox");
            }}
            className={`rounded-lg px-3 py-1.5 font-medium transition ${
              scope === "sandbox" ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154]"
            }`}
          >
            隔离演练沙箱 (不碰真实 ~/.codex)
          </button>
          <button
            type="button"
            onClick={() => {
              setScope("user_home");
              void runScan("user_home");
            }}
            className={`rounded-lg px-3 py-1.5 font-medium transition ${
              scope === "user_home" ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154]"
            }`}
          >
            本机主目录只读体检 (~/)
          </button>
        </div>
      </div>

      {notice && (
        <div className="apple-card p-4 border-l-4 border-l-emerald-500 text-[13px] text-emerald-800 flex items-center gap-2">
          <CheckCircle2 className="h-4 w-4 text-emerald-600 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {report && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          {/* Left: Zero-CLI Local AI Radar */}
          <div className="apple-card p-6 space-y-4">
            <div className="flex items-center justify-between">
              <div>
                <h4 className="text-[14px] font-semibold text-[#1D1D1F]">本机模型与缓存雷达</h4>
                <p className="text-[11px] font-mono-tabular text-[#86868B]">{report.local_ai.os} · {report.local_ai.arch}</p>
              </div>
              <button type="button" onClick={() => void runScan(scope)} className="rounded-full p-1.5 hover:bg-[#F5F5F7]">
                <RefreshCw className={`h-4 w-4 text-[#515154] ${loading ? "animate-spin" : ""}`} />
              </button>
            </div>

            <div className="space-y-2.5 text-[12px]">
              <div className="text-[11px] font-medium text-[#86868B]">运行中本地推理服务（含动态端口探测）</div>
              {report.local_ai.running_services.length === 0 ? (
                <div className="rounded-xl bg-[#F5F5F7]/70 p-3 text-[#86868B]">
                  当前未检测到运行中的本机推理端口（自动支持 Foundry Local 动态端口、Ollama、vLLM、LM Studio）。
                </div>
              ) : (
                report.local_ai.running_services.map((s) => (
                  <div key={s.port} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3">
                    <div className="flex items-center justify-between font-medium text-[#1D1D1F]">
                      <span>{s.label}</span>
                      <span className={`font-mono-tabular text-[11px] ${s.exposed_lan ? "text-red-600" : "text-emerald-600"}`}>
                        {s.bind_address}:{s.port}
                      </span>
                    </div>
                    {s.models.length > 0 && (
                      <div className="mt-1 text-[11px] font-mono-tabular text-[#515154]">Models: {s.models.join(", ")}</div>
                    )}
                  </div>
                ))
              )}

              <div className="text-[11px] font-medium text-[#86868B] pt-2">离线模型权重缓存目录</div>
              {report.local_ai.cached_weights.length === 0 ? (
                <div className="rounded-xl bg-[#F5F5F7]/70 p-3 text-[#86868B]">未检测到 ~/.foundry 或 ~/.ollama 离线缓存包。</div>
              ) : (
                report.local_ai.cached_weights.map((c) => (
                  <div key={c.cache_dir} className="rounded-xl bg-[#F5F5F7]/70 p-3 space-y-1">
                    <div className="flex justify-between font-medium">
                      <span>{c.source}</span>
                      <span className="font-mono-tabular">{c.size_mb} MB</span>
                    </div>
                    <div className="text-[11px] font-mono-tabular text-[#515154] truncate">{c.models.join(", ")}</div>
                  </div>
                ))
              )}
            </div>
          </div>

          {/* Right 2 cols: 5D Security Posture Findings + Visual Diff Hardening */}
          <div className="apple-card p-6 lg:col-span-2 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="flex items-center gap-2">
                  <FolderSearch className="h-4 w-4 text-[#0071E3]" />
                  <h4 className="text-[15px] font-semibold text-[#1D1D1F]">
                    5 维本地环境安全体检 · 评分 <span className="font-mono-tabular">{report.local_posture_score}/100</span>
                  </h4>
                </div>
                <p className="text-[11px] font-mono-tabular text-[#86868B] mt-0.5">
                  扫描路径: {report.scanned_root} ({report.scanned_files_count} 个配置文件 · 全程只读且敏感值本地内存打码)
                </p>
              </div>

              {scope === "sandbox" && report.findings.some((f) => f.remediable) && (
                <div className="flex items-center gap-2">
                  <ActionButton
                    variant="secondary"
                    label="1. 预览加固 Diff"
                    busyLabel="生成 Diff..."
                    doneLabel="Diff 已生成"
                    icon={<FileDiff className="h-3.5 w-3.5" />}
                    onClick={previewDiff}
                  />
                  <ActionButton
                    variant="primary"
                    disabled={!diffPreview}
                    label="2. 生成快照并加固"
                    busyLabel="创建快照加固中..."
                    doneLabel="已完成加固"
                    actionHint={!diffPreview ? "请先点击「1. 预览加固 Diff」核对变更后再执行加固" : "生成加密快照并原子加固"}
                    icon={<ShieldCheck className="h-3.5 w-3.5" />}
                    onClick={applyHardening}
                  />
                </div>
              )}
            </div>

            {scope === "user_home" && (
              <div className="rounded-xl bg-amber-50/80 border border-amber-500/20 px-3.5 py-2 text-[12px] text-amber-900">
                安全保护已开启：对真实主目录 (`~/`) 默认锁定为<strong>纯只读体检模式</strong>，绝不自动改写你现有的 `~/.codex/config.toml`。
              </div>
            )}

            <div className="space-y-2.5">
              {report.findings.length === 0 ? (
                <div className="rounded-xl bg-emerald-50/60 border border-emerald-500/20 p-5 text-[13px] text-emerald-800">
                  ✓ 当前目录全部通过 5 维安全基线检查（无明文泄露、无 `.gitignore` 缺失、文件权限已收敛为 `0600`）。
                </div>
              ) : (
                report.findings.map((f) => (
                  <div key={f.id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/55 p-3.5 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                            f.severity === "critical"
                              ? "bg-red-600 text-white"
                              : f.severity === "high"
                              ? "bg-amber-500/20 text-amber-900"
                              : "bg-black/10 text-[#1D1D1F]"
                          }`}
                        >
                          {f.severity}
                        </span>
                        <span className="text-[13px] font-semibold text-[#1D1D1F]">{f.title}</span>
                      </div>
                      <span className="text-[11px] font-mono-tabular text-[#86868B]">{f.category}</span>
                    </div>
                    <p className="text-[12px] text-[#515154]">{f.detail}</p>
                  </div>
                ))
              )}
            </div>

            {diffPreview && (
              <div className="space-y-2 pt-2">
                <div className="flex items-center justify-between text-[12px]">
                  <span className="font-semibold text-[#1D1D1F]">变更预览 (Unified Diff · 保留全部注释与无关配置)</span>
                  <input
                    value={commitLabel}
                    onChange={(e) => setCommitLabel(e.target.value)}
                    className="w-64 rounded-lg border border-black/10 bg-white px-2.5 py-1 text-[11px]"
                    placeholder="输入版本备注..."
                  />
                </div>
                {diffPreview.map((d) => (
                  <pre key={d.file_path} className="rounded-xl bg-[#1D1D1F] p-3.5 text-[11px] text-white/90 font-mono-tabular overflow-x-auto">
                    {`# ${d.file_path} (${d.mode_change})\n${d.unified_diff}`}
                  </pre>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Git-like Time-Machine Vault Versions */}
      <div className="apple-card p-6 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-[#0071E3]" />
            <h4 className="text-[15px] font-semibold text-[#1D1D1F]">Config Vault 多版本历史时间轴（支持断网 CLI 随时回滚）</h4>
          </div>
          <span className="text-[11px] font-mono-tabular text-[#86868B]">
            离线逃生命令: .venv/bin/fg-cli vault rollback v1
          </span>
        </div>

        {!report || report.vault_versions.length === 0 ? (
          <div className="text-[12px] text-[#86868B]">
            暂无历史快照。在上方「隔离演练沙箱」点击「预览加固 Diff → 生成快照并加固」，即可体验 v1/v2 多版本一键穿梭回滚。
          </div>
        ) : (
          <div className="space-y-2">
            {report.vault_versions.map((v) => (
              <div key={v.version_id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3.5 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="rounded-md bg-[#1D1D1F] px-2 py-0.5 text-[11px] font-mono-tabular font-semibold text-white">
                      {v.version_tag}
                    </span>
                    <span className="text-[13px] font-semibold text-[#1D1D1F]">{v.label}</span>
                    <span className="text-[11px] font-mono-tabular text-[#86868B]">{v.created_at}</span>
                  </div>
                  <div className="mt-1 text-[11px] font-mono-tabular text-[#515154]">
                    SHA-256 已校验 · 保护 {v.files_count} 个文件: {v.tracked_files.map((p) => p.split("/").pop()).join(", ")}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void rollbackToVersion(v.version_id)}
                  className="inline-flex items-center gap-1.5 rounded-full border border-black/15 bg-white px-3.5 py-1.5 text-[12px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
                >
                  <RotateCcw className="h-3.5 w-3.5 text-[#0071E3]" /> 回滚至此版本前状态
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

export const SettingsAndOnboardingView: React.FC<{
  resources: FoundryResource[];
  projects: FoundryProject[];
  deployments: Watermark[];
  onRefreshAll: () => Promise<void>;
}> = ({ resources, projects, deployments, onRefreshAll }) => {
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>("azure_live");
  const [authMethod, setAuthMethod] = useState<"az_cli" | "service_principal" | "bearer_token">("az_cli");
  const [tenantId, setTenantId] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [bearerToken, setBearerToken] = useState("");
  const [aliasMissing, setAliasMissing] = useState(false);
  const [pendingDeleteAcct, setPendingDeleteAcct] = useState<{ acct: CloudAccount; timerId: number } | null>(null);
  const [preferAzCli, setPreferAzCli] = useState(true);
  const [selectedSubs, setSelectedSubs] = useState<string[]>([]);
  const [brainResource, setBrainResource] = useState("");
  const [brainDeployment, setBrainDeployment] = useState("gpt-6.2-sol");
  const [rtResource, setRtResource] = useState("");
  const [rtDeployment, setRtDeployment] = useState("gpt-realtime-2.1");

  const [subsList, setSubsList] = useState<Array<{ id: string; name: string; is_default: boolean }>>([]);
  const [subFilter, setSubFilter] = useState("");
  const [azProbe, setAzProbe] = useState<Record<string, unknown> | null>(null);
  const [daemonInfo, setDaemonInfo] = useState<Record<string, unknown> | null>(null);
  const [daemonLogs, setDaemonLogs] = useState<string[] | null>(null);
  const [accounts, setAccounts] = useState<CloudAccount[]>([]);
  const [newAcctAlias, setNewAcctAlias] = useState("");
  const [newAcctEnv, setNewAcctEnv] = useState<"AzureCloud" | "AzureChinaCloud">("AzureCloud");
  const [newAcctAuth, setNewAcctAuth] = useState<"isolated_az_profile" | "service_principal">("isolated_az_profile");
  const [newSpTenant, setNewSpTenant] = useState("");
  const [newSpClient, setNewSpClient] = useState("");
  const [newSpSecret, setNewSpSecret] = useState("");
  const [acctDeviceCode, setAcctDeviceCode] = useState<{ accountId: string; code?: string; url?: string } | null>(null);
  const [azActionMsg, setAzActionMsg] = useState<string | null>(null);
  const [deviceLoginInfo, setDeviceLoginInfo] = useState<{ user_code?: string; verification_url?: string; message?: string } | null>(null);
  const [saving, setSaving] = useState(false);

  const loadSettings = async () => {
    const [conn, subs, dm, accts] = await Promise.all([
      apiFetch<{
        settings: {
          workspace_mode: WorkspaceMode;
          auth_method: "az_cli" | "service_principal" | "bearer_token";
          tenant_id: string;
          client_id: string;
          selected_subscriptions: string[];
          prefer_az_cli_mutations: boolean;
          brain_resource_name: string;
          brain_deployment: string;
          realtime_resource_name: string;
          realtime_deployment: string;
        };
        az_cli: Record<string, unknown>;
      }>("/api/v1/settings/connection"),
      apiFetch<{ items: Array<{ id: string; name: string; is_default: boolean; account_alias?: string }> }>("/api/v1/settings/subscriptions"),
      apiFetch<Record<string, unknown>>("/api/v1/system/daemon"),
      apiFetch<{ items: CloudAccount[] }>("/api/v1/accounts"),
    ]);
    setDaemonInfo(dm);
    setAccounts(accts.items);
    const s = conn.settings;
    setWorkspaceMode(s.workspace_mode);
    setAuthMethod(s.auth_method);
    setTenantId(s.tenant_id || "");
    setClientId(s.client_id || "");
    setPreferAzCli(s.prefer_az_cli_mutations);
    setSelectedSubs(s.selected_subscriptions || []);
    setBrainResource(s.brain_resource_name || (resources[0]?.name ?? ""));
    setBrainDeployment(s.brain_deployment || "gpt-6.2-sol");
    setRtResource(s.realtime_resource_name || (resources[0]?.name ?? ""));
    setRtDeployment(s.realtime_deployment || "gpt-realtime-2.1");
    setAzProbe(conn.az_cli);
    setSubsList(subs.items);
  };

  useEffect(() => {
    void loadSettings();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const saveAndSync = async (nextMode?: WorkspaceMode) => {
    setSaving(true);
    try {
      const targetMode = nextMode ?? workspaceMode;
      await apiFetch("/api/v1/settings/connection", {
        method: "PUT",
        body: JSON.stringify({
          workspace_mode: targetMode,
          auth_method: authMethod,
          tenant_id: tenantId,
          client_id: clientId,
          client_secret: clientSecret,
          bearer_token: bearerToken,
          selected_subscriptions: selectedSubs,
          prefer_az_cli_mutations: preferAzCli,
          brain_resource_name: brainResource,
          brain_deployment: brainDeployment,
          realtime_resource_name: rtResource,
          realtime_deployment: rtDeployment,
        }),
      });
      setWorkspaceMode(targetMode);
      setAzActionMsg(`已保存连接与自举大脑配置（当前模式：${targetMode === "azure_live" ? "Azure Live 真实生产资产" : "独立 Demo 沙箱"}）！`);
      await onRefreshAll();
    } finally {
      setSaving(false);
    }
  };

  const handleAzInstall = async (dryRun: boolean) => {
    const res = await apiFetch<{ status: string; command: string; message: string }>("/api/v1/settings/az-cli/install", {
      method: "POST",
      body: JSON.stringify({ method: "auto", dry_run: dryRun }),
    });
    setAzActionMsg(`${res.message} (${res.command})`);
    await loadSettings();
  };

  const handleDeviceCodeLogin = async () => {
    const res = await apiFetch<{ user_code?: string; verification_url?: string; message?: string }>("/api/v1/settings/az-cli/device-login", {
      method: "POST",
    });
    setDeviceLoginInfo(res);
  };

  const toggleSub = (id: string) => {
    setSelectedSubs((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const filteredSubs = subsList.filter(
    (s) => !subFilter || s.name.toLowerCase().includes(subFilter.toLowerCase()) || s.id.includes(subFilter)
  );

  return (
    <div className="space-y-6">
      {/* 1. Workspace Physical Isolation Switcher */}
      <div className="apple-card p-6 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <Cloud className="h-5 w-5 text-[#0071E3]" />
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">环境连接与自举大脑设置中心 (Onboarding & Settings)</h3>
            <p className="text-[12px] text-[#86868B]">
              真实云资产 (`foundry_guard_live.db`) 与演示沙箱 (`foundry_guard_demo.db`) 100% 物理分库隔离，绝不混显假数据
            </p>
          </div>
        </div>

        <div className="flex items-center gap-1.5 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
          <button
            type="button"
            onClick={() => void saveAndSync("azure_live")}
            className={`rounded-lg px-3.5 py-1.5 font-medium transition ${
              workspaceMode === "azure_live" ? "bg-[#1D1D1F] text-white shadow-xs" : "text-[#515154]"
            }`}
          >
            ● Azure Live 真实环境
          </button>
          <button
            type="button"
            onClick={() => void saveAndSync("demo_sandbox")}
            className={`rounded-lg px-3.5 py-1.5 font-medium transition ${
              workspaceMode === "demo_sandbox" ? "bg-[#1D1D1F] text-white shadow-xs" : "text-[#515154]"
            }`}
          >
            Demo 独立演示沙箱
          </button>
        </div>
      </div>

      {azActionMsg && (
        <div className="apple-card p-3.5 text-[12px] font-mono-tabular text-emerald-800 bg-emerald-50/70 border-emerald-500/20">
          ✓ {azActionMsg}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* 2. Optional Azure CLI One-Click Installer & Hybrid Credential Setup */}
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Terminal className="h-4 w-4 text-[#0071E3]" />
              <h4 className="text-[14px] font-semibold text-[#1D1D1F]">自适应连接通道 & 可选一键安装 Azure CLI</h4>
            </div>
            <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular">
              {azProbe?.az_installed ? `az v${String(azProbe.az_version)}` : "未安装 az (裸机免依赖可用)"}
            </span>
          </div>

          <div className="grid grid-cols-3 gap-1.5 rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
            {(
              [
                ["az_cli", "本机 az 混合加速 (推荐)"],
                ["service_principal", "纯 HTTPS SP 免 CLI"],
                ["bearer_token", "直传 Bearer Token"],
              ] as const
            ).map(([m, label]) => (
              <button
                key={m}
                type="button"
                onClick={() => setAuthMethod(m)}
                className={`rounded-lg py-1.5 font-medium transition ${
                  authMethod === m ? "bg-white text-[#1D1D1F] shadow-xs" : "text-[#515154]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          {authMethod === "az_cli" ? (
            <div className="rounded-xl bg-[#F5F5F7]/70 p-4 space-y-3 text-[12px]">
              <div className="font-mono-tabular text-[11px] text-[#515154]">
                检测系统: {String(azProbe?.distro || "macos")} ({String(azProbe?.arch || "arm64")}) · 路径: {String(azProbe?.az_binary_path || "未安装")}
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => void handleAzInstall(true)}
                  className="inline-flex items-center gap-1.5 rounded-full border border-black/15 bg-white px-3 py-1.5 text-[11px] font-medium hover:bg-black/5"
                >
                  预演安装命令 ({String(azProbe?.recommended_install_method || "auto")})
                </button>
                <button
                  type="button"
                  onClick={() => void handleAzInstall(false)}
                  className="inline-flex items-center gap-1.5 rounded-full bg-[#1D1D1F] px-3.5 py-1.5 text-[11px] font-medium text-white hover:bg-black"
                >
                  <Download className="h-3 w-3" /> {azProbe?.az_installed ? "检测校验 az (已存在自动跳过)" : "一键自动安装 Azure CLI"}
                </button>
                <button
                  type="button"
                  onClick={() => void handleDeviceCodeLogin()}
                  className="inline-flex items-center gap-1.5 rounded-full bg-[#0071E3] px-3.5 py-1.5 text-[11px] font-medium text-white hover:bg-[#0062C4]"
                >
                  网页设备码授权登录 (az login)
                </button>
              </div>

              {deviceLoginInfo?.user_code && (
                <div className="rounded-xl border border-[#0071E3]/30 bg-white p-3 space-y-1">
                  <div className="text-[12px] font-semibold text-[#1D1D1F]">
                    设备授权码：<span className="font-mono-tabular text-[15px] text-[#0071E3]">{deviceLoginInfo.user_code}</span>
                  </div>
                  <a
                    href={deviceLoginInfo.verification_url || "https://microsoft.com/devicelogin"}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-[11px] text-[#0071E3] hover:underline"
                  >
                    点击打开 {deviceLoginInfo.verification_url} 输入上方验证码完成登录 <ExternalLink className="h-3 w-3" />
                  </a>
                </div>
              )}

              <label className="flex items-center gap-2 text-[11px] text-[#515154]">
                <input type="checkbox" checked={preferAzCli} onChange={(e) => setPreferAzCli(e.target.checked)} />
                写操作优先调用本机原生 `az` CLI 并生成等效审计命令
              </label>
            </div>
          ) : authMethod === "bearer_token" ? (
            <div className="space-y-2 text-[12px]">
              <label className="block text-[11px] text-[#86868B]">
                短期 Entra ID / ARM Bearer Token（信封加密存储 · 适合临时诊断与免装 CLI 接入）
              </label>
              <MaskedSecretInput
                placeholder="粘贴 eyJ0eXAiOiJKV1Qi... 访问令牌"
                value={bearerToken}
                onChange={setBearerToken}
                ariaLabel="Bearer Token"
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[12px]"
              />
            </div>
          ) : (
            <div className="space-y-2.5 text-[12px]">
              <input
                placeholder="Microsoft Entra Tenant ID"
                autoComplete="off"
                spellCheck={false}
                value={tenantId}
                onChange={(e) => setTenantId(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
              <input
                placeholder="App Registration Client ID"
                autoComplete="off"
                spellCheck={false}
                value={clientId}
                onChange={(e) => setClientId(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
              <MaskedSecretInput
                placeholder="Client Secret (纯 HTTPS 免 CLI 直连 Azure ARM)"
                value={clientSecret}
                onChange={setClientSecret}
                ariaLabel="Client Secret"
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 text-[12px]"
              />
            </div>
          )}

          {/* Self-Hosting AI Brain Selector */}
          <div className="border-t border-black/[0.06] pt-4 space-y-3">
            <div className="flex items-center gap-1.5 text-[13px] font-semibold text-[#1D1D1F]">
              <Sparkles className="h-4 w-4 text-[#0071E3]" /> 绑定平台自举“AI 纠偏与语音大脑”
            </div>
            <div className="grid grid-cols-2 gap-2.5 text-[12px]">
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">语义纠偏所属资源</label>
                <select
                  value={brainResource}
                  onChange={(e) => setBrainResource(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-2.5 py-2 font-mono-tabular"
                >
                  {resources.map((r) => (
                    <option key={r.id} value={r.name}>{r.name} ({r.region})</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">纠偏推理部署 (如 gpt-6.2-sol)</label>
                <select
                  value={brainDeployment}
                  onChange={(e) => setBrainDeployment(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-2.5 py-2 font-mono-tabular"
                >
                  {Array.from(new Set(["gpt-6.2-sol", "gpt-5.4-mini", "gpt-5.4", ...deployments.map((d) => d.deployment_name)])).map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              </div>
            </div>
          </div>
        </div>

        {/* 3. Multi-Subscription Picker & Discovered Foundry Projects */}
        <div className="apple-card p-6 flex flex-col justify-between space-y-4">
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <div>
                <h4 className="text-[14px] font-semibold text-[#1D1D1F]">订阅纳管范围选择 ({subsList.length} 个可用订阅)</h4>
                <p className="text-[11px] text-[#86868B]">不勾选时默认同步当前激活订阅；支持搜索并勾选多个订阅并发拉取</p>
              </div>
            </div>

            <input
              type="search"
              autoComplete="off"
              spellCheck={false}
              placeholder="搜索订阅名称或 Subscription ID (如 MCAPS)..."
              value={subFilter}
              onChange={(e) => setSubFilter(e.target.value)}
              className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 text-[12px]"
            />

            <div className="max-h-48 overflow-y-auto divide-y divide-black/[0.05] rounded-xl border border-black/[0.06] bg-[#F5F5F7]/40 px-3">
              {filteredSubs.length === 0 ? (
                <div className="py-6 text-center text-[12px] text-[#86868B]">未读取到订阅列表（请确认已登录 Azure CLI 或配置 SP）</div>
              ) : (
                filteredSubs.slice(0, 40).map((s) => (
                  <label key={s.id} className="flex items-center justify-between py-2 text-[12px] cursor-pointer">
                    <div className="flex items-center gap-2 min-w-0">
                      <input
                        type="checkbox"
                        checked={selectedSubs.includes(s.id) || (selectedSubs.length === 0 && s.is_default)}
                        onChange={() => toggleSub(s.id)}
                      />
                      <span className="truncate font-medium text-[#1D1D1F]">{s.name}</span>
                    </div>
                    <span className="shrink-0 font-mono-tabular text-[10px] text-[#86868B]">
                      {s.is_default ? "Default · " : ""}{s.id.slice(0, 8)}...
                    </span>
                  </label>
                ))
              )}
            </div>

            {projects.length > 0 && (
              <div className="pt-1">
                <div className="text-[11px] font-medium text-[#86868B] mb-1.5">已同步发现的 Foundry v2 子项目 (Projects)</div>
                <div className="space-y-1.5">
                  {projects.map((p) => (
                    <div key={p.id} className="rounded-lg bg-[#F5F5F7] px-3 py-1.5 text-[11px] font-mono-tabular flex justify-between">
                      <span className="font-semibold text-[#1D1D1F]">{p.resource_name} / {p.project_name}</span>
                      <span className="text-[#86868B]">{p.region} · RG: {p.resource_group}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          <ActionButton
            size="full"
            disabled={saving}
            label="保存连接设置并全树同步 Azure Foundry"
            busyLabel="正在并发同步订阅资产与模型目录..."
            doneLabel="云端资产同步完成"
            actionHint="保存订阅与自举大脑设置，并立即拉取最新 Foundry 资源、Project、模型部署与区域配额"
            onClick={() => saveAndSync()}
          />
        </div>
      </div>

      {/* 4. Multi-Account / Multi-Tenant Connector Pool (Isolated AZURE_CONFIG_DIR + SP) */}
      <div className="apple-card p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h4 className="text-[15px] font-semibold text-[#1D1D1F]">
              多 Azure 账号 / 跨租户连接池（支持多账号并存，绝不覆盖本机 `~/.azure`）
              <HelpTip
                term="多账号隔离共存原理"
                what="新增的隔离 CLI 账号会自动分配专属的 AZURE_CONFIG_DIR 沙箱目录；即使同时登录个人测试号、公司生产号或世纪互联账号，彼此令牌也完全隔离、互不踢号。"
              />
            </h4>
            <p className="text-[12px] text-[#86868B]">支持同时纳管全球版 AzureCloud 与世纪互联 AzureChinaCloud 下的多个租户与订阅</p>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {accounts.map((ac) => (
            <div key={ac.id} className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/60 p-4 flex flex-col justify-between gap-3">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <span className={`h-2 w-2 rounded-full ${ac.enabled ? "bg-emerald-500" : "bg-[#86868B]"}`} />
                    <span className="text-[13px] font-semibold text-[#1D1D1F]">{ac.alias}</span>
                    <span className="rounded bg-white px-2 py-0.5 text-[10px] font-mono-tabular border border-black/[0.05]">
                      {ac.cloud_env}
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] font-mono-tabular text-[#515154]">
                    模式: {ac.auth_type} {ac.user_principal ? `· ${ac.user_principal}` : ""} · 已发现 {ac.discovered_subscriptions.length} 个订阅
                  </div>
                </div>

                {ac.id !== "acct-host-default" && (
                  <button
                    type="button"
                    onClick={() => {
                      setAccounts((prev) => prev.filter((x) => x.id !== ac.id));
                      const tid = window.setTimeout(async () => {
                        setPendingDeleteAcct(null);
                        await apiFetch(`/api/v1/accounts/${ac.id}`, { method: "DELETE" });
                        await loadSettings();
                        await onRefreshAll();
                      }, 3500);
                      setPendingDeleteAcct({ acct: ac, timerId: tid });
                    }}
                    className="text-[11px] text-[#515154] hover:text-red-600"
                  >
                    移除
                  </button>
                )}
              </div>

              {ac.auth_type === "isolated_az_profile" && (
                <div className="flex items-center justify-between gap-2 pt-1">
                  <span className="text-[10px] font-mono-tabular text-[#86868B] truncate">隔离目录: {ac.az_config_dir.split("/").slice(-2).join("/")}</span>
                  <ActionButton
                    size="sm"
                    variant="blue"
                    label="扫码登录此隔离账号"
                    busyLabel="申请验证码..."
                    doneLabel="验证码已生成"
                    onClick={async () => {
                      const flow = await apiFetch<{ user_code?: string; verification_url?: string }>(`/api/v1/accounts/${ac.id}/device-login`, {
                        method: "POST",
                      });
                      setAcctDeviceCode({ accountId: ac.id, code: flow.user_code, url: flow.verification_url });
                    }}
                  />
                </div>
              )}

              {acctDeviceCode?.accountId === ac.id && acctDeviceCode.code && (
                <div className="rounded-xl bg-white border border-[#0071E3]/30 p-2.5 text-[11px]">
                  验证码 <strong className="font-mono-tabular text-[#0071E3] text-[13px]">{acctDeviceCode.code}</strong> ·{" "}
                  <a href={acctDeviceCode.url || "https://microsoft.com/devicelogin"} target="_blank" rel="noreferrer" className="text-[#0071E3] underline">
                    点击打开登录页
                  </a>
                </div>
              )}
            </div>
          ))}
        </div>

        <div className="rounded-2xl border border-dashed border-black/15 p-4 space-y-3 text-[12px]">
          <div className="font-semibold text-[#1D1D1F]">+ 新增额外 Azure 账号 / 租户连接器</div>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
            <input
              placeholder="账号别名 (必填，如：集团生产租户)"
              value={newAcctAlias}
              onChange={(e) => {
                setNewAcctAlias(e.target.value);
                if (aliasMissing) setAliasMissing(false);
              }}
              className={`rounded-xl border px-3 py-1.5 ${
                aliasMissing ? "border-amber-500 ring-2 ring-amber-500/30 bg-amber-50/30" : "border-black/10 bg-[#F5F5F7]/70"
              }`}
            />
            <select
              value={newAcctEnv}
              onChange={(e) => setNewAcctEnv(e.target.value as "AzureCloud" | "AzureChinaCloud")}
              className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5"
            >
              <option value="AzureCloud">AzureCloud (全球公有云)</option>
              <option value="AzureChinaCloud">AzureChinaCloud (世纪互联)</option>
            </select>
            <select
              value={newAcctAuth}
              onChange={(e) => setNewAcctAuth(e.target.value as "isolated_az_profile" | "service_principal")}
              className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5"
            >
              <option value="isolated_az_profile">隔离 az 扫码登录 (不顶掉现有账号)</option>
              <option value="service_principal">Service Principal (免 CLI)</option>
            </select>
          </div>

          {newAcctAuth === "service_principal" && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <input
                placeholder="Tenant ID"
                autoComplete="off"
                spellCheck={false}
                value={newSpTenant}
                onChange={(e) => setNewSpTenant(e.target.value)}
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 font-mono-tabular"
              />
              <input
                placeholder="Client ID"
                autoComplete="off"
                spellCheck={false}
                value={newSpClient}
                onChange={(e) => setNewSpClient(e.target.value)}
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 font-mono-tabular"
              />
              <MaskedSecretInput
                placeholder="Client Secret"
                value={newSpSecret}
                onChange={setNewSpSecret}
                ariaLabel="Multi-Account Client Secret"
                className="rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-1.5 text-[12px]"
              />
            </div>
          )}

          <div className="flex justify-end">
            <ActionButton
              size="sm"
              label="添加账号至连接池"
              busyLabel="注册连接器..."
              doneLabel="账号已添加"
              onClick={async () => {
                if (!newAcctAlias.trim()) {
                  setAliasMissing(true);
                  return false;
                }
                await apiFetch("/api/v1/accounts", {
                  method: "POST",
                  body: JSON.stringify({
                    alias: newAcctAlias.trim(),
                    cloud_env: newAcctEnv,
                    auth_type: newAcctAuth,
                    tenant_id: newSpTenant,
                    client_id: newSpClient,
                    client_secret: newSpSecret,
                  }),
                });
                setNewAcctAlias("");
                setNewSpSecret("");
                await loadSettings();
                await onRefreshAll();
                return true;
              }}
            />
          </div>
        </div>
      </div>

      <UndoToastBar
        message={pendingDeleteAcct ? `即将移除账号「${pendingDeleteAcct.acct.alias}」` : null}
        onUndo={() => {
          if (pendingDeleteAcct) {
            window.clearTimeout(pendingDeleteAcct.timerId);
            setAccounts((prev) => [...prev, pendingDeleteAcct.acct]);
            setPendingDeleteAcct(null);
          }
        }}
        onDismiss={() => setPendingDeleteAcct(null)}
      />

      {/* 5. Production Long-Running Service Daemon Card (Full Lifecycle + Online Log Viewer) */}
      {daemonInfo && (
        <div className="apple-card p-6 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-5 w-5 text-emerald-600" />
              <div>
                <h4 className="text-[15px] font-semibold text-[#1D1D1F]">
                  生产级常驻后台守护服务全生命周期管理（`service-ctl.sh`）
                </h4>
                <p className="text-[12px] text-[#86868B]">
                  支持 `install / start / stop / restart / reload / upgrade / enable / disable / status / logs -f` 全套指令
                </p>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <span className="rounded-full bg-emerald-500/12 px-3 py-1 text-[11px] font-mono-tabular font-semibold text-emerald-800">
                ● PID {String(daemonInfo.pid)} · {String(daemonInfo.supervisor_mode)} · 运行 {String(daemonInfo.uptime_seconds)}s
              </span>
              <ActionButton
                size="sm"
                variant="secondary"
                label={daemonLogs ? "刷新在线日志" : "查看在线服务日志"}
                busyLabel="读取中..."
                doneLabel="日志已更新"
                onClick={async () => {
                  const lg = await apiFetch<{ lines: string[] }>("/api/v1/system/logs?lines=60");
                  setDaemonLogs(lg.lines);
                }}
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 text-[12px] font-mono-tabular">
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="font-sans text-[11px] text-[#86868B]">当前监听端点</div>
              <div className="mt-1 font-semibold text-[#1D1D1F]">
                http://{String(daemonInfo.bind_host)}:{String(daemonInfo.bind_port)}
              </div>
            </div>
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="font-sans text-[11px] text-[#86868B]">后台三路采集守护线程</div>
              <div className="mt-1 font-semibold text-emerald-700">
                {daemonInfo.background_collector_alive ? "✓ 运行中 (每 120s 自动归集)" : "按需触发模式"}
              </div>
            </div>
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="font-sans text-[11px] text-[#86868B]">最近云端直连指标同步</div>
              <div className="mt-1 font-semibold text-[#1D1D1F]">
                {String(daemonInfo.last_azure_monitor_sync_at || "等待首次同步").slice(0, 19)}
              </div>
            </div>
          </div>

          {daemonLogs && (
            <pre className="rounded-xl bg-[#1D1D1F] p-3.5 text-[10px] text-emerald-300 font-mono-tabular overflow-x-auto max-h-48">
              {daemonLogs.join("\n")}
            </pre>
          )}

          <pre className="rounded-xl bg-[#1D1D1F] p-4 text-[11px] text-white/90 font-mono-tabular overflow-x-auto">
{`# 全生命周期守护进程命令（macOS launchd / Linux systemd 自适应）
./service-ctl.sh install --host 127.0.0.1 --port 8787    # 注册并启动开机自启守护服务
./service-ctl.sh stop                                    # 平滑停止服务（保留配置）
./service-ctl.sh start                                   # 随时重新启动服务（自动检测端口冲突，支持 --force）
./service-ctl.sh restart                                 # 零状态丢失平滑重启
./service-ctl.sh upgrade                                 # 一键 git pull + 自动编译变更前端 + 平滑重启
./service-ctl.sh logs -f                                 # 实时流式跟踪后台日志`}
          </pre>
        </div>
      )}
    </div>
  );
};
