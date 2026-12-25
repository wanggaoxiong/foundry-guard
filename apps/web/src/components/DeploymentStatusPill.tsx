import React, { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Copy,
  Download,
  FileJson,
  GitBranch,
  Loader2,
  Package,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  X,
} from "lucide-react";
import { API_BASE, apiFetch, copyTextSafely, getConsoleSessionToken } from "../lib/api";
import { ActionButton } from "./ActionPrimitives";

export interface DeploymentStatusPayload {
  appliance_role?: "vendor" | "customer" | string;
  can_distribute_kit?: boolean;
  sync_state:
    | "up_to_date_and_landed"
    | "behind_upstream"
    | "update_in_progress"
    | "needs_restart_or_build"
    | "rolled_back_quarantined"
    | "local_verified_offline"
    | string;
  headline: string;
  local_build: {
    version: string;
    git_sha: string;
    short_sha: string;
    built_at: string;
    started_at: string;
    uptime_seconds: number;
    runtime_mode: "docker_watchtower_sidecar" | "host_systemd_or_daemon" | string;
  };
  local_landed: {
    all_passed: boolean;
    passed_count: number;
    total_count: number;
    checks: Array<{
      id: string;
      label: string;
      ok: boolean;
      detail: string;
    }>;
  };
  upstream: {
    reachable: boolean;
    repo: string;
    branch: string;
    latest_sha: string;
    latest_short_sha: string;
    commit_title: string;
    committed_at: string;
    ci_status: string;
    ci_conclusion: string;
    checked_at: string;
  };
  guardian: {
    online: boolean;
    status: string;
    update_policy?: "auto" | "pinned" | string;
    available_upstream_id?: string;
    heartbeat_at: string;
    last_checked_at: string;
    last_updated_at: string;
    current_image_id: string;
    last_known_good_id: string;
    previous_good_id: string;
    watchtower_scope: string;
    watchtower_temporarily_paused: boolean;
    quarantined_count: number;
    pending_command: string;
    last_smoke_summary: string;
    events: Array<{ ts: string; level: string; event: string; detail: string }>;
  };
  switch_to_cicd_cmd: string;
}

interface ApplianceKitMeta {
  appliance_role: "vendor" | "customer" | string;
  can_distribute_kit: boolean;
  version: string;
  ghcr_image: string;
  kit_filename: string;
  included_files: string[];
  azure_rbac_script: string;
  offline_image_export_cmd: string;
  public_origin: string;
}

/**
 * `variant="topbar"` (default): the pill is rendered ONLY when the deployment state needs attention
 * (update available / in progress, rolled back, needs restart, failed landing checks, quarantined images).
 * `variant="about"`: always-visible, subtle version line (used in Settings → about) that opens the same dialog.
 */
export function isDeploymentStatusAbnormal(status: DeploymentStatusPayload | null): boolean {
  if (!status) return false;
  const st = status.sync_state;
  if (st === "behind_upstream" || st === "update_in_progress" || st === "rolled_back_quarantined" || st === "needs_restart_or_build") {
    return true;
  }
  if (status.local_landed && status.local_landed.all_passed === false) return true;
  if ((status.guardian?.quarantined_count || 0) > 0) return true;
  return false;
}

export const DeploymentStatusPill: React.FC<{ variant?: "topbar" | "about" }> = ({ variant = "topbar" }) => {
  const [status, setStatus] = useState<DeploymentStatusPayload | null>(null);
  const [kitMeta, setKitMeta] = useState<ApplianceKitMeta | null>(null);
  const [open, setOpen] = useState(false);
  const [modalTab, setModalTab] = useState<"local" | "customer_kit">("local");
  const [kitChannel, setKitChannel] = useState<"pinned" | "auto">("pinned");
  const [maskedLeaseCmd, setMaskedLeaseCmd] = useState<string>("");
  const [pendingSyncCopy, setPendingSyncCopy] = useState<{ label: string; text: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadStatus = useCallback(async (force = false) => {
    try {
      const data = await apiFetch<DeploymentStatusPayload>(
        `/api/v1/system/deployment-status${force ? "?force_refresh=true" : ""}`
      );
      setStatus(data);
    } catch {
      // Keep quiet on transient network blips
    }
  }, []);

  const loadKitMeta = useCallback(async () => {
    try {
      const meta = await apiFetch<ApplianceKitMeta>("/api/v1/system/appliance-kit-meta");
      setKitMeta(meta);
    } catch {
      // Optional if guest or offline
    }
  }, []);

  useEffect(() => {
    void loadStatus(false);
    const timer = window.setInterval(() => {
      void loadStatus(false);
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [loadStatus]);

  useEffect(() => {
    if (!open) return;
    if (status?.sync_state === "update_in_progress" || status?.guardian.pending_command) {
      const fastTimer = window.setInterval(() => void loadStatus(true), 3000);
      return () => window.clearInterval(fastTimer);
    }
  }, [loadStatus, open, status?.guardian.pending_command, status?.sync_state]);

  const ver = status?.local_build.version || "6.6.0";
  const st = status?.sync_state || "local_verified_offline";
  const canDistribute = status?.can_distribute_kit !== false;
  const updatePolicy = status?.guardian.update_policy === "pinned" ? "pinned" : "auto";

  const copyBlindlyWithFallback = async (rawText: string, okMsg: string, label: string) => {
    const ok = await copyTextSafely(rawText);
    if (ok) {
      setPendingSyncCopy(null);
      setNotice(okMsg);
    } else {
      setPendingSyncCopy({ label, text: rawText });
      setNotice("浏览器限制异步写入剪贴板，请点击下方「确认写入剪贴板」按钮。");
    }
  };

  const downloadCleanRoomTarball = async () => {
    const tok = getConsoleSessionToken();
    const resp = await fetch(`${API_BASE}/api/v1/system/appliance-kit.tar.gz?channel=${kitChannel}`, {
      headers: tok ? { "X-FG-Session": tok } : {},
    });
    if (!resp.ok) {
      throw new Error(`下载失败 (HTTP ${resp.status})`);
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = kitMeta?.kit_filename || `foundry-guard-appliance-v${ver}.tar.gz`;
    a.click();
    URL.revokeObjectURL(url);
    setNotice("✓ 已下载零状态净室部署包（100% 物理剥离本机数据库与密钥，客户解压执行 ./fg-deploy.sh up 即可）。");
  };

  const exportRedactedSupportBundle = async () => {
    const bundle = await apiFetch<Record<string, unknown>>("/api/v1/system/support-bundle.json");
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `foundry-guard-support-v${ver}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setNotice("✓ 已导出脱敏自检报告（不含任何邮箱、IP、对话正文或密钥）。");
  };

  const pillMeta =
    st === "up_to_date_and_landed"
      ? {
          cls: "bg-emerald-500/12 text-emerald-800 hover:bg-emerald-500/20",
          dotCls: "bg-emerald-500",
          suffixTxt: "已是最新",
        }
      : st === "behind_upstream"
        ? {
            cls: "bg-[#0071E3]/12 text-[#0071E3] hover:bg-[#0071E3]/20",
            dotCls: "bg-[#0071E3]",
            suffixTxt: "有新版本",
          }
        : st === "update_in_progress"
          ? {
              cls: "bg-[#0071E3]/12 text-[#0071E3] hover:bg-[#0071E3]/20",
              dotCls: "bg-[#0071E3]",
              suffixTxt: "落地中",
            }
          : st === "rolled_back_quarantined" || st === "needs_restart_or_build"
            ? {
                cls: "bg-amber-500/15 text-amber-900 hover:bg-amber-500/25",
                dotCls: "bg-amber-500",
                suffixTxt: st === "rolled_back_quarantined" ? "回滚保护" : "待重启",
              }
            : status && status.local_landed && status.local_landed.all_passed === false
            ? {
                cls: "bg-amber-500/15 text-amber-900 hover:bg-amber-500/25",
                dotCls: "bg-amber-500",
                suffixTxt: `核验未通过 ${status.local_landed.passed_count}/${status.local_landed.total_count}`,
              }
            : {
                cls: "bg-[#F5F5F7] text-[#515154] hover:text-[#1D1D1F]",
                dotCls: "bg-emerald-500",
                suffixTxt: "已落地",
              };

  // Topbar entry is always present (version + customer delivery kit live here); it stays quiet when healthy and
  // only becomes a coloured status pill when something needs attention.
  const isAbnormal = isDeploymentStatusAbnormal(status);
  const openDialog = () => {
    setNotice(null);
    setPendingSyncCopy(null);
    setOpen(true);
    void loadStatus(true);
    void loadKitMeta();
  };

  return (
    <>
      {variant === "about" ? (
        <button
          type="button"
          onClick={openDialog}
          title={status?.headline || "查看版本、本地落地核验与客户部署包"}
          className="inline-flex items-center gap-1.5 text-[11px] text-[#86868B] hover:text-[#1D1D1F] tabular-nums"
        >
          <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${pillMeta.dotCls}`} />
          Foundry Guard v{ver}
          {status?.local_build.short_sha ? ` · ${status.local_build.short_sha}` : ""} · {pillMeta.suffixTxt}
        </button>
      ) : !isAbnormal ? (
        <button
          type="button"
          onClick={openDialog}
          title={status?.headline || "查看版本、本地落地核验与客户部署包"}
          aria-label={`Foundry Guard v${ver}：查看版本与客户部署包`}
          className="inline-flex items-center rounded-full px-2.5 py-1 text-[12px] text-[#86868B] hover:bg-[#F5F5F7] hover:text-[#1D1D1F] tabular-nums whitespace-nowrap transition"
        >
          v{ver}
        </button>
      ) : (
      <button
        type="button"
        onClick={openDialog}
        title={status?.headline || "查看 CI/CD 自动热更、本地落地核验与客户部署包"}
        className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium font-mono-tabular whitespace-nowrap transition ${pillMeta.cls}`}
      >
        {st === "update_in_progress" ? (
          <Loader2 className="h-3 w-3 animate-spin shrink-0" />
        ) : (
          <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${pillMeta.dotCls}`} />
        )}
        <span>
          v{ver}
          <span className="hidden sm:inline"> · {pillMeta.suffixTxt}</span>
        </span>
      </button>
      )}

      {open && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="CI/CD 与本地落地状态核验"
          className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/30 backdrop-blur-xs p-0 sm:p-4"
          onClick={() => setOpen(false)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full sm:max-w-lg max-h-[85vh] overflow-y-auto rounded-t-3xl sm:rounded-3xl bg-white p-5 pb-[calc(1.25rem+env(safe-area-inset-bottom))] sm:pb-5 shadow-2xl space-y-4 text-[12px]"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="flex items-center gap-2">
                  <GitBranch className="h-4 w-4 text-[#0071E3] shrink-0" />
                  <h2 className="text-[15px] font-semibold text-[#1D1D1F]">
                    {canDistribute ? "版本核验与客户私有化交付中心" : "系统版本自维护与落地核验"}
                  </h2>
                </div>
                <p className="mt-0.5 text-[12px] text-[#515154]">
                  {modalTab === "customer_kit"
                    ? "零源码暴露 · 100% 物理剥离母机数据 · 支持客户 Azure 托管身份免密与自主热更回滚"
                    : status?.headline || "正在核对 GitHub 远端分支与本机四项落地状态..."}
                </p>
              </div>
              <button
                type="button"
                aria-label="关闭窗口"
                onClick={() => setOpen(false)}
                className="rounded-full p-1.5 text-[#86868B] hover:bg-[#F5F5F7] hover:text-[#1D1D1F]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {canDistribute && (
              <div className="grid grid-cols-2 gap-1 rounded-2xl bg-[#F5F5F7] p-1 text-[12px]">
                <button
                  type="button"
                  onClick={() => {
                    setModalTab("local");
                    setNotice(null);
                  }}
                  className={`rounded-xl py-1.5 font-medium transition ${
                    modalTab === "local" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                  }`}
                >
                  本机状态与自维护
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setModalTab("customer_kit");
                    setNotice(null);
                    if (!kitMeta) void loadKitMeta();
                  }}
                  className={`inline-flex items-center justify-center gap-1.5 rounded-xl py-1.5 font-medium transition ${
                    modalTab === "customer_kit" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                  }`}
                >
                  <Package className="h-3.5 w-3.5 text-[#0071E3] shrink-0" />
                  <span>客户交付包与指引</span>
                </button>
              </div>
            )}

            {notice && (
              <div className="rounded-2xl bg-emerald-500/10 px-3.5 py-2 text-[12px] font-medium text-emerald-900 flex flex-wrap items-center justify-between gap-2">
                <span>{notice}</span>
                {pendingSyncCopy && (
                  <button
                    type="button"
                    onClick={async () => {
                      await copyTextSafely(pendingSyncCopy.text);
                      setPendingSyncCopy(null);
                      setNotice(`✓ 已写入剪贴板：${pendingSyncCopy.label}`);
                    }}
                    className="rounded-full bg-[#1D1D1F] px-2.5 py-1 text-[11px] text-white"
                  >
                    确认写入剪贴板
                  </button>
                )}
              </div>
            )}

            {modalTab === "customer_kit" && canDistribute ? (
              <div className="space-y-3">
                {/* Step 0: Customer Default Update Governance Mode */}
                <div className="rounded-2xl bg-[#F5F5F7] p-3 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[12px] font-semibold text-[#1D1D1F]">客户侧默认升级策略</span>
                    <div className="inline-flex rounded-xl bg-white p-0.5 text-[11px]">
                      <button
                        type="button"
                        onClick={() => setKitChannel("pinned")}
                        className={`rounded-lg px-2.5 py-1 font-medium transition ${
                          kitChannel === "pinned" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
                        }`}
                      >
                        人工批准升级 (推荐)
                      </button>
                      <button
                        type="button"
                        onClick={() => setKitChannel("auto")}
                        className={`rounded-lg px-2.5 py-1 font-medium transition ${
                          kitChannel === "auto" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
                        }`}
                      >
                        自动跟随热更
                      </button>
                    </div>
                  </div>
                  <p className="text-[11px] text-[#515154]">
                    {kitChannel === "pinned"
                      ? "稳健模式：客户日常稳定运行，新版本仅提示，由客户管理员一键批准后热更（失败 5s 自动回滚）。"
                      : "跟随模式：Watchtower 自动拉取最新验证镜像，fg-guardian 四点探针守护并在异常时 5s 自动回退。"}
                  </p>
                </div>

                {/* Step 1: Clean-Room Kit Download & 30m Signed 1-Liner */}
                <div className="rounded-2xl border border-black/[0.06] bg-white p-3.5 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="font-semibold text-[#1D1D1F]">1 · 交付净室引导包（零源码 · 零母机数据）</div>
                    <span className="rounded-full bg-emerald-500/12 px-2 py-0.5 text-[11px] font-semibold text-emerald-800 whitespace-nowrap">
                      ~15KB · SHA-256 校验
                    </span>
                  </div>
                  <p className="text-[11px] text-[#515154]">
                    仅含容器编排、自愈部署器与 RBAC 脚本；客户首启时在本机独立生成全新 <code className="font-mono-tabular">.master.key</code> 与管理员口令。
                  </p>
                  <div className="flex flex-wrap items-center gap-2">
                    <ActionButton
                      size="sm"
                      variant="blue"
                      icon={<Download className="h-3.5 w-3.5" />}
                      label="下载净室部署包 (.tar.gz)"
                      busyLabel="打包核验中..."
                      doneLabel="已下载"
                      onClick={downloadCleanRoomTarball}
                    />
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      icon={<Terminal className="h-3.5 w-3.5" />}
                      label="复制 30m 免密一行安装命令"
                      busyLabel="签发中..."
                      doneLabel="已盲复制"
                      onClick={async () => {
                        const lease = await apiFetch<{
                          install_command_once: string;
                          install_command_masked: string;
                          expires_at: string;
                        }>("/api/v1/system/appliance-kit-lease", {
                          method: "POST",
                          body: JSON.stringify({ channel: kitChannel, ttl_minutes: 30 }),
                        });
                        setMaskedLeaseCmd(lease.install_command_masked);
                        await copyBlindlyWithFallback(
                          lease.install_command_once,
                          "✓ 已盲复制 30 分钟有效的一行安装命令（在客户 Ubuntu 执行即可自动拉起，令牌未上屏）。",
                          "客户一行安装命令"
                        );
                      }}
                    />
                  </div>
                  {maskedLeaseCmd && (
                    <div className="rounded-xl bg-[#F5F5F7] px-3 py-1.5 font-mono-tabular text-[11px] text-[#515154] break-all">
                      {maskedLeaseCmd}
                    </div>
                  )}
                  {kitMeta?.offline_image_export_cmd && (
                    <div className="pt-1 border-t border-black/[0.05] flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#86868B]">
                      <span>客户内网无公网 GHCR 权限？可导出一份离线镜像包配合 <code className="font-mono-tabular">--offline-image</code> 使用：</span>
                      <button
                        type="button"
                        onClick={() =>
                          void copyBlindlyWithFallback(
                            kitMeta.offline_image_export_cmd,
                            "✓ 已复制离线镜像打包命令（导出 fg-image.tar.gz 后在客户机执行 ./fg-deploy.sh up --offline-image ...）",
                            "离线镜像导出命令"
                          )
                        }
                        className="text-[#0071E3] font-medium hover:underline whitespace-nowrap"
                      >
                        复制离线镜像打包命令
                      </button>
                    </div>
                  )}
                </div>

                {/* Step 2: Customer Azure Managed Identity Least-Privilege RBAC */}
                <div className="rounded-2xl border border-black/[0.06] bg-white p-3.5 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <div className="font-semibold text-[#1D1D1F] flex items-center gap-1.5">
                      <ShieldCheck className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                      <span>2 · 客户侧 Azure 托管身份 (IMDS) 最小权限赋权</span>
                    </div>
                  </div>
                  <p className="text-[11px] text-[#515154]">
                    客户部署在 Azure Ubuntu VM 时，云管理员在 Azure Cloud Shell 执行此脚本即可开启托管身份并授予三项只读/推理最小权限（全程零 API Key 落地；非 Azure 主机登录后选 Entra SP 即可）。
                  </p>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <code className="rounded-lg bg-[#F5F5F7] px-2.5 py-1 text-[11px] font-mono-tabular text-[#515154] truncate max-w-full">
                      ./azure-rbac-bootstrap.sh --subscription &lt;SUB_ID&gt; --vm-rg &lt;RG&gt; --vm-name &lt;VM&gt;
                    </code>
                    <button
                      type="button"
                      onClick={async () => {
                        const scriptTxt = kitMeta?.azure_rbac_script || "";
                        if (!scriptTxt) return;
                        await copyBlindlyWithFallback(
                          scriptTxt,
                          "✓ 已复制完整 azure-rbac-bootstrap.sh 脚本（包内亦自带该脚本，支持 --dry-run 预审）",
                          "Azure RBAC 赋权脚本"
                        );
                      }}
                      className="inline-flex items-center gap-1 rounded-full border border-black/12 bg-white px-2.5 py-1 text-[11px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7] shrink-0"
                    >
                      <Copy className="h-3 w-3 text-[#0071E3]" /> 复制赋权脚本全文
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <>
                {/* 3-Stage Pipeline Summary */}
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 rounded-2xl bg-[#F5F5F7] p-2.5 font-mono-tabular">
                  <div className="rounded-xl bg-white px-3 py-2">
                    <div className="font-sans text-[11px] text-[#86868B]">1 · GitHub 远端 main</div>
                    <div className="mt-0.5 font-semibold text-[#1D1D1F]">
                      {status?.upstream.reachable ? status.upstream.latest_short_sha || "已连接" : "离线本地核验"}
                    </div>
                    <div className="mt-0.5 font-sans text-[11px] text-[#515154] truncate">
                      {status?.upstream.reachable
                        ? `CI: ${status.upstream.ci_conclusion || status.upstream.ci_status}`
                        : "不影响本机治理运行"}
                    </div>
                  </div>

                  <div className="rounded-xl bg-white px-3 py-2">
                    <div className="font-sans text-[11px] text-[#86868B]">2 · Watchtower + 侧车</div>
                    <div className="mt-0.5 font-semibold text-[#1D1D1F]">
                      {status?.guardian.online
                        ? updatePolicy === "pinned"
                          ? "稳健人工批准"
                          : "自动热更守护"
                        : "宿主机模式"}
                    </div>
                    <div className="mt-0.5 font-sans text-[11px] text-[#515154] truncate">
                      {status?.guardian.online
                        ? "白名单隔离 · 禁碰下游网关"
                        : "可一键切至容器热更"}
                    </div>
                  </div>

                  <div className="rounded-xl bg-white px-3 py-2">
                    <div className="font-sans text-[11px] text-[#86868B]">3 · 本机闭环落地</div>
                    <div
                      className={`mt-0.5 font-semibold ${
                        status?.local_landed.all_passed ? "text-emerald-700" : "text-amber-700"
                      }`}
                    >
                      {status ? `${status.local_landed.passed_count}/${status.local_landed.total_count} 项已落地` : "--"}
                    </div>
                    <div className="mt-0.5 text-[11px] text-[#515154] truncate">
                      v{ver} {status?.local_build.short_sha ? `(${status.local_build.short_sha})` : ""}
                    </div>
                  </div>
                </div>

                {/* Self-Maintenance Update Mode Switcher when Guardian is active */}
                {status?.guardian.online && (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[#F5F5F7] px-3.5 py-2 text-[12px]">
                    <span className="text-[#515154]">
                      升级策略：
                      <strong className="text-[#1D1D1F]">
                        {updatePolicy === "pinned" ? "仅检测 · 人工批准后热更" : "无人值守自动热更"}
                      </strong>
                    </span>
                    <button
                      type="button"
                      onClick={async () => {
                        const nextAct = updatePolicy === "pinned" ? "set_policy_auto" : "set_policy_pinned";
                        const next = await apiFetch<DeploymentStatusPayload>("/api/v1/system/deployment-action", {
                          method: "POST",
                          body: JSON.stringify({ action: nextAct }),
                        });
                        setStatus(next);
                      }}
                      className="rounded-full bg-white px-2.5 py-0.5 text-[11px] font-medium text-[#0071E3] shadow-2xs hover:underline"
                    >
                      切为{updatePolicy === "pinned" ? "自动热更" : "人工批准"}
                    </button>
                  </div>
                )}

                {/* 4-Point Local Landing Checklist */}
                <div className="space-y-1.5">
                  <div className="text-[11px] font-medium text-[#86868B]">本机落地四项硬核验（防假升级 / 防前后端不一致）</div>
                  <div className="divide-y divide-black/[0.05] rounded-2xl border border-black/[0.06] bg-white">
                    {(status?.local_landed.checks || []).map((chk) => (
                      <div key={chk.id} className="flex items-start justify-between gap-2.5 px-3.5 py-2.5">
                        <div className="flex items-start gap-2 min-w-0">
                          {chk.ok ? (
                            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 mt-0.5 shrink-0" />
                          ) : (
                            <ShieldAlert className="h-3.5 w-3.5 text-amber-600 mt-0.5 shrink-0" />
                          )}
                          <div className="min-w-0">
                            <div className="font-medium text-[#1D1D1F]">{chk.label}</div>
                            <div className="text-[11px] text-[#86868B] font-mono-tabular break-words">{chk.detail}</div>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                {status?.upstream.reachable && status.upstream.commit_title && (
                  <div className="rounded-2xl bg-[#F5F5F7] px-3.5 py-2 text-[11px] text-[#515154]">
                    远端最新提交：<span className="font-medium text-[#1D1D1F]">{status.upstream.commit_title}</span>
                  </div>
                )}

                {/* Recent Guardian Sidecar Audit Events (if online) */}
                {(status?.guardian.events || []).length > 0 && (
                  <div className="space-y-1">
                    <div className="text-[11px] font-medium text-[#86868B]">守护侧车最近流水</div>
                    <div className="rounded-2xl bg-[#F5F5F7] px-3.5 py-2 space-y-1 max-h-28 overflow-y-auto text-[11px] font-mono-tabular text-[#515154]">
                      {status!.guardian.events
                        .slice()
                        .reverse()
                        .slice(0, 4)
                        .map((ev, idx) => (
                          <div key={`${ev.ts}-${idx}`} className="truncate">
                            {ev.ts.slice(11, 19)} · {ev.detail}
                          </div>
                        ))}
                    </div>
                  </div>
                )}

                {/* Restrained Action Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {!status?.guardian.online ? (
                      <button
                        type="button"
                        onClick={async () => {
                          const cmd = status?.switch_to_cicd_cmd || "cd ~/foundry-guard && git pull && ./fg-deploy.sh up";
                          await copyBlindlyWithFallback(
                            cmd,
                            "✓ 已复制一键开启 Watchtower + Guardian 自动热更命令（自动继承现有 SQLite 与密钥，不碰 LiteLLM/NewAPI）",
                            "开启容器热更命令"
                          );
                        }}
                        className="inline-flex items-center gap-1.5 rounded-full border border-black/12 bg-white px-3 py-1.5 text-[12px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
                      >
                        <Copy className="h-3 w-3 text-[#0071E3]" /> 复制开启容器热更
                      </button>
                    ) : status.guardian.quarantined_count > 0 ? (
                      <ActionButton
                        size="sm"
                        variant="amber"
                        label={`清空故障隔离 (${status.guardian.quarantined_count})`}
                        busyLabel="清空中..."
                        doneLabel="已清空"
                        onClick={async () => {
                          const next = await apiFetch<DeploymentStatusPayload>("/api/v1/system/deployment-action", {
                            method: "POST",
                            body: JSON.stringify({ action: "clear_quarantine" }),
                          });
                          setStatus(next);
                        }}
                      />
                    ) : status.guardian.previous_good_id ? (
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        icon={<RotateCcw className="h-3 w-3" />}
                        label="回退上一健康镜像"
                        busyLabel="下发中..."
                        doneLabel="已触发回退"
                        onClick={async () => {
                          const next = await apiFetch<DeploymentStatusPayload>("/api/v1/system/deployment-action", {
                            method: "POST",
                            body: JSON.stringify({ action: "rollback_previous" }),
                          });
                          setStatus(next);
                          setNotice("✓ 已唤醒守护侧车执行秒级回退（3秒内响应）");
                        }}
                      />
                    ) : null}

                    <button
                      type="button"
                      onClick={() => void exportRedactedSupportBundle()}
                      title="导出 100% 脱敏的系统健康快照（零密钥、零邮箱、零对话正文），便于运维自检排查"
                      className="inline-flex items-center gap-1 rounded-full border border-black/10 bg-white px-2.5 py-1 text-[11px] font-medium text-[#515154] hover:bg-[#F5F5F7] hover:text-[#1D1D1F]"
                    >
                      <FileJson className="h-3 w-3 shrink-0" /> 导出脱敏自检包
                    </button>
                  </div>

                  <ActionButton
                    size="sm"
                    variant="blue"
                    icon={<RefreshCw className="h-3 w-3" />}
                    label={
                      status?.guardian.online
                        ? updatePolicy === "pinned" && status.guardian.available_upstream_id
                          ? "批准并立即热更"
                          : "立即检测并热更"
                        : "刷新远端与落地核验"
                    }
                    busyLabel="检测中..."
                    doneLabel="已同步状态"
                    onClick={async () => {
                      const act = status?.guardian.online ? "check_now" : "refresh_status";
                      const next = await apiFetch<DeploymentStatusPayload>("/api/v1/system/deployment-action", {
                        method: "POST",
                        body: JSON.stringify({ action: act }),
                      });
                      setStatus(next);
                      if (act === "check_now") {
                        setNotice("✓ 已向 fg-guardian 侧车下发立即拉取与四点核验指令（3秒内响应）");
                      }
                    }}
                  />
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
};
