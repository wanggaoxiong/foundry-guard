import React, { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Copy, GitBranch, Loader2, RefreshCw, RotateCcw, ShieldAlert, X } from "lucide-react";
import { apiFetch, copyTextSafely } from "../lib/api";
import { ActionButton } from "./ActionPrimitives";

export interface DeploymentStatusPayload {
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

export const DeploymentStatusPill: React.FC = () => {
  const [status, setStatus] = useState<DeploymentStatusPayload | null>(null);
  const [open, setOpen] = useState(false);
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

  const ver = status?.local_build.version || "6.4.0";
  const st = status?.sync_state || "local_verified_offline";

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
            : {
                cls: "bg-[#F5F5F7] text-[#515154] hover:text-[#1D1D1F]",
                dotCls: "bg-emerald-500",
                suffixTxt: "已落地",
              };

  return (
    <>
      <button
        type="button"
        onClick={() => {
          setNotice(null);
          setOpen(true);
          void loadStatus(true);
        }}
        title={status?.headline || "查看 CI/CD 自动热更与本机落地核验状态"}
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
                  <h2 className="text-[15px] font-semibold text-[#1D1D1F]">CI/CD 热更与本机落地真相核验</h2>
                </div>
                <p className="mt-0.5 text-[11.5px] text-[#515154]">
                  {status?.headline || "正在核对 GitHub 远端分支与本机四项落地状态..."}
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

            {notice && (
              <div className="rounded-2xl bg-emerald-500/10 px-3.5 py-2 text-[11.5px] font-medium text-emerald-900">
                {notice}
              </div>
            )}

            {/* 3-Stage Pipeline Summary */}
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3 rounded-2xl bg-[#F5F5F7] p-2.5 font-mono-tabular">
              <div className="rounded-xl bg-white px-3 py-2">
                <div className="font-sans text-[10.5px] text-[#86868B]">1 · GitHub 远端 main</div>
                <div className="mt-0.5 font-semibold text-[#1D1D1F]">
                  {status?.upstream.reachable ? status.upstream.latest_short_sha || "已连接" : "离线本地核验"}
                </div>
                <div className="mt-0.5 font-sans text-[10.5px] text-[#515154] truncate">
                  {status?.upstream.reachable
                    ? `CI: ${status.upstream.ci_conclusion || status.upstream.ci_status}`
                    : "不影响本机治理运行"}
                </div>
              </div>

              <div className="rounded-xl bg-white px-3 py-2">
                <div className="font-sans text-[10.5px] text-[#86868B]">2 · Watchtower + 侧车</div>
                <div className="mt-0.5 font-semibold text-[#1D1D1F]">
                  {status?.guardian.online ? "在线守护中" : "宿主机模式"}
                </div>
                <div className="mt-0.5 font-sans text-[10.5px] text-[#515154] truncate">
                  {status?.guardian.online
                    ? `白名单隔离 · 禁碰下游网关`
                    : "可一键切至容器热更"}
                </div>
              </div>

              <div className="rounded-xl bg-white px-3 py-2">
                <div className="font-sans text-[10.5px] text-[#86868B]">3 · 本机闭环落地</div>
                <div
                  className={`mt-0.5 font-semibold ${
                    status?.local_landed.all_passed ? "text-emerald-700" : "text-amber-700"
                  }`}
                >
                  {status ? `${status.local_landed.passed_count}/${status.local_landed.total_count} 项已落地` : "--"}
                </div>
                <div className="mt-0.5 text-[10.5px] text-[#515154] truncate">
                  v{ver} {status?.local_build.short_sha ? `(${status.local_build.short_sha})` : ""}
                </div>
              </div>
            </div>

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
              {!status?.guardian.online ? (
                <button
                  type="button"
                  onClick={async () => {
                    const cmd = status?.switch_to_cicd_cmd || "cd ~/foundry-guard && git pull && ./fg-deploy.sh up";
                    const ok = await copyTextSafely(cmd);
                    setNotice(
                      ok
                        ? "✓ 已复制一键开启 Watchtower + Guardian 自动热更命令（自动继承现有 SQLite 与密钥，不碰 LiteLLM/NewAPI）"
                        : `请执行：${cmd}`
                    );
                  }}
                  className="inline-flex items-center gap-1.5 rounded-full border border-black/12 bg-white px-3 py-1.5 text-[11.5px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
                >
                  <Copy className="h-3 w-3 text-[#0071E3]" /> 复制开启容器热更命令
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
              ) : (
                <span />
              )}

              <ActionButton
                size="sm"
                variant="blue"
                icon={<RefreshCw className="h-3 w-3" />}
                label={status?.guardian.online ? "立即检测并热更" : "刷新远端与落地核验"}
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
          </div>
        </div>
      )}
    </>
  );
};
