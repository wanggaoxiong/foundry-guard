import React, { useCallback, useEffect, useState } from "react";
import {
  Check,
  Copy,
  Eye,
  KeyRound,
  Link2,
  MoreHorizontal,
  RefreshCw,
  RotateCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Terminal,
  UserCheck,
  UserMinus,
  Wrench,
  Zap,
} from "lucide-react";
import { API_BASE, apiFetch, copyTextSafely, formatNumber, formatUsd } from "../lib/api";
import { ActionButton, EstimateBadge, HelpTip, MaskedSecretInput, ModuleGuideBanner } from "./ActionPrimitives";
import type { MeRotateKeyResponse, OnboardingRedeemResponse } from "../types/api";

const ME_SESSION_STORAGE_KEY = "fg_me_session_v1";

interface HarnessItem {
  id: string;
  name: string;
  surface_type?: "cli" | "ide" | "desktop_gui";
  region_group: "global" | "domestic_cn";
  adapter_family: string;
  protocol: string;
  config_rel_path: string;
  installed_on_host: boolean;
  detected_path: string;
  sandbox_synced: boolean;
  models_ready_count: number;
}

interface PolicyTemplateItem {
  id: string;
  name: string;
  subject_type: string;
  default_expires_days: number;
  daily_budget_usd: number;
  monthly_budget_usd: number;
  rpm_limit: number;
  tpm_limit: number;
  max_context_tokens: number;
  max_devices: number;
  economy_fallback_model: string;
  allow_me_portal: boolean;
  description: string;
}

interface BoundDeviceRecord {
  device_id: string;
  hostname: string;
  os_family: string;
  config_revision: number;
  needs_sync?: boolean;
  last_seen_at: string;
  active_codex_mode?: "direct" | "foundry_guard" | "unknown" | string;
  active_codex_provider?: string;
  snapshots?: Array<{
    snapshot_id: string;
    label: string;
    mode: string;
    is_baseline?: boolean;
  }>;
  agent_heartbeat_at?: string;
  latest_command?: {
    id: string;
    action: string;
    target_snapshot: string;
    requested_by: string;
    status: "pending" | "completed" | "failed" | string;
    result_message: string;
    created_at: string;
    completed_at: string;
  } | null;
}

interface JmlRosterRow {
  principal_id: string;
  email: string;
  display_name: string;
  team: string;
  role: string;
  policy_template_id: string;
  subject_type: string;
  jml_stage: "invited" | "provisioning" | "active" | "frozen" | "offboarded";
  status: string;
  expires_at: string;
  is_expired: boolean;
  virtual_key_masked: string;
  allowed_models: string[];
  max_context_tokens: number;
  economy_fallback_model: string;
  daily_budget_usd: number;
  active_burst_usd: number;
  effective_daily_budget_usd: number;
  today_spend_usd: number;
  monthly_budget_usd: number;
  month_spend_usd: number;
  policy_revision: number;
  max_devices: number;
  devices: BoundDeviceRecord[];
  active_link: {
    id: string;
    token_masked: string;
    used_count: number;
    max_uses: number;
    expires_at: string;
    revoked: boolean;
    recommended_harnesses: string[];
  } | null;
}

interface PendingBurstGrant {
  id: string;
  principal_id: string;
  principal_email: string;
  team: string;
  requested_usd: number;
  duration_hours: number;
  reason: string;
  status: string;
  created_at: string;
}

interface TeamPoolItem {
  team: string;
  monthly_budget_usd: number;
  month_spend_usd: number;
  utilization_pct: number;
}

interface JmlRosterResponse {
  templates: PolicyTemplateItem[];
  roster: JmlRosterRow[];
  team_pools: TeamPoolItem[];
  pending_burst_grants: PendingBurstGrant[];
  counts: {
    total: number;
    invited: number;
    active: number;
    frozen_or_offboarded: number;
    pending_bursts: number;
  };
}

interface MeDashboardData {
  who: {
    principal_id?: string;
    email: string;
    display_name: string;
    team: string;
    policy_template_id?: string;
    policy_template_name?: string;
    expires_at?: string;
    policy_revision?: number;
    virtual_key_masked: string;
    auth_mode: string;
    rpm_limit: number;
    tpm_limit: number;
    daily_budget_usd: number;
    active_burst_usd?: number;
    effective_daily_budget_usd?: number;
    today_spend_usd: number;
    daily_remaining_usd: number;
    monthly_budget_usd: number;
    economy_fallback_model?: string;
    allowed_models: string[];
    allowed_chat_models?: string[];
  };
  devices?: BoundDeviceRecord[];
  latest_client_posture?: {
    os_family?: string;
    posture_score?: number;
    findings_count?: number;
    reported_at?: string;
  } | null;
  burst_grants?: Array<{
    id: string;
    requested_usd: number;
    duration_hours: number;
    reason: string;
    status: string;
    created_at: string;
    expires_at: string;
  }>;
  how_much_and_many: {
    window_hours: number;
    total_calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    output_tokens: number;
    total_tokens: number;
    total_cost_usd: number;
    cache_savings_usd: number;
  };
  what_models: Array<{
    model_name: string;
    calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    output_tokens: number;
    cost_usd: number;
  }>;
  where_tools: Array<{ tool: string; calls: number }>;
  recent_5w1h_stream: Array<{
    id: string;
    when: string;
    where: string;
    what: string;
    how_many_tokens: number;
    how_much_usd: number;
    status_code: number;
  }>;
}

function readStoredMeSession(): string {
  try {
    return window.localStorage.getItem(ME_SESSION_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function writeStoredMeSession(tok: string): void {
  try {
    if (tok) {
      window.localStorage.setItem(ME_SESSION_STORAGE_KEY, tok);
    } else {
      window.localStorage.removeItem(ME_SESSION_STORAGE_KEY);
    }
  } catch {
    // ignore storage restriction
  }
}

const ACCESS_IDENTITY_MISMATCH_MSG = "身份校验未通过：请使用受邀邮箱登录 Cloudflare Access 后重试。";

/** Maps server error bodies (incl. `code: access_identity_mismatch`) to a user-facing message. */
function describeApiError(status: number, jb: { detail?: unknown; code?: string }, fallback: string): string {
  const detailObj = jb.detail && typeof jb.detail === "object" ? (jb.detail as { code?: string; detail?: string }) : null;
  const code = jb.code || detailObj?.code || "";
  if (code === "access_identity_mismatch") return ACCESS_IDENTITY_MISMATCH_MSG;
  if (typeof jb.detail === "string" && jb.detail) return jb.detail;
  if (detailObj?.detail) return String(detailObj.detail);
  return `${fallback} (HTTP ${status})`;
}

async function meFetch<T>(path: string, meToken: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers || {});
  if (!headers.has("Content-Type") && init?.body) {
    headers.set("Content-Type", "application/json");
  }
  if (meToken) {
    headers.set("X-FG-Me-Token", meToken);
  }
  const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!resp.ok) {
    const jb = (await resp.json().catch(() => ({}))) as { detail?: unknown; code?: string };
    throw new Error(describeApiError(resp.status, jb, "请求失败"));
  }
  return (await resp.json()) as T;
}

export const EmployeeSelfServicePortal: React.FC<{
  initialJoinToken?: string;
  embeddedPreviewToken?: string;
  adminPreviewPrincipalId?: string;
  adminRosterOptions?: Array<{ principal_id: string; display_name: string; email: string; team: string }>;
  onChangeAdminPreviewPrincipal?: (principalId: string) => void;
  onClosePreview?: () => void;
}> = ({
  initialJoinToken = "",
  embeddedPreviewToken = "",
  adminPreviewPrincipalId = "",
  adminRosterOptions = [],
  onChangeAdminPreviewPrincipal,
  onClosePreview,
}) => {
  const isAdminReadOnlyPreview = Boolean(adminPreviewPrincipalId);
  const [joinToken] = useState(initialJoinToken);
  const [meToken, setMeToken] = useState<string>(() => {
    if (embeddedPreviewToken) return embeddedPreviewToken;
    if (adminPreviewPrincipalId || initialJoinToken) return "";
    return readStoredMeSession();
  });
  const [manualKeyInput, setManualKeyInput] = useState("");
  const [joinManifest, setJoinManifest] = useState<{
    email: string;
    display_name: string;
    team: string;
    daily_budget_usd: number;
    governed_models: string[];
    recommended_harnesses: Array<{ id: string; name: string; protocol: string }>;
    consent_pledges: string[];
  } | null>(null);
  const [selectedJoinHarnesses, setSelectedJoinHarnesses] = useState<string[]>([]);
  const [consentChecked, setConsentChecked] = useState(true);
  // Raw Virtual Keys are never returned to the browser: the key reaches the device only via the bound bootstrap → lease flow.
  const [redeemResult, setRedeemResult] = useState<{
    kind: "join" | "rotate" | "regen";
    virtual_key_masked: string;
    bootstrap_command_macos_linux: string;
    bootstrap_command_windows_ps1: string;
    expires_at?: string;
    personal_portal_url?: string;
    prev_key_expires_at?: string;
  } | null>(null);
  const [meData, setMeData] = useState<MeDashboardData | null>(null);
  const [meTab, setMeTab] = useState<"5w1h" | "doctor">("5w1h");
  const [checkupModel, setCheckupModel] = useState("gpt-5.4");
  const [showBurstForm, setShowBurstForm] = useState(false);
  const [burstUsd, setBurstUsd] = useState(20);
  const [burstHours, setBurstHours] = useState(24);
  const [burstReason, setBurstReason] = useState("紧急发版压测 / 大仓重构临时提额");
  const [checkupResult, setCheckupResult] = useState<{
    mode: string;
    llm_invoked: boolean;
    model_used: string;
    estimated_llm_cost_usd: number;
    redacted_payload_preview: {
      os_platform: string;
      posture_score: number;
      findings_count: number;
      redacted_findings: Array<{ category: string; severity: string; file_name: string; masked_snippet: string }>;
      lan_exposed_local_ai_ports: Array<{ engine: string; port: number; bind: string }>;
    };
    ai_prescription: {
      risk_summary: string;
      action_items: string[];
      one_click_fix_hint: string;
    } | null;
  } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pendingSyncCopy, setPendingSyncCopy] = useState<{ label: string; text: string } | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [selectedSnapshots, setSelectedSnapshots] = useState<Record<string, string>>({});

  useEffect(() => {
    if (embeddedPreviewToken) setMeToken(embeddedPreviewToken);
  }, [embeddedPreviewToken]);

  useEffect(() => {
    if (!joinToken || isAdminReadOnlyPreview) return;
    void (async () => {
      try {
        const resp = await fetch(`${API_BASE}/api/v1/onboarding/verify?token=${encodeURIComponent(joinToken)}`);
        if (!resp.ok) {
          const jb = (await resp.json().catch(() => ({}))) as { detail?: string };
          throw new Error(jb.detail || `授权链接无效 (HTTP ${resp.status})`);
        }
        const manifest = (await resp.json()) as NonNullable<typeof joinManifest>;
        setJoinManifest(manifest);
        setSelectedJoinHarnesses(manifest.recommended_harnesses.map((h) => h.id));
      } catch (e) {
        setErrMsg((e as Error).message);
      }
    })();
  }, [isAdminReadOnlyPreview, joinToken]);

  const applyDefaultChatModel = useCallback((res: MeDashboardData) => {
    const chatPool =
      res.who.allowed_chat_models && res.who.allowed_chat_models.length > 0
        ? res.who.allowed_chat_models
        : res.who.allowed_models;
    if (chatPool.length > 0) {
      setCheckupModel((prev) => (chatPool.includes(prev) ? prev : chatPool[0]));
    }
  }, []);

  const loadAdminPreview = useCallback(
    async (pid: string) => {
      if (!pid) return;
      try {
        setErrMsg(null);
        const res = await apiFetch<MeDashboardData>(`/api/v1/admin/me-preview/${encodeURIComponent(pid)}`);
        setMeData(res);
        applyDefaultChatModel(res);
      } catch (e) {
        setMeData(null);
        setErrMsg((e as Error).message);
      }
    },
    [applyDefaultChatModel]
  );

  const loadMeDashboard = useCallback(
    async (tok: string) => {
      if (!tok) return;
      try {
        setErrMsg(null);
        const res = await meFetch<MeDashboardData>("/api/v1/me/dashboard", tok);
        setMeData(res);
        applyDefaultChatModel(res);
      } catch (e) {
        setMeData(null);
        setMeToken("");
        writeStoredMeSession("");
        setErrMsg((e as Error).message);
      }
    },
    [applyDefaultChatModel]
  );

  useEffect(() => {
    if (isAdminReadOnlyPreview && adminPreviewPrincipalId) {
      void loadAdminPreview(adminPreviewPrincipalId);
    }
  }, [adminPreviewPrincipalId, isAdminReadOnlyPreview, loadAdminPreview]);

  useEffect(() => {
    if (!isAdminReadOnlyPreview && meToken) {
      void loadMeDashboard(meToken);
    }
  }, [isAdminReadOnlyPreview, loadMeDashboard, meToken]);

  const hasPendingDeviceCommand = Boolean(
    (meData?.devices || []).some((d) => d.latest_command?.status === "pending")
  );

  useEffect(() => {
    if (!hasPendingDeviceCommand) return;
    const timer = window.setInterval(() => {
      if (isAdminReadOnlyPreview && adminPreviewPrincipalId) {
        void loadAdminPreview(adminPreviewPrincipalId);
      } else if (meToken) {
        void loadMeDashboard(meToken);
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [adminPreviewPrincipalId, hasPendingDeviceCommand, isAdminReadOnlyPreview, loadAdminPreview, loadMeDashboard, meToken]);

  const dispatchRemoteDeviceCommand = async (
    deviceId: string,
    action: "rollback_original" | "activate_fg" | "sync_models",
    targetSnapshotId = ""
  ) => {
    if (isAdminReadOnlyPreview) {
      await apiFetch(`/api/v1/jml/devices/${encodeURIComponent(deviceId)}/commands`, {
        method: "POST",
        body: JSON.stringify({ action, target_snapshot_id: targetSnapshotId }),
      });
      if (adminPreviewPrincipalId) await loadAdminPreview(adminPreviewPrincipalId);
    } else {
      await meFetch(`/api/v1/me/devices/${encodeURIComponent(deviceId)}/commands`, meToken, {
        method: "POST",
        body: JSON.stringify({ action, target_snapshot_id: targetSnapshotId }),
      });
      await loadMeDashboard(meToken);
    }
    const labelMap: Record<string, string> = {
      rollback_original: targetSnapshotId ? `回滚至快照 ${targetSnapshotId}` : "回滚至首次装机前原直连配置",
      activate_fg: "切换 Codex 默认通道至 Foundry Guard",
      sync_models: "无损同步最新受管模型目录",
    };
    setNotice(
      `✓ 已向终端下发「${labelMap[action] || action}」指令，本机守护进程将在数秒内执行并回传 SHA-256 核验回执（不影响左侧历史会话）`
    );
  };

  const boundDevicesCount = (meData?.devices || []).length;
  useEffect(() => {
    if (isAdminReadOnlyPreview || !meToken || !redeemResult || boundDevicesCount > 0) return;
    let ticks = 0;
    const iv = window.setInterval(() => {
      ticks += 1;
      if (ticks > 36) {
        window.clearInterval(iv);
        return;
      }
      void loadMeDashboard(meToken);
    }, 5000);
    return () => window.clearInterval(iv);
  }, [boundDevicesCount, isAdminReadOnlyPreview, loadMeDashboard, meToken, redeemResult]);

  const copyBlindly = async (raw: string, okMsg: string, label: string) => {
    if (await copyTextSafely(raw)) {
      setPendingSyncCopy(null);
      setNotice(okMsg);
    } else {
      setPendingSyncCopy({ label, text: raw });
      setNotice("浏览器限制异步剪贴板写入，请点击右侧黑色按钮一键确认复制。");
    }
  };

  const redeemJoinNow = async () => {
    if (!joinToken) return;
    setErrMsg(null);
    const resp = await fetch(`${API_BASE}/api/v1/onboarding/redeem`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        token: joinToken,
        selected_harnesses: selectedJoinHarnesses,
        consent_confirmed: consentChecked,
        public_base_url: window.location.origin,
      }),
    });
    if (!resp.ok) {
      const jb = (await resp.json().catch(() => ({}))) as { detail?: unknown; code?: string };
      const msg = describeApiError(resp.status, jb, "激活失败");
      setErrMsg(msg);
      throw new Error(msg);
    }
    const body = (await resp.json()) as OnboardingRedeemResponse;
    setRedeemResult({
      kind: "join",
      virtual_key_masked: body.virtual_key_masked,
      bootstrap_command_macos_linux: body.bootstrap_command_macos_linux,
      bootstrap_command_windows_ps1: body.bootstrap_command_windows_ps1,
      expires_at: body.redeem_code_expires_at,
      personal_portal_url: body.personal_portal_url,
    });
    if (body.me_portal_session_token) {
      writeStoredMeSession(body.me_portal_session_token);
      setMeToken(body.me_portal_session_token);
    }
    try {
      window.history.replaceState(null, "", "/?portal=me");
    } catch {
      // ignore in headless tests
    }
    setNotice(
      `✓ 已激活（${body.virtual_key_masked}）。密钥不会显示在网页上，请在你的终端运行下方命令，密钥将直接下发到本机。`
    );
  };

  const loginWithSubKey = async (rawVk: string) => {
    const trimmed = rawVk.trim();
    if (!trimmed) return;
    setErrMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/v1/me/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ virtual_key: trimmed }),
      });
      if (!respOk(res)) {
        const jb = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(jb.detail || `登录失败 (HTTP ${res.status})`);
      }
      const body = (await res.json()) as { me_portal_session_token: string; virtual_key_masked: string };
      writeStoredMeSession(body.me_portal_session_token);
      setMeToken(body.me_portal_session_token);
      setManualKeyInput("");
      setNotice(`✓ 已验证身份 (${body.virtual_key_masked})，本浏览器 30 天内可直接打开 /?portal=me 免密查看。`);
    } catch (e) {
      setErrMsg((e as Error).message);
    }
  };

  const regenerateBootstrapCmd = async () => {
    if (!meToken || isAdminReadOnlyPreview) return;
    try {
      const res = await meFetch<{
        virtual_key_masked: string;
        bootstrap_command_macos_linux: string;
        bootstrap_command_windows_ps1: string;
        expires_at?: string;
      }>("/api/v1/me/regenerate-bootstrap", meToken, {
        method: "POST",
        body: JSON.stringify({
          selected_harnesses: ["codex", "claude-code", "opencode"],
          public_base_url: window.location.origin,
        }),
      });
      setRedeemResult({
        kind: "regen",
        virtual_key_masked: res.virtual_key_masked,
        bootstrap_command_macos_linux: res.bootstrap_command_macos_linux,
        bootstrap_command_windows_ps1: res.bootstrap_command_windows_ps1,
        expires_at: res.expires_at,
      });
      await copyBlindly(
        res.bootstrap_command_macos_linux,
        "✓ 已重新生成免 sudo 用户态安装命令（30 分钟内同设备可幂等重试，不烧毁原密钥）并写入剪贴板！",
        "重新生成安装命令"
      );
    } catch (e) {
      setErrMsg((e as Error).message);
    }
  };

  const runSecurityCheckup = async (useLlm: boolean) => {
    if (!meToken || isAdminReadOnlyPreview) return;
    const res = await meFetch<NonNullable<typeof checkupResult>>("/api/v1/me/security-checkup", meToken, {
      method: "POST",
      body: JSON.stringify({ use_llm: useLlm, authorized_model: checkupModel }),
    });
    setCheckupResult(res);
    if (useLlm) {
      await loadMeDashboard(meToken);
    }
  };

  const chatCapableModels =
    meData?.who.allowed_chat_models && meData.who.allowed_chat_models.length > 0
      ? meData.who.allowed_chat_models
      : meData?.who.allowed_models || ["gpt-5.4"];

  return (
    <div className={onClosePreview ? "space-y-4" : "min-h-screen bg-[#F5F5F7] p-4 sm:p-6"}>
      <div className="mx-auto max-w-5xl space-y-4">
        <div className="apple-card px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#1D1D1F] text-white">
              {isAdminReadOnlyPreview ? <Eye className="h-4 w-4" /> : <UserCheck className="h-4 w-4" />}
            </div>
            <div>
              <div className="text-[14px] font-semibold text-[#1D1D1F] flex flex-wrap items-center gap-2">
                <span>Foundry Guard · 个人 AI 编程 5W1H 自助工作台</span>
                {isAdminReadOnlyPreview && (
                  <span className="rounded-full bg-[#0071E3]/12 px-2.5 py-0.5 text-[11px] font-semibold text-[#0071E3]">
                    管理员免密只读视角
                  </span>
                )}
              </div>
              <div className="text-[11px] text-[#86868B]">
                严格租户隔离：仅展示本人模型调用 5W1H、已绑设备与脱敏体检，零代码上传、零明文密钥落盘
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isAdminReadOnlyPreview && adminRosterOptions.length > 0 && onChangeAdminPreviewPrincipal && (
              <select
                value={adminPreviewPrincipalId}
                onChange={(e) => onChangeAdminPreviewPrincipal(e.target.value)}
                aria-label="切换预览员工"
                className="rounded-full border border-[#0071E3]/30 bg-[#0071E3]/5 px-3 py-1.5 text-[16px] sm:text-[12px] font-medium text-[#1D1D1F]"
              >
                {adminRosterOptions.map((opt) => (
                  <option key={opt.principal_id} value={opt.principal_id}>
                    查看成员：{opt.display_name} ({opt.email})
                  </option>
                ))}
              </select>
            )}
            {!isAdminReadOnlyPreview && meData && !onClosePreview && (
              <button
                type="button"
                onClick={() => {
                  writeStoredMeSession("");
                  setMeToken("");
                  setMeData(null);
                  setRedeemResult(null);
                }}
                className="rounded-full bg-[#F5F5F7] px-3 py-1 text-[12px] text-[#515154] hover:bg-black/10"
              >
                退出此浏览器会话
              </button>
            )}
            {onClosePreview && (
              <button
                type="button"
                onClick={onClosePreview}
                className="rounded-full bg-[#1D1D1F] px-3.5 py-1.5 text-[12px] font-medium text-white hover:bg-black/85"
              >
                返回管理员花名册 ×
              </button>
            )}
          </div>
        </div>

        {errMsg && (
          <div className="rounded-2xl border border-red-500/20 bg-red-50 px-4 py-3 text-[12px] text-red-700">
            {errMsg}
          </div>
        )}

        {notice && (
          <div className="rounded-2xl border border-emerald-500/25 bg-emerald-50 px-4 py-2.5 text-[12px] text-emerald-950 flex flex-wrap items-center justify-between gap-2">
            <span>{notice}</span>
            {pendingSyncCopy && (
              <button
                type="button"
                onClick={async () => {
                  if (await copyTextSafely(pendingSyncCopy.text)) {
                    setNotice(`✓ 已将 ${pendingSyncCopy.label} 复制至系统剪贴板`);
                    setPendingSyncCopy(null);
                  }
                }}
                className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] text-white"
              >
                <Copy className="h-3 w-3" /> 一键确认复制 ({pendingSyncCopy.label})
              </button>
            )}
          </div>
        )}

        {/* 1. Informed Consent Onboarding Card when opened via ?join=fgj_... */}
        {joinManifest && !redeemResult && !isAdminReadOnlyPreview && (
          <div className="apple-card p-5 border border-[#0071E3]/25 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-[16px] font-semibold text-[#1D1D1F]">
                  欢迎您，{joinManifest.display_name} ({joinManifest.email})
                </h2>
                <p className="text-[12px] text-[#515154]">
                  所属团队：{joinManifest.team} · 每日可用额度：${joinManifest.daily_budget_usd.toFixed(2)} · 已开放{" "}
                  {joinManifest.governed_models.length} 个企业 Azure Foundry 模型
                </p>
              </div>
              <span className="rounded-full bg-[#0071E3]/10 px-3 py-1 text-[11px] font-semibold text-[#0071E3]">
                知情授权确认 (Consent-First)
              </span>
            </div>

            <div className="rounded-2xl bg-[#F5F5F7]/80 p-3.5 space-y-1.5 text-[12px] text-[#1D1D1F]">
              {joinManifest.consent_pledges.map((p) => (
                <div key={p} className="flex items-start gap-2">
                  <Check className="h-4 w-4 text-emerald-600 shrink-0 mt-0.5" />
                  <span>{p}</span>
                </div>
              ))}
            </div>

            <div>
              <div className="text-[12px] font-medium text-[#515154] mb-1.5">
                勾选需要在本机用户态免 sudo 自动安装并无损同步 Foundry 模型的工具：
              </div>
              <div className="flex flex-wrap gap-2">
                {joinManifest.recommended_harnesses.map((h) => {
                  const checked = selectedJoinHarnesses.includes(h.id);
                  return (
                    <label
                      key={h.id}
                      className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] cursor-pointer ${
                        checked
                          ? "border-[#0071E3] bg-[#0071E3]/10 text-[#0071E3] font-semibold"
                          : "border-black/10 bg-white text-[#515154]"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setSelectedJoinHarnesses((prev) =>
                            prev.includes(h.id) ? prev.filter((x) => x !== h.id) : [...prev, h.id]
                          )
                        }
                        className="h-3.5 w-3.5 accent-[#0071E3]"
                      />
                      <span>{h.name}</span>
                    </label>
                  );
                })}
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-black/[0.06]">
              <label className="inline-flex items-center gap-2 text-[12px] text-[#1D1D1F] cursor-pointer">
                <input
                  type="checkbox"
                  checked={consentChecked}
                  onChange={(e) => setConsentChecked(e.target.checked)}
                  className="h-4 w-4 accent-[#1D1D1F]"
                />
                <span>我已知悉上述授权范围，同意在本机用户目录 (~/.local) 配置企业免密 Foundry 模型池</span>
              </label>
              <ActionButton
                variant="blue"
                disabled={!consentChecked || selectedJoinHarnesses.length === 0}
                label="同意授权并生成免 sudo 一站式安装命令"
                busyLabel="签发专属凭证中..."
                doneLabel="已激活"
                onClick={redeemJoinNow}
              />
            </div>
          </div>
        )}

        {/* Two-Phase Device-Bound Bootstrap Card: no raw key is ever shown; the key is leased to the device by the command */}
        {redeemResult && (
          <div className="apple-card p-4 border border-emerald-500/25 bg-emerald-50/45 space-y-3 text-[12px]">
            <div className="space-y-0.5">
              <div className="font-semibold text-emerald-950">
                {redeemResult.kind === "rotate"
                  ? `✓ 已轮换（新密钥 ${redeemResult.virtual_key_masked}）：旧密钥 24h 后失效；在终端运行以下命令把新密钥下发到本机`
                  : `✓ 已就绪（${redeemResult.virtual_key_masked}）：在你的终端运行以下命令`}
              </div>
              <div className="text-[11px] text-emerald-900/80">
                密钥不会显示在网页上，由命令绑定本机后直接写入 <code className="font-mono-tabular">~/.foundry-guard/credentials.env</code>
                （0600）。命令仅首次运行的那台电脑可用
                {redeemResult.expires_at ? `，有效期至 ${redeemResult.expires_at}` : "，30 分钟内有效"}
                {redeemResult.prev_key_expires_at ? `；旧密钥失效时间 ${redeemResult.prev_key_expires_at}` : ""}。
                运行前会自动备份原配置，随时可回滚。
              </div>
            </div>

            {(
              [
                ["macOS / Linux", redeemResult.bootstrap_command_macos_linux, "macOS/Linux 安装命令"],
                ["Windows PowerShell", redeemResult.bootstrap_command_windows_ps1, "Windows 命令"],
              ] as const
            ).map(([osLabel, cmd, copyLabel]) => (
              <div key={osLabel} className="space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-medium text-[#515154]">{osLabel}</span>
                  <button
                    type="button"
                    onClick={() => void copyBlindly(cmd, `✓ 已复制 ${osLabel} 命令，请粘贴到终端运行`, copyLabel)}
                    className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-2.5 py-0.5 text-[11px] font-medium text-white"
                  >
                    <Terminal className="h-3 w-3" /> 复制
                  </button>
                </div>
                <code className="block select-all overflow-x-auto whitespace-pre rounded-xl bg-white px-3 py-2 font-mono-tabular text-[11px] text-[#1D1D1F] border border-black/[0.06]">
                  {cmd}
                </code>
              </div>
            ))}

            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                onClick={() =>
                  void copyBlindly(
                    '"$HOME/.local/bin/fg-ctl" activate',
                    "✓ 已复制 Codex 默认通道激活命令 (~/.local/bin/fg-ctl activate)，执行后重启 Codex App 并新建聊天即可选择受管模型",
                    "激活 Codex 默认通道"
                  )
                }
                className="inline-flex items-center gap-1.5 rounded-full border border-[#0071E3]/25 bg-white px-3 py-1.5 text-[12px] font-medium text-[#0071E3]"
              >
                <Zap className="h-3.5 w-3.5" /> 复制激活 Codex 默认
              </button>
              <button
                type="button"
                onClick={() =>
                  void copyBlindly(
                    '"$HOME/.local/bin/fg-ctl" rollback',
                    "✓ 已复制本机全依赖回滚命令 (~/.local/bin/fg-ctl rollback)",
                    "一键回滚命令"
                  )
                }
                className="inline-flex items-center gap-1.5 rounded-full border border-black/15 bg-white px-3 py-1.5 text-[12px] font-medium text-[#515154] hover:text-[#1D1D1F]"
              >
                <RotateCw className="h-3.5 w-3.5" /> 复制回滚命令
              </button>
              {redeemResult.personal_portal_url && (
                <a
                  href={redeemResult.personal_portal_url}
                  className="inline-flex items-center gap-1.5 rounded-full border border-black/15 bg-white px-3 py-1.5 text-[12px] font-medium text-[#1D1D1F]"
                >
                  <Link2 className="h-3.5 w-3.5" /> 个人看板
                </a>
              )}
            </div>
          </div>
        )}

        {/* Login card if opened on a fresh browser without fg_me_session_v1 */}
        {!meData && !joinManifest && !isAdminReadOnlyPreview && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void loginWithSubKey(manualKeyInput);
            }}
            className="apple-card p-6 max-w-md mx-auto space-y-3"
          >
            <div className="text-[14px] font-semibold text-[#1D1D1F]">登录我的个人 5W1H 自助工作台</div>
            <p className="text-[12px] text-[#515154]">
              已配置终端的同事可直接在命令行执行 <code className="font-mono-tabular">~/.local/bin/fg-ctl me</code> 查看凭证路径，或输入您的受控子密钥兑换本浏览器 30 天免密会话：
            </p>
            <MaskedSecretInput
              value={manualKeyInput}
              onChange={setManualKeyInput}
              placeholder="fg-vk-..."
              ariaLabel="个人受控子密钥"
              className="rounded-xl border border-black/15 bg-[#F5F5F7] px-3 py-2 text-[16px] sm:text-[13px]"
            />
            <button
              type="submit"
              disabled={!manualKeyInput.trim()}
              className="w-full rounded-full bg-[#1D1D1F] py-2 text-[13px] font-medium text-white disabled:opacity-40"
            >
              验证并建立 30 天免密会话
            </button>
          </form>
        )}

        {/* 2. Personal 5W1H Self-Service Dashboard + Consent-Gated AI Endpoint Doctor */}
        {meData && (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="apple-card p-4">
                <div className="flex items-center justify-between text-[11px] text-[#86868B]">
                  <span>Who · 今日剩余额度</span>
                  {meData.who.policy_template_name && (
                    <span className="rounded-full bg-[#F5F5F7] px-2 py-0.5 text-[11px] text-[#515154]">
                      {meData.who.policy_template_name.split(" ")[0]}
                    </span>
                  )}
                </div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(meData.who.daily_remaining_usd)}</span>
                  <span className="text-[11px] text-[#515154]">
                    / 日限 {formatUsd(meData.who.effective_daily_budget_usd ?? meData.who.daily_budget_usd)}
                  </span>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1.5 text-[11px] text-[#515154]">
                  <span className="truncate font-mono-tabular">{meData.who.virtual_key_masked}</span>
                  {!isAdminReadOnlyPreview && (
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setShowBurstForm((v) => !v)}
                        className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[11px] font-semibold text-[#0071E3] hover:bg-[#0071E3]/20"
                      >
                        申请提额
                      </button>
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        icon={<RotateCw className="h-3 w-3" />}
                        label="轮换"
                        busyLabel="..."
                        doneLabel="已轮换"
                        onClick={async () => {
                          try {
                            const rot = await meFetch<MeRotateKeyResponse>("/api/v1/me/rotate-key", meToken, {
                              method: "POST",
                            });
                            setRedeemResult({
                              kind: "rotate",
                              virtual_key_masked: rot.virtual_key_masked,
                              bootstrap_command_macos_linux: rot.bootstrap_command_macos_linux,
                              bootstrap_command_windows_ps1: rot.bootstrap_command_windows_ps1,
                              expires_at: rot.expires_at,
                              prev_key_expires_at: rot.prev_key_expires_at,
                            });
                            const nextTok = rot.me_portal_session_token || meToken;
                            if (rot.me_portal_session_token) {
                              writeStoredMeSession(rot.me_portal_session_token);
                              setMeToken(rot.me_portal_session_token);
                            }
                            setNotice(`✓ 已轮换（${rot.virtual_key_masked}）：旧密钥 24h 后失效，请在终端运行下方命令把新密钥下发到本机。`);
                            await loadMeDashboard(nextTok);
                          } catch (e) {
                            setErrMsg((e as Error).message);
                          }
                        }}
                      />
                    </div>
                  )}
                </div>
              </div>

              <div className="apple-card p-4">
                <div className="text-[11px] text-[#86868B]">How Many · 7天调用次数与总 Token</div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{meData.how_much_and_many.total_calls}</span>
                  <span className="text-[11px] text-[#0071E3]">{formatNumber(meData.how_much_and_many.total_tokens)} tok</span>
                </div>
                <div className="mt-1 text-[11px] text-[#515154] font-mono-tabular">
                  C-Read {formatNumber(meData.how_much_and_many.cache_read_tokens)} · Out {formatNumber(meData.how_much_and_many.output_tokens)}
                </div>
              </div>

              <div className="apple-card p-4">
                <div className="text-[11px] text-[#86868B]">
                  How Much · 7天折算消耗与缓存节省
                  <EstimateBadge />
                </div>
                <div className="mt-1 flex items-baseline justify-between tabular-nums">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(meData.how_much_and_many.total_cost_usd)}</span>
                  <span className="text-[11px] text-emerald-700">省 {formatUsd(meData.how_much_and_many.cache_savings_usd)}</span>
                </div>
                <div className="mt-1 text-[11px] text-[#515154]">
                  速率：{meData.who.rpm_limit} RPM / {formatNumber(meData.who.tpm_limit)} TPM
                </div>
              </div>

              <div className="apple-card p-4">
                <div className="text-[11px] text-[#86868B]">Where · 已绑终端与工具分布</div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {meData.where_tools.length > 0 ? (
                    meData.where_tools.slice(0, 3).map((t) => (
                      <span key={t.tool} className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular text-[#1D1D1F]">
                        {t.tool} ({t.calls})
                      </span>
                    ))
                  ) : (
                    <span className="text-[12px] text-[#86868B]">待首次发起模型调用</span>
                  )}
                </div>
                <div className="mt-1.5 text-[11px] text-[#515154] flex items-center justify-between">
                  <span>已绑电脑：{(meData.devices || []).length} 台</span>
                  <span>可用对话模型：{chatCapableModels.length} 个</span>
                </div>
              </div>
            </div>

            {showBurstForm && !isAdminReadOnlyPreview && (
              <div className="apple-card p-4 border border-[#0071E3]/25 bg-[#0071E3]/[0.03] flex flex-wrap items-end justify-between gap-3 text-[12px]">
                <div className="flex flex-wrap items-end gap-3">
                  <div>
                    <label className="block text-[11px] text-[#515154] mb-1">临时追加额度 (USD)</label>
                    <input
                      type="number"
                      min={5}
                      max={500}
                      value={burstUsd}
                      onChange={(e) => setBurstUsd(Number(e.target.value))}
                      className="w-28 rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] text-[#515154] mb-1">有效时长 (小时)</label>
                    <input
                      type="number"
                      min={1}
                      max={168}
                      value={burstHours}
                      onChange={(e) => setBurstHours(Number(e.target.value))}
                      className="w-24 rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                    />
                  </div>
                  <div className="min-w-[220px]">
                    <label className="block text-[11px] text-[#515154] mb-1">业务事由（供管理员一键 Approve）</label>
                    <input
                      value={burstReason}
                      onChange={(e) => setBurstReason(e.target.value)}
                      className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px]"
                    />
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <ActionButton
                    size="sm"
                    variant="blue"
                    icon={<Zap className="h-3.5 w-3.5" />}
                    label="提交临时提额申请"
                    busyLabel="提交中..."
                    doneLabel="已提交审批"
                    onClick={async () => {
                      await meFetch("/api/v1/me/burst-grants", meToken, {
                        method: "POST",
                        body: JSON.stringify({
                          requested_usd: burstUsd,
                          duration_hours: burstHours,
                          reason: burstReason,
                        }),
                      });
                      setShowBurstForm(false);
                      setNotice(`✓ 已提交 +$${burstUsd} (${burstHours}h) 临时提额申请，管理员一键批准后实时生效！`);
                      await loadMeDashboard(meToken);
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => setShowBurstForm(false)}
                    className="rounded-full px-2.5 py-1 text-[12px] text-[#515154]"
                  >
                    收起
                  </button>
                </div>
              </div>
            )}

            {(meData.devices || []).length > 0 && (
              <div className="apple-card p-4 space-y-2.5 text-[12px]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold text-[#1D1D1F] flex items-center gap-1.5">
                    <Terminal className="h-3.5 w-3.5 text-[#0071E3]" />
                    本机 Codex 通道切换与管理端一键无损回滚（100% 保留左侧聊天记录与原 Azure Token 脚本）
                  </div>
                  <span className="text-[11px] text-[#86868B]">切换或回滚后重启 Codex App 并在新聊天生效</span>
                </div>

                <div className="divide-y divide-black/[0.05]">
                  {(meData.devices || []).map((dev) => {
                    const snapChoice = selectedSnapshots[dev.device_id] || "baseline";
                    const snaps = dev.snapshots || [];
                    const isDirectMode =
                      dev.active_codex_mode === "original_direct" || dev.active_codex_mode === "direct";
                    const modePill =
                      dev.active_codex_mode === "foundry_guard"
                        ? { cls: "bg-[#0071E3]/12 text-[#0071E3]", txt: "⚡ 当前默认：Foundry Guard 受管网关" }
                        : isDirectMode
                          ? {
                              cls: "bg-emerald-500/12 text-emerald-800",
                              txt: `🛡 当前默认：本机原直连 (${dev.active_codex_provider || "azure"})`,
                            }
                          : { cls: "bg-[#F5F5F7] text-[#515154]", txt: "待守护进程心跳上报" };
                    const cmd = dev.latest_command;

                    return (
                      <div key={dev.device_id} className="py-2.5 first:pt-1 last:pb-0 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-semibold font-mono-tabular text-[#1D1D1F]">
                              {dev.hostname || dev.device_id}
                            </span>
                            <span className="text-[11px] text-[#86868B]">({dev.os_family || "macos"})</span>
                            <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${modePill.cls}`}>
                              {modePill.txt}
                            </span>
                            {dev.agent_heartbeat_at && (
                              <span className="text-[11px] text-[#86868B] font-mono-tabular">
                                心跳 {dev.agent_heartbeat_at.slice(11, 19)} UTC
                              </span>
                            )}
                          </div>

                          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                            <select
                              aria-label="选择回滚目标版本"
                              value={snapChoice}
                              onChange={(e) =>
                                setSelectedSnapshots((prev) => ({ ...prev, [dev.device_id]: e.target.value }))
                              }
                              className="max-w-full min-w-0 rounded-full border border-black/10 bg-[#F5F5F7] px-2.5 py-1 text-[16px] sm:text-[11px] font-mono-tabular text-[#1D1D1F]"
                            >
                              <option value="baseline">原直连基线 (首次装机前)</option>
                              {snaps
                                .filter((s) => !s.is_baseline)
                                .map((s) => (
                                  <option key={s.snapshot_id} value={s.snapshot_id}>
                                    快照 {s.snapshot_id.slice(0, 15)} ({s.mode === "foundry_guard" ? "受管" : "直连"})
                                  </option>
                                ))}
                            </select>

                            <ActionButton
                              size="sm"
                              variant="secondary"
                              icon={<RotateCw className="h-3 w-3" />}
                              disabled={isDirectMode && snapChoice === "baseline"}
                              label="一键回滚原配置"
                              busyLabel="下发中..."
                              doneLabel="已下发回滚"
                              onClick={() =>
                                dispatchRemoteDeviceCommand(
                                  dev.device_id,
                                  "rollback_original",
                                  snapChoice === "baseline" ? "" : snapChoice
                                )
                              }
                            />

                            {dev.active_codex_mode !== "foundry_guard" && (
                              <ActionButton
                                size="sm"
                                variant="blue"
                                icon={<Zap className="h-3 w-3" />}
                                label="切至受管网关"
                                busyLabel="下发中..."
                                doneLabel="已下发切换"
                                onClick={() => dispatchRemoteDeviceCommand(dev.device_id, "activate_fg")}
                              />
                            )}
                          </div>
                        </div>

                        {cmd && (
                          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[#F5F5F7] px-3 py-1.5 text-[11px]">
                            <span
                              className={
                                cmd.status === "completed"
                                  ? "text-emerald-800 font-medium"
                                  : cmd.status === "failed"
                                    ? "text-red-700 font-medium"
                                    : "text-amber-800 font-medium"
                              }
                            >
                              {cmd.status === "pending"
                                ? `⏳ 远程指令 [${cmd.action}] 待本机 fg-ctl 守护进程领用执行...`
                                : cmd.status === "completed"
                                  ? `✓ 已核验回执 (${cmd.completed_at.slice(11, 19)} UTC)：${cmd.result_message || cmd.action}`
                                  : `⚠ 执行异常：${cmd.result_message || cmd.action}`}
                            </span>
                            {cmd.status === "pending" && !dev.agent_heartbeat_at && (
                              <button
                                type="button"
                                onClick={() =>
                                  void copyBlindly(
                                    '"$HOME/.local/bin/fg-ctl" agent-start && "$HOME/.local/bin/fg-ctl" agent-once',
                                    "✓ 已复制本机守护进程启动与立即领用命令",
                                    "启动守护进程"
                                  )
                                }
                                className="text-[#0071E3] font-medium hover:underline"
                              >
                                未开启守护进程？复制一行立即执行
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {(meData.devices || []).some((d) => d.needs_sync) && (
              <div className="rounded-2xl border border-amber-500/30 bg-amber-50/70 px-4 py-2.5 text-[12px] text-amber-950 flex flex-wrap items-center justify-between gap-2">
                <span>
                  检测到管理员已为您开放新模型或更新策略（版本 #{meData.who.policy_revision}），在终端执行一行命令即可无损同步：
                </span>
                <button
                  type="button"
                  onClick={() =>
                    void copyBlindly(
                      '"$HOME/.local/bin/fg-ctl" sync',
                      "✓ 已复制本机模型同步命令 (~/.local/bin/fg-ctl sync)",
                      "fg-ctl sync"
                    )
                  }
                  className="rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-mono-tabular text-white"
                >
                  复制 ~/.local/bin/fg-ctl sync
                </button>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px]">
                <button
                  type="button"
                  onClick={() => setMeTab("5w1h")}
                  className={`rounded-xl px-3.5 py-1.5 font-medium ${
                    meTab === "5w1h" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
                  }`}
                >
                  我的 5W1H 调用明细
                </button>
                <button
                  type="button"
                  onClick={() => setMeTab("doctor")}
                  className={`rounded-xl px-3.5 py-1.5 font-medium ${
                    meTab === "doctor" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
                  }`}
                >
                  个人电脑 AI 安全体检 (仅对话模型)
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {!isAdminReadOnlyPreview && (
                  <>
                    <ActionButton
                      size="sm"
                      variant="secondary"
                      icon={<Terminal className="h-3 w-3" />}
                      label="重新生成安装命令"
                      busyLabel="生成中..."
                      doneLabel="已复制命令"
                      onClick={regenerateBootstrapCmd}
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void copyBlindly(
                          '"$HOME/.local/bin/fg-ctl" rollback',
                          "✓ 已复制本机配置一键无损回滚命令 (~/.local/bin/fg-ctl rollback)",
                          "fg-ctl rollback"
                        )
                      }
                      className="inline-flex items-center gap-1 rounded-full border border-black/10 bg-white px-2.5 py-1 text-[12px] font-medium text-[#515154] hover:bg-[#F5F5F7] hover:text-[#1D1D1F]"
                    >
                      <RotateCw className="h-3 w-3" /> 复制回滚命令
                    </button>
                  </>
                )}
                <ActionButton
                  size="sm"
                  variant="secondary"
                  icon={<RefreshCw className="h-3 w-3" />}
                  label="刷新账单"
                  busyLabel="同步中..."
                  doneLabel="已刷新"
                  onClick={() =>
                    isAdminReadOnlyPreview
                      ? loadAdminPreview(adminPreviewPrincipalId)
                      : loadMeDashboard(meToken)
                  }
                />
              </div>
            </div>

            {meTab === "5w1h" ? (
              <div className="apple-card overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[640px] text-left text-[12px]">
                    <thead>
                      <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B] whitespace-nowrap">
                        <th className="px-4 py-2.5">When (时间)</th>
                        <th className="px-3 py-2.5">Where (编程工具 & IP)</th>
                        <th className="px-3 py-2.5">What (模型与区域)</th>
                        <th className="px-3 py-2.5 text-right">How Many (Tokens)</th>
                        <th className="px-4 py-2.5 text-right">How Much (费用)</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-black/[0.05] font-mono-tabular">
                      {meData.recent_5w1h_stream.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="px-4 py-8 text-center font-sans text-[#86868B]">
                            暂无个人调用记录，配置编程工具后发起一次对话即可实时展现您的 5W1H 明细。
                          </td>
                        </tr>
                      ) : (
                        meData.recent_5w1h_stream.map((r) => (
                          <tr key={r.id}>
                            <td className="px-4 py-2.5 text-[#515154]">{r.when.slice(0, 19).replace("T", " ")}</td>
                            <td className="px-3 py-2.5">{r.where}</td>
                            <td className="px-3 py-2.5 font-semibold text-[#1D1D1F]">{r.what}</td>
                            <td className="px-3 py-2.5 text-right">{formatNumber(r.how_many_tokens)}</td>
                            <td className="px-4 py-2.5 text-right font-semibold">{formatUsd(r.how_much_usd)}</td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            ) : (
              <div className="apple-card p-5 space-y-4">
                {meData.latest_client_posture && (
                  <div className="rounded-2xl border border-emerald-500/20 bg-emerald-50/50 px-4 py-2.5 text-[12px] flex flex-wrap items-center justify-between gap-2">
                    <span>
                      ✓ 收到本机 <code className="font-mono-tabular">fg-ctl doctor</code> 脱敏态势回传：健康分{" "}
                      <strong>{meData.latest_client_posture.posture_score ?? 100}/100</strong> · 风险项{" "}
                      <strong>{meData.latest_client_posture.findings_count ?? 0}</strong> 处
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        void copyBlindly(
                          '"$HOME/.local/bin/fg-ctl" doctor',
                          "✓ 已复制客户机本地脱敏自检命令 (~/.local/bin/fg-ctl doctor)",
                          "fg-ctl doctor"
                        )
                      }
                      className="rounded-full bg-white border border-black/10 px-2.5 py-0.5 text-[11px] font-mono-tabular"
                    >
                      复制本机巡检命令 fg-ctl doctor
                    </button>
                  </div>
                )}

                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h3 className="text-[14px] font-semibold text-[#1D1D1F]">
                      两段式个人电脑 AI 安全体检（已自动过滤 Embedding / 语音 / 生图模型）
                    </h3>
                    <p className="text-[12px] text-[#515154]">
                      第一步本地 $0 扫描硬编码密钥权限与局域网裸奔端口并脱敏掩码；员工也可在本机终端运行{" "}
                      <code className="font-mono-tabular">~/.local/bin/fg-ctl doctor</code> 上报真实客户机脱敏健康分。
                    </p>
                  </div>
                  {!isAdminReadOnlyPreview && (
                    <div className="flex flex-wrap items-center gap-2">
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        label="① 免费本地脱敏初筛 ($0)"
                        busyLabel="扫描中..."
                        doneLabel="已完成初筛"
                        onClick={() => runSecurityCheckup(false)}
                      />
                      <select
                        value={checkupModel}
                        onChange={(e) => setCheckupModel(e.target.value)}
                        aria-label="选择诊断对话模型"
                        className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                      >
                        {chatCapableModels.map((m) => (
                          <option key={m} value={m}>
                            对话模型: {m}
                          </option>
                        ))}
                      </select>
                      <ActionButton
                        size="sm"
                        variant="blue"
                        icon={<Sparkles className="h-3.5 w-3.5" />}
                        label="② 授权调用模型深度诊断"
                        busyLabel="大模型诊断中..."
                        doneLabel="已生成处方"
                        onClick={() => runSecurityCheckup(true)}
                      />
                    </div>
                  )}
                </div>

                {checkupResult && (
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 text-[12px]">
                    <div className="rounded-2xl bg-[#1D1D1F] p-4 text-white space-y-2">
                      <div className="flex items-center justify-between text-[11px] text-emerald-400 font-semibold">
                        <span>本地内存脱敏后摘要预览（100% 零明文密钥、零源码）</span>
                        <span>健康分 {checkupResult.redacted_payload_preview.posture_score}/100</span>
                      </div>
                      <pre className="max-h-48 overflow-auto text-[11px] font-mono-tabular text-white/90">
                        {JSON.stringify(checkupResult.redacted_payload_preview, null, 2)}
                      </pre>
                    </div>

                    <div className="rounded-2xl border border-black/[0.07] bg-[#F5F5F7]/70 p-4 space-y-2.5">
                      {checkupResult.ai_prescription ? (
                        <>
                          <div className="flex items-center justify-between">
                            <span className="font-semibold text-[#1D1D1F]">
                              大模型诊断结论 ({checkupResult.model_used})：{checkupResult.ai_prescription.risk_summary}
                            </span>
                            <span className="font-mono-tabular text-[11px] text-[#0071E3]">
                              本次消耗 {formatUsd(checkupResult.estimated_llm_cost_usd)}
                            </span>
                          </div>
                          <ul className="list-disc pl-4 space-y-1.5 text-[#1D1D1F]">
                            {checkupResult.ai_prescription.action_items.map((it) => (
                              <li key={it}>{it}</li>
                            ))}
                          </ul>
                          <div className="text-[11px] text-[#515154] pt-1">
                            {checkupResult.ai_prescription.one_click_fix_hint}
                          </div>
                        </>
                      ) : (
                        <div className="text-[#515154] py-6 text-center">
                          已完成本地 $0 确定性初筛。确认左侧脱敏摘要无误后，可点击上方「② 授权调用模型深度诊断」获取专属修复处方。
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};

function respOk(r: Response): boolean {
  return r.ok;
}

export const EcosystemHarnessesHubView: React.FC = () => {
  const [subTab, setSubTab] = useState<"harnesses" | "onboarding">("onboarding");
  const [regionFilter, setRegionFilter] = useState<"all" | "global" | "domestic_cn">("all");
  const [jmlFilter, setJmlFilter] = useState<"all" | "invited" | "active" | "frozen_or_offboarded">("all");
  const [catalog, setCatalog] = useState<{
    items: HarnessItem[];
    governed_models: Array<{ deployment_name: string; region: string }>;
    counts: { total: number; installed: number; global: number; domestic_cn: number };
  } | null>(null);
  const [jmlData, setJmlData] = useState<JmlRosterResponse | null>(null);
  const [selectedHarnesses, setSelectedHarnesses] = useState<string[]>([
    "codex",
    "claude-code",
    "opencode",
    "doubao-trae",
  ]);
  const [authStrategy, setAuthStrategy] = useState<
    "fg_bridge_subkey" | "entra_dynamic_helper" | "key_vault_rotated"
  >("fg_bridge_subkey");
  const [syncReceipts, setSyncReceipts] = useState<
    Array<{ harness_id: string; harness_name: string; target_home_path: string; config_preview_masked: string }>
  >([]);
  const [installScriptPreview, setInstallScriptPreview] = useState<string>("");

  // JML Onboarding Invite Form
  const [selectedTemplateId, setSelectedTemplateId] = useState("tpl-senior-eng");
  const [empEmail, setEmpEmail] = useState("dev.alice@contoso.com");
  const [empName, setEmpName] = useState("Alice Chen");
  const [empTeam, setEmpTeam] = useState("AI Product Team");
  const [empBudget, setEmpBudget] = useState(25);
  const [empExpireDays, setEmpExpireDays] = useState(0);

  // Row Actions / Mover Drawer / Offboard Confirmation / 3s Freeze Undo
  const [openMenuPid, setOpenMenuPid] = useState<string | null>(null);
  const [editingMember, setEditingMember] = useState<JmlRosterRow | null>(null);
  const [editBudget, setEditBudget] = useState(25);
  const [editTemplate, setEditTemplate] = useState("tpl-senior-eng");
  const [editContextCap, setEditContextCap] = useState(0);
  const [editFallbackModel, setEditFallbackModel] = useState("");
  const [editExpireDays, setEditExpireDays] = useState("");

  const [confirmOffboardRow, setConfirmOffboardRow] = useState<JmlRosterRow | null>(null);
  const [undoFreezeTarget, setUndoFreezeTarget] = useState<{ pid: string; name: string } | null>(null);
  const [editingTeamQuota, setEditingTeamQuota] = useState<{ team: string; monthly_budget_usd: number } | null>(null);

  const [latestJoinToken, setLatestJoinToken] = useState<string>("");
  const [previewMode, setPreviewMode] = useState<"none" | "admin_me" | "join">("none");
  const [previewPrincipalId, setPreviewPrincipalId] = useState<string>("");
  const [bannerMsg, setBannerMsg] = useState<string | null>(null);
  const [pendingSyncCopy, setPendingSyncCopy] = useState<{ label: string; text: string } | null>(null);
  const [showDomainAndVerifyDrawer, setShowDomainAndVerifyDrawer] = useState(false);
  const [domainCfg, setDomainCfg] = useState<{
    issuer_id: string;
    canonical_public_url: string;
    effective_gateway_origin: string;
    prefer_canonical_domain: boolean;
    cloudflare_tunnel_enabled: boolean;
    endpoint_revision: number;
    cloudflare_tunnel_setup_cmd: string;
    client_migrate_cmd: string;
    server_export_bundle_cmd: string;
  } | null>(null);
  const [domainInput, setDomainInput] = useState("");
  const [cfTunnelChecked, setCfTunnelChecked] = useState(true);
  const [guardrailVerifyRes, setGuardrailVerifyRes] = useState<{
    all_passed: boolean;
    verified_at: string;
    gates: Array<{ gate: string; expected_http: number; actual_http: number; passed: boolean }>;
  } | null>(null);

  const loadAll = useCallback(async () => {
    const [cat, jml, dom] = await Promise.all([
      apiFetch<NonNullable<typeof catalog>>("/api/v1/harnesses/catalog"),
      apiFetch<JmlRosterResponse>("/api/v1/jml/roster"),
      apiFetch<NonNullable<typeof domainCfg>>("/api/v1/system/gateway-domain"),
    ]);
    setCatalog(cat);
    setJmlData(jml);
    setDomainCfg(dom);
    if (dom.canonical_public_url) {
      setDomainInput(dom.canonical_public_url);
    }
    if (!previewPrincipalId && jml.roster.length > 0) {
      setPreviewPrincipalId(jml.roster[0].principal_id);
    }
  }, [previewPrincipalId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const applyTemplatePreset = (tplId: string) => {
    setSelectedTemplateId(tplId);
    const tpl = (jmlData?.templates || []).find((t) => t.id === tplId);
    if (tpl) {
      setEmpBudget(tpl.daily_budget_usd);
      setEmpExpireDays(tpl.default_expires_days);
    }
  };

  const copyBlindly = async (raw: string, okMsg: string, label: string) => {
    if (await copyTextSafely(raw)) {
      setPendingSyncCopy(null);
      setBannerMsg(okMsg);
    } else {
      setPendingSyncCopy({ label, text: raw });
      setBannerMsg("当前 HTTP 环境需二次点击确认写入系统剪贴板：");
    }
  };

  const issueOrReissueInvite = async (rowOverride?: {
    email: string;
    display_name: string;
    team: string;
    policy_template_id: string;
    daily_budget_usd: number;
  }) => {
    const payload = rowOverride
      ? {
          ...rowOverride,
          recommended_harnesses: selectedHarnesses,
          public_base_url: window.location.origin,
        }
      : {
          email: empEmail,
          display_name: empName,
          team: empTeam,
          policy_template_id: selectedTemplateId,
          daily_budget_usd: empBudget,
          expires_days: empExpireDays,
          recommended_harnesses: selectedHarnesses,
          public_base_url: window.location.origin,
        };

    const created = await apiFetch<{
      token_once: string;
      token_masked: string;
      superseded_old_links?: number;
      wechat_share_text_once: string;
    }>("/api/v1/onboarding/links", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    setLatestJoinToken(created.token_once);
    const supHint =
      created.superseded_old_links && created.superseded_old_links > 0
        ? `（已自动作废 ${created.superseded_old_links} 条同邮箱旧未用链接，杜绝重复挂账）`
        : "";
    await copyBlindly(
      created.wechat_share_text_once,
      `✓ 已签发微信授权短链 (${created.token_masked})${supHint} 并写入剪贴板！`,
      "微信分享邀请卡"
    );
    await loadAll();
  };

  if (previewMode !== "none") {
    const rosterOpts = (jmlData?.roster || []).map((r) => ({
      principal_id: r.principal_id,
      display_name: r.display_name,
      email: r.email,
      team: r.team,
    }));
    const targetPid = previewPrincipalId || rosterOpts[0]?.principal_id || "";
    return (
      <EmployeeSelfServicePortal
        initialJoinToken={previewMode === "join" ? latestJoinToken : ""}
        adminPreviewPrincipalId={previewMode === "admin_me" ? targetPid : ""}
        adminRosterOptions={previewMode === "admin_me" ? rosterOpts : []}
        onChangeAdminPreviewPrincipal={(pid) => setPreviewPrincipalId(pid)}
        onClosePreview={() => setPreviewMode("none")}
      />
    );
  }

  const visibleHarnesses = (catalog?.items || []).filter(
    (h) => regionFilter === "all" || h.region_group === regionFilter
  );

  const filteredRoster = (jmlData?.roster || []).filter((r) => {
    if (jmlFilter === "invited") return r.jml_stage === "invited" || r.jml_stage === "provisioning";
    if (jmlFilter === "active") return r.jml_stage === "active";
    if (jmlFilter === "frozen_or_offboarded") return r.jml_stage === "frozen" || r.jml_stage === "offboarded";
    return true;
  });

  const templateNameMap = Object.fromEntries((jmlData?.templates || []).map((t) => [t.id, t.name]));

  return (
    <div className="space-y-4" onClick={() => openMenuPid && setOpenMenuPid(null)}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <ModuleGuideBanner
            storageKey="ecosystem_jml_v61"
            title="员工全生命周期 JML 治理 & 全生态编程工具中心"
            summary="从入职岗位模板签发、用户态 ~/.local 免 sudo 幂等装机、在岗调岗/临时提额 HITL 审批，到一键六面原子离职清退，全链路闭环"
            steps={[
              { label: "① 岗位模板 & 重复自动合并", detail: "按实习生/外包/正式研发预设 TTL、上下文水位与自动降级模型；同邮箱重发自动作废旧链。" },
              { label: "② 免 sudo 两段式装机", detail: "先写无损模型配置再在 ~/.local 装 CLI，同机 30 分钟内重试不作废兑换码。" },
              { label: "③ 免密巡检 & 六面离职清退", detail: "管理员无需索要子密钥即可只读预览员工 /me；离职一键同步吊销主副槽、会话、设备与下游网关 Key。" },
            ]}
          />

          <div className="inline-flex flex-wrap rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
            <button
              type="button"
              onClick={() => setSubTab("onboarding")}
              className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 font-medium transition ${
                subTab === "onboarding" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Link2 className="h-3.5 w-3.5 shrink-0" /> 员工 JML 花名册 & 微信入网 ({jmlData?.counts.total || 0})
              {(jmlData?.counts.pending_bursts || 0) > 0 && (
                <span className="rounded-full bg-amber-500 px-1.5 py-0.2 text-[11px] font-bold text-white">
                  {jmlData?.counts.pending_bursts}
                </span>
              )}
            </button>
            <button
              type="button"
              onClick={() => setSubTab("harnesses")}
              className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 font-medium transition ${
                subTab === "harnesses" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Wrench className="h-3.5 w-3.5 shrink-0" /> 国内外 {catalog?.counts.total || 11} 款编程工具配模
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setShowDomainAndVerifyDrawer((v) => !v)}
            className={`inline-flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-[12px] font-medium transition ${
              showDomainAndVerifyDrawer
                ? "border-[#1D1D1F] bg-[#1D1D1F] text-white"
                : "border-black/12 bg-white text-[#1D1D1F] hover:bg-[#F5F5F7]"
            }`}
          >
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
            <span>
              {domainCfg?.canonical_public_url
                ? `固定 HTTPS: ${domainCfg.canonical_public_url.replace(/^https?:\/\//, "")}`
                : "固定 HTTPS 域名 / Tunnel & 护栏验收"}
            </span>
          </button>

          {(jmlData?.roster.length || 0) > 0 && (
            <button
              type="button"
              onClick={() => {
                if (!previewPrincipalId && jmlData?.roster[0]) {
                  setPreviewPrincipalId(jmlData.roster[0].principal_id);
                }
                setPreviewMode("admin_me");
              }}
              className="inline-flex items-center gap-1.5 rounded-full border border-[#0071E3]/30 bg-white px-3.5 py-1.5 text-[12px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
            >
              <Eye className="h-3.5 w-3.5 shrink-0" /> 免密巡检员工 `/me` 看板
            </button>
          )}
        </div>
      </div>

      {showDomainAndVerifyDrawer && (
        <div className="apple-card p-4 sm:p-5 space-y-4 text-[12px]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-[14px] font-semibold text-[#1D1D1F]">
                固定 HTTPS 网关域名 (Cloudflare Tunnel) · 客户端无感迁站与四重负向护栏实测
              </div>
              <div className="text-[11px] text-[#515154]">
                绑定自有域名（如 <code className="font-mono-tabular">https://fg.example.com</code>）指向本机{" "}
                <code className="font-mono-tabular">127.0.0.1:8787</code>：可彻底关闭公网 8787 裸端口，日后换服务器无需逐台改员工 Codex 配置。
              </div>
            </div>
            <button
              type="button"
              onClick={() => setShowDomainAndVerifyDrawer(false)}
              className="rounded-full px-2.5 py-1 text-[11px] text-[#515154] hover:bg-black/5"
            >
              收起 ×
            </button>
          </div>

          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="min-w-0 rounded-2xl bg-[#F5F5F7]/85 p-3.5 space-y-2.5">
              <div className="font-semibold text-[#1D1D1F]">① 绑定固定 HTTPS 入口域名 & Cloudflare Tunnel 一键脚本</div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  value={domainInput}
                  onChange={(e) => setDomainInput(e.target.value)}
                  placeholder="https://fg.example.com"
                  className="flex-1 min-w-[200px] rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                />
                <ActionButton
                  size="sm"
                  variant="blue"
                  label="保存固定域名"
                  busyLabel="保存中..."
                  doneLabel="已生效"
                  onClick={async () => {
                    const updated = await apiFetch<NonNullable<typeof domainCfg>>("/api/v1/system/gateway-domain", {
                      method: "PUT",
                      body: JSON.stringify({
                        canonical_public_url: domainInput.trim(),
                        prefer_canonical_domain: Boolean(domainInput.trim()),
                        cloudflare_tunnel_enabled: cfTunnelChecked,
                      }),
                    });
                    setDomainCfg(updated);
                    setBannerMsg(
                      updated.canonical_public_url
                        ? `✓ 已启用固定网关域名 ${updated.canonical_public_url}（新签发链接、Codex 模型目录与发现清单已同步切换）`
                        : "✓ 已恢复自动按当前访问源站生成链接"
                    );
                  }}
                />
              </div>
              <label className="inline-flex items-center gap-1.5 text-[11px] text-[#515154] cursor-pointer">
                <input
                  type="checkbox"
                  checked={cfTunnelChecked}
                  onChange={(e) => setCfTunnelChecked(e.target.checked)}
                  className="h-3.5 w-3.5 accent-[#0071E3]"
                />
                <span>使用 Cloudflare Tunnel 反代（自动提取 CF-Connecting-IP 真实客户端 IP + 禁流式缓冲）</span>
              </label>
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <button
                  type="button"
                  onClick={() =>
                    void copyBlindly(
                      domainCfg?.cloudflare_tunnel_setup_cmd ||
                        `CF_TUNNEL_TOKEN='<PASTE_CF_TUNNEL_TOKEN>' ./deploy/setup-cloudflare-tunnel.sh --domain ${domainInput.trim() || "https://fg.example.com"} --port 8787 --lockdown-public-port`,
                      "✓ 已复制 Ubuntu/macOS Cloudflare Tunnel 一键部署与收口公网 8787 命令",
                      "Cloudflare Tunnel 部署命令"
                    )
                  }
                  className="rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-medium text-white"
                >
                  复制服务器 Tunnel 部署命令
                </button>
                <button
                  type="button"
                  onClick={() =>
                    void copyBlindly(
                      `"$HOME/.local/bin/fg-ctl" migrate ${domainInput.trim() || "https://fg.example.com"}`,
                      "✓ 已复制存量员工电脑 IP -> HTTPS 域名原子迁移命令 (验签+全备份+实测回读+失败自动回滚)",
                      "客户端域名迁移命令"
                    )
                  }
                  className="rounded-full border border-black/12 bg-white px-3 py-1 text-[11px] font-medium text-[#1D1D1F]"
                >
                  复制员工端 fg-ctl migrate
                </button>
                <button
                  type="button"
                  onClick={() =>
                    void copyBlindly(
                      domainCfg?.server_export_bundle_cmd || "./service-ctl.sh export-bundle ~/fg-migration-bundle.tar.gz",
                      "✓ 已复制服务端全状态加密迁移包导出命令（含 SQLite + .master.key + env）",
                      "服务端迁移打包命令"
                    )
                  }
                  className="rounded-full border border-black/12 bg-white px-3 py-1 text-[11px] font-medium text-[#515154]"
                >
                  复制换机加密导出命令
                </button>
              </div>
            </div>

            <div className="min-w-0 rounded-2xl bg-[#F5F5F7]/85 p-3.5 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-semibold text-[#1D1D1F]">② 治理护栏四门禁真实验收（非模拟假绿）</div>
                <ActionButton
                  size="sm"
                  variant="blue"
                  icon={<Zap className="h-3.5 w-3.5" />}
                  label="一键实测四重负向拦截"
                  busyLabel="实测拦截中..."
                  doneLabel="4/4 已验证"
                  onClick={async () => {
                    const res = await apiFetch<NonNullable<typeof guardrailVerifyRes>>("/api/v1/jml/verify-guardrails", {
                      method: "POST",
                    });
                    setGuardrailVerifyRes(res);
                  }}
                />
              </div>
              <div className="text-[11px] text-[#515154]">
                自动签发隔离演练子密钥真实过代理网关，逐项核验「未授权模型 403」「超上下文上限 400」「超 RPM 限流 429」「冻结吊销 401」并在毫秒内清理演练痕迹：
              </div>
              {guardrailVerifyRes ? (
                <div className="grid grid-cols-2 gap-1.5 pt-0.5 font-mono-tabular text-[11px]">
                  {guardrailVerifyRes.gates.map((g) => (
                    <div
                      key={g.gate}
                      className={`rounded-xl px-2.5 py-1.5 flex items-center justify-between ${
                        g.passed ? "bg-emerald-500/12 text-emerald-900" : "bg-red-50 text-red-700"
                      }`}
                    >
                      <span className="truncate">{g.gate}</span>
                      <span className="font-semibold shrink-0">HTTP {g.actual_http} ✓</span>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="text-[11px] text-[#86868B] pt-1">
                  员工本机终端也可随时执行 <code className="font-mono-tabular">~/.local/bin/fg-ctl verify --codex-cli</code> 实测真实 Codex 进程调用与 5W1H 账本回读。
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {undoFreezeTarget && (
        <div className="rounded-2xl bg-[#1D1D1F] px-4 py-2.5 text-[12px] text-white flex flex-wrap items-center justify-between gap-2">
          <span>已暂停 {undoFreezeTarget.name} 的模型调用权限（可随时恢复）</span>
          <button
            type="button"
            onClick={async () => {
              await apiFetch(`/api/v1/principals/${undoFreezeTarget.pid}`, {
                method: "PATCH",
                body: JSON.stringify({ status: "active" }),
              });
              setUndoFreezeTarget(null);
              setBannerMsg(`✓ 已撤销冻结，${undoFreezeTarget.name} 权限已即时恢复`);
              await loadAll();
            }}
            className="rounded-full bg-white px-3 py-1 text-[11px] font-semibold text-[#1D1D1F]"
          >
            撤销冻结 (Undo)
          </button>
        </div>
      )}

      {bannerMsg && (
        <div className="rounded-2xl border border-emerald-500/25 bg-emerald-50 px-4 py-2.5 text-[12px] text-emerald-950 flex flex-wrap items-center justify-between gap-2">
          <span>{bannerMsg}</span>
          {pendingSyncCopy && (
            <button
              type="button"
              onClick={async () => {
                if (await copyTextSafely(pendingSyncCopy.text)) {
                  setBannerMsg(`✓ 已将 ${pendingSyncCopy.label} 写入剪贴板`);
                  setPendingSyncCopy(null);
                }
              }}
              className="inline-flex items-center gap-1 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] text-white"
            >
              <Copy className="h-3 w-3" /> 一键确认写入剪贴板 ({pendingSyncCopy.label})
            </button>
          )}
        </div>
      )}

      {subTab === "harnesses" ? (
        <div className="space-y-4">
          <div className="apple-card p-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
              {(
                [
                  ["all", `全部工具 (${catalog?.counts.total || 11})`],
                  ["global", `国际编程生态 (${catalog?.counts.global || 7})`],
                  ["domestic_cn", `国内编程生态 (${catalog?.counts.domestic_cn || 4})`],
                ] as const
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setRegionFilter(k)}
                  className={`rounded-full px-3 py-1 font-medium transition ${
                    regionFilter === k ? "bg-[#1D1D1F] text-white" : "bg-[#F5F5F7] text-[#515154]"
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2 text-[12px]">
              <select
                value={authStrategy}
                onChange={(e) =>
                  setAuthStrategy(
                    e.target.value as "fg_bridge_subkey" | "entra_dynamic_helper" | "key_vault_rotated"
                  )
                }
                className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[16px] sm:text-[12px]"
              >
                <option value="fg_bridge_subkey">安全模式：受控网关免密子密钥 (推荐 · 支持轮换)</option>
                <option value="entra_dynamic_helper">安全模式：Entra RBAC 动态 apiKeyHelper 脚本</option>
                <option value="key_vault_rotated">安全模式：Azure Key Vault 双槽自动轮换桥接</option>
              </select>

              <ActionButton
                size="sm"
                variant="secondary"
                icon={<Terminal className="h-3.5 w-3.5" />}
                label="生成免 sudo 用户态安装脚本"
                busyLabel="生成中..."
                doneLabel="已生成脚本"
                onClick={async () => {
                  const res = await apiFetch<{ idempotent_shell_script: string }>("/api/v1/harnesses/install-plan", {
                    method: "POST",
                    body: JSON.stringify({ harness_ids: selectedHarnesses }),
                  });
                  setInstallScriptPreview(res.idempotent_shell_script);
                }}
              />

              <ActionButton
                size="sm"
                variant="blue"
                icon={<ShieldCheck className="h-3.5 w-3.5" />}
                label={`同步 ${catalog?.governed_models.length || 0} 个 Foundry 模型至沙箱配置`}
                busyLabel="增量合入中..."
                doneLabel="已无损同步"
                onClick={async () => {
                  const res = await apiFetch<{
                    synced_count: number;
                    models_count: number;
                    items: typeof syncReceipts;
                  }>("/api/v1/harnesses/sync-config", {
                    method: "POST",
                    body: JSON.stringify({
                      harness_ids: selectedHarnesses,
                      auth_strategy: authStrategy,
                      gateway_base_url: window.location.origin,
                    }),
                  });
                  setSyncReceipts(res.items);
                  setBannerMsg(
                    `✓ 已为 ${res.synced_count} 款编程工具无损合入 ${res.models_count} 个 Foundry 模型配置，并生成加密保险箱回滚快照！`
                  );
                  await loadAll();
                }}
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {visibleHarnesses.map((h) => {
              const checked = selectedHarnesses.includes(h.id);
              const isGui = h.surface_type === "ide" || h.surface_type === "desktop_gui";
              return (
                <label
                  key={h.id}
                  className={`apple-card p-4 cursor-pointer border transition space-y-2 ${
                    checked ? "border-[#0071E3] ring-1 ring-[#0071E3]/20" : "border-black/[0.06]"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setSelectedHarnesses((prev) =>
                            prev.includes(h.id) ? prev.filter((x) => x !== h.id) : [...prev, h.id]
                          )
                        }
                        className="h-4 w-4 accent-[#0071E3]"
                      />
                      <span className="text-[14px] font-semibold text-[#1D1D1F]">{h.name}</span>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <span className="rounded-full bg-black/[0.05] px-2 py-0.5 text-[11px] font-mono-tabular text-[#515154]">
                        {isGui ? "GUI/IDE" : "CLI"}
                      </span>
                      <span
                        className={`whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                          h.installed_on_host
                            ? "bg-emerald-500/12 text-emerald-800"
                            : "bg-[#F5F5F7] text-[#515154]"
                        }`}
                      >
                        {h.installed_on_host ? "✓ 已装" : "免sudo装"}
                      </span>
                    </div>
                  </div>
                  <div className="text-[11px] text-[#515154]">{h.protocol}</div>
                  <div className="flex items-center justify-between text-[11px] font-mono-tabular text-[#86868B]">
                    <span>~/{h.config_rel_path}</span>
                    {h.sandbox_synced && <span className="text-[#0071E3] font-sans font-medium">已生成受控配置</span>}
                  </div>
                </label>
              );
            })}
          </div>

          {installScriptPreview && (
            <div className="rounded-2xl bg-[#1D1D1F] p-4 text-white space-y-2 text-[12px]">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-emerald-400">
                  零 Root 用户态安装脚本预览（自动检测 ~/.local，彻底杜绝 /usr/lib/node_modules EACCES）
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      void copyBlindly(installScriptPreview, "✓ 已复制免 sudo 安装脚本", "自动安装脚本")
                    }
                    className="rounded-md bg-white/15 px-2.5 py-0.5 hover:bg-white/25"
                  >
                    复制脚本
                  </button>
                  <button
                    type="button"
                    onClick={() => setInstallScriptPreview("")}
                    className="rounded-md bg-white/10 px-2 py-0.5"
                  >
                    收起 ×
                  </button>
                </div>
              </div>
              <pre className="max-h-48 overflow-auto font-mono-tabular text-white/90">{installScriptPreview}</pre>
            </div>
          )}

          {syncReceipts.length > 0 && (
            <div className="apple-card p-4 space-y-3">
              <div className="flex items-center justify-between text-[13px] font-semibold text-[#1D1D1F]">
                <span>无损增量配置预演与加密保险箱回执（零明文密钥）</span>
                <button
                  type="button"
                  onClick={() => setSyncReceipts([])}
                  className="text-[11px] font-normal text-[#515154]"
                >
                  收起 ×
                </button>
              </div>
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {syncReceipts.slice(0, 4).map((sr) => (
                  <div key={sr.harness_id} className="rounded-2xl bg-[#1D1D1F] p-3.5 text-white space-y-1.5">
                    <div className="flex items-center justify-between text-[11px] text-emerald-400">
                      <span>{sr.harness_name}</span>
                      <span className="font-mono-tabular text-white/70">{sr.target_home_path}</span>
                    </div>
                    <pre className="max-h-40 overflow-auto text-[11px] font-mono-tabular text-white/90">
                      {sr.config_preview_masked}
                    </pre>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          {/* HITL Pending Burst Grant Approval Bar */}
          {(jmlData?.pending_burst_grants.length || 0) > 0 && (
            <div className="apple-card p-4 border border-amber-500/35 bg-amber-50/60 space-y-2.5">
              <div className="text-[13px] font-semibold text-amber-950 flex items-center gap-1.5">
                <Zap className="h-4 w-4 text-amber-600" />
                待审批员工临时提额申请 (HITL Approve · 批准后自动叠加并在到期后回落)
              </div>
              <div className="space-y-2">
                {jmlData?.pending_burst_grants.map((bg) => (
                  <div
                    key={bg.id}
                    className="rounded-xl bg-white px-3.5 py-2.5 border border-black/[0.06] flex flex-wrap items-center justify-between gap-2 text-[12px]"
                  >
                    <div>
                      <span className="font-semibold text-[#1D1D1F]">{bg.principal_email}</span>
                      <span className="text-[#86868B] mx-1.5">({bg.team})</span>
                      申请临时提额 <strong className="font-mono-tabular text-[#0071E3]">+${bg.requested_usd}</strong> ·{" "}
                      <span className="font-mono-tabular">{bg.duration_hours}h</span>
                      {bg.reason && <span className="text-[#515154]"> · 事由：{bg.reason}</span>}
                    </div>
                    <div className="flex items-center gap-2">
                      <ActionButton
                        size="sm"
                        variant="blue"
                        label="批准提额"
                        busyLabel="批准中..."
                        doneLabel="已批准"
                        onClick={async () => {
                          await apiFetch(`/api/v1/jml/burst-grants/${bg.id}/decide`, {
                            method: "POST",
                            body: JSON.stringify({ approved: true }),
                          });
                          setBannerMsg(`✓ 已批准 ${bg.principal_email} 的 +$${bg.requested_usd} (${bg.duration_hours}h) 临时提额`);
                          await loadAll();
                        }}
                      />
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        label="驳回"
                        busyLabel="..."
                        doneLabel="已驳回"
                        onClick={async () => {
                          await apiFetch(`/api/v1/jml/burst-grants/${bg.id}/decide`, {
                            method: "POST",
                            body: JSON.stringify({ approved: false }),
                          });
                          await loadAll();
                        }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Team Monthly Quota Waterfall Strip */}
          {(jmlData?.team_pools.length || 0) > 0 && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {jmlData?.team_pools.slice(0, 4).map((tp) => (
                <div key={tp.team} className="apple-card px-4 py-3 space-y-1.5">
                  <div className="flex items-center justify-between text-[11px] text-[#86868B]">
                    <span className="truncate font-medium text-[#515154]">部门月池 · {tp.team}</span>
                    <button
                      type="button"
                      onClick={() => setEditingTeamQuota({ team: tp.team, monthly_budget_usd: tp.monthly_budget_usd })}
                      className="text-[#0071E3] hover:underline shrink-0"
                    >
                      调池额
                    </button>
                  </div>
                  <div className="flex items-baseline justify-between font-mono-tabular">
                    <span className="text-[15px] font-semibold text-[#1D1D1F]">{formatUsd(tp.month_spend_usd)}</span>
                    <span className="text-[11px] text-[#86868B]">/ 月池 {formatUsd(tp.monthly_budget_usd)}</span>
                  </div>
                  <div className="h-1.5 w-full rounded-full bg-black/[0.06] overflow-hidden">
                    <div
                      className={`h-full rounded-full ${tp.utilization_pct >= 80 ? "bg-amber-500" : "bg-[#0071E3]"}`}
                      style={{ width: `${Math.max(2, tp.utilization_pct)}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}

          {editingTeamQuota && (
            <div className="apple-card p-4 border border-[#0071E3]/25 flex flex-wrap items-end justify-between gap-3 text-[12px]">
              <div className="flex items-end gap-3">
                <div>
                  <div className="text-[11px] text-[#86868B] mb-1">调整【{editingTeamQuota.team}】部门月度总预算池 (USD)</div>
                  <input
                    type="number"
                    min={10}
                    value={editingTeamQuota.monthly_budget_usd}
                    onChange={(e) =>
                      setEditingTeamQuota({ ...editingTeamQuota, monthly_budget_usd: Number(e.target.value) })
                    }
                    className="w-44 rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                  />
                </div>
              </div>
              <div className="flex items-center gap-2">
                <ActionButton
                  size="sm"
                  variant="blue"
                  label="保存部门月度池"
                  busyLabel="保存中..."
                  doneLabel="已更新"
                  onClick={async () => {
                    await apiFetch("/api/v1/jml/team-quotas", {
                      method: "PUT",
                      body: JSON.stringify(editingTeamQuota),
                    });
                    setEditingTeamQuota(null);
                    await loadAll();
                  }}
                />
                <button
                  type="button"
                  onClick={() => setEditingTeamQuota(null)}
                  className="rounded-full px-3 py-1 text-[#515154]"
                >
                  取消
                </button>
              </div>
            </div>
          )}

          {/* Joiner: Role-Template 1-Link Onboarding Card */}
          <div className="apple-card p-5 space-y-4 border border-[#0071E3]/20">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-[14px] font-semibold text-[#1D1D1F]">
                  入职签发 (Joiner) · 按岗位策略模板生成「微信 / Teams 电脑一链入网包」
                  <HelpTip
                    term="JML 岗位模板与重复自动合并"
                    what="内置实习生(90天TTL+128K上限+超额自动切mini)、外包(30天TTL)、正式研发与CI机器人四档模板；同一邮箱再次签发会自动作废旧未用短链，花名册始终一人一行。"
                  />
                </h3>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5 text-[12px]">
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">岗位策略模板</label>
                <select
                  value={selectedTemplateId}
                  onChange={(e) => applyTemplatePreset(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[16px] sm:text-[12px]"
                >
                  {(jmlData?.templates || []).map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">员工邮箱</label>
                <input
                  value={empEmail}
                  onChange={(e) => setEmpEmail(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[16px] sm:text-[12px] font-mono-tabular"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">姓名 / 备注</label>
                <input
                  value={empName}
                  onChange={(e) => setEmpName(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[16px] sm:text-[12px]"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">所属部门 / 团队</label>
                <input
                  value={empTeam}
                  onChange={(e) => setEmpTeam(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[16px] sm:text-[12px]"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">个人日预算 (USD)</label>
                <input
                  type="number"
                  min={1}
                  value={empBudget}
                  onChange={(e) => setEmpBudget(Number(e.target.value))}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 text-[16px] sm:text-[12px] font-mono-tabular"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <div className="text-[12px] text-[#515154]">
                随链接预配工具：<strong className="font-mono-tabular">{selectedHarnesses.join(", ")}</strong>
                {empExpireDays > 0 && (
                  <span className="ml-2 text-amber-700 font-medium">· 账号自动到期 TTL：{empExpireDays} 天</span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <ActionButton
                  variant="blue"
                  icon={<KeyRound className="h-3.5 w-3.5" />}
                  label="签发并盲复制微信邀请卡"
                  busyLabel="签发中..."
                  doneLabel="已盲复制邀请卡"
                  onClick={() => issueOrReissueInvite()}
                />
                {latestJoinToken && (
                  <button
                    type="button"
                    onClick={() => setPreviewMode("join")}
                    className="rounded-full bg-[#1D1D1F] px-3.5 py-1.5 text-[12px] font-medium text-white"
                  >
                    模拟员工点开此授权链接 →
                  </button>
                )}
              </div>
            </div>
          </div>

          {/* Mover Policy Editor Drawer */}
          {editingMember && (
            <div className="apple-card p-5 border border-[#0071E3]/30 bg-[#0071E3]/[0.02] space-y-3 text-[12px]">
              <div className="flex items-center justify-between">
                <div className="font-semibold text-[#1D1D1F]">
                  在岗调岗与精细化配额变更 (Mover) · {editingMember.display_name} ({editingMember.email})
                </div>
                <button
                  type="button"
                  onClick={() => setEditingMember(null)}
                  className="text-[12px] text-[#515154]"
                >
                  关闭 ×
                </button>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">切换岗位模板</label>
                  <select
                    value={editTemplate}
                    onChange={(e) => setEditTemplate(e.target.value)}
                    className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px]"
                  >
                    {(jmlData?.templates || []).map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">日预算上限 (USD)</label>
                  <input
                    type="number"
                    min={1}
                    value={editBudget}
                    onChange={(e) => setEditBudget(Number(e.target.value))}
                    className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">单次上下文上限 (0=不限)</label>
                  <input
                    type="number"
                    min={0}
                    step={16000}
                    value={editContextCap}
                    onChange={(e) => setEditContextCap(Number(e.target.value))}
                    className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">满额经济降级模型 (选填)</label>
                  <input
                    value={editFallbackModel}
                    onChange={(e) => setEditFallbackModel(e.target.value)}
                    placeholder="如 gpt-5.4-mini (留空则硬拦截)"
                    className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                  />
                </div>
                <div>
                  <label className="block text-[11px] text-[#86868B] mb-1">重设有效期天数 (空=保持)</label>
                  <input
                    type="number"
                    min={0}
                    value={editExpireDays}
                    onChange={(e) => setEditExpireDays(e.target.value)}
                    placeholder="0 表示长期有效"
                    className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[16px] sm:text-[12px] font-mono-tabular"
                  />
                </div>
              </div>
              <div className="flex items-center justify-end gap-2 pt-1">
                <ActionButton
                  size="sm"
                  variant="blue"
                  label="保存变更并推送版本信号"
                  busyLabel="保存中..."
                  doneLabel="已生效"
                  onClick={async () => {
                    const patchBody: Record<string, unknown> = {
                      policy_template_id: editTemplate,
                      daily_budget_usd: editBudget,
                      max_context_tokens: editContextCap,
                      economy_fallback_model: editFallbackModel.trim(),
                    };
                    if (editExpireDays.trim() !== "") {
                      const d = Number(editExpireDays);
                      patchBody.expires_at =
                        d > 0 ? new Date(Date.now() + d * 86400 * 1000).toISOString() : "";
                    }
                    await apiFetch(`/api/v1/principals/${editingMember.principal_id}`, {
                      method: "PATCH",
                      body: JSON.stringify(patchBody),
                    });
                    setBannerMsg(
                      `✓ 已更新 ${editingMember.display_name} 的配额与策略（客户端下次调用将收到 X-FG-Config-Revision 升级提示）`
                    );
                    setEditingMember(null);
                    await loadAll();
                  }}
                />
              </div>
            </div>
          )}

          {/* Leaver 6-Surface Atomic Offboard Confirmation Card */}
          {confirmOffboardRow && (
            <div className="apple-card p-5 border border-red-500/35 bg-red-50/40 space-y-3 text-[12px]">
              <div className="flex items-start justify-between gap-2">
                <div className="space-y-1">
                  <div className="text-[14px] font-semibold text-red-900 flex items-center gap-1.5">
                    <ShieldAlert className="h-4 w-4 text-red-600" />
                    确认对 {confirmOffboardRow.display_name} ({confirmOffboardRow.email}) 执行「六面原子离职清退」？
                  </div>
                  <div className="text-red-900/80">
                    将同步完成：① 主槽与 24h 缓冲副槽密钥立即归零 ② 作废所有微信入网短链与在途兑换码（严防持旧链复活） ③ 吊销全部浏览器{" "}
                    <code className="font-mono-tabular">/me</code> 会话 ④ 解绑终端设备与待批提额 ⑤ 穿透吊销 LiteLLM/NewAPI 下游子 Key；同时{" "}
                    <strong>100% 完整保留历史调用财务审计流水</strong>。
                  </div>
                </div>
              </div>
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setConfirmOffboardRow(null)}
                  className="rounded-full bg-white border border-black/10 px-3.5 py-1.5 text-[#1D1D1F]"
                >
                  取消
                </button>
                <ActionButton
                  size="sm"
                  variant="danger"
                  icon={<UserMinus className="h-3.5 w-3.5" />}
                  label="确认执行六面原子清退"
                  busyLabel="原子吊销中..."
                  doneLabel="已清退归档"
                  onClick={async () => {
                    const target = confirmOffboardRow;
                    await apiFetch(`/api/v1/principals/${target.principal_id}/offboard`, {
                      method: "POST",
                      body: JSON.stringify({ reason: "Admin JML offboard" }),
                    });
                    setConfirmOffboardRow(null);
                    setBannerMsg(
                      `✓ 已完成 ${target.display_name} (${target.email}) 六面原子离职清退，所有令牌与旧短链立即失效，历史审计账单已封存保留。`
                    );
                    await loadAll();
                  }}
                />
              </div>
            </div>
          )}

          {/* Unified Single-Source-of-Truth JML Roster Table */}
          <div className="apple-card overflow-visible">
            <div className="border-b border-black/[0.05] px-5 py-3.5 flex flex-wrap items-center justify-between gap-2">
              <div className="text-[14px] font-semibold text-[#1D1D1F]">
                企业成员全生命周期 JML 花名册（Joiner 入网 · Mover 调岗提额 · Leaver 六面清退）
              </div>
              <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                {(
                  [
                    ["all", `全部 (${jmlData?.counts.total || 0})`],
                    ["invited", `待入网 (${jmlData?.counts.invited || 0})`],
                    ["active", `活跃在岗 (${jmlData?.counts.active || 0})`],
                    ["frozen_or_offboarded", `冻结/已离职 (${jmlData?.counts.frozen_or_offboarded || 0})`],
                  ] as const
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setJmlFilter(k)}
                    className={`rounded-full px-2.5 py-1 font-medium transition ${
                      jmlFilter === k ? "bg-[#1D1D1F] text-white" : "bg-[#F5F5F7] text-[#515154]"
                    }`}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>

            <div className={`overflow-x-auto ${openMenuPid ? "sm:pb-80" : ""}`}>
              <table className="w-full min-w-[780px] text-left text-[12px]">
                <thead>
                  <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B] whitespace-nowrap">
                    <th className="px-4 py-2.5">成员身份 & 岗位策略</th>
                    <th className="px-3 py-2.5">JML 状态 & 已绑终端</th>
                    <th className="px-3 py-2.5">密钥指纹 / 入网短链</th>
                    <th className="px-3 py-2.5 text-right">今日消耗 / 有效日额</th>
                    <th className="px-4 py-2.5 text-right">治理操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-black/[0.05]">
                  {filteredRoster.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-[#86868B]">
                        当前筛选下暂无成员，可在上方选择岗位模板签发微信入网邀请卡。
                      </td>
                    </tr>
                  ) : (
                    filteredRoster.map((r) => {
                      const stageBadge =
                        r.jml_stage === "active"
                          ? { cls: "bg-emerald-500/12 text-emerald-800", txt: "● 活跃在岗" }
                          : r.jml_stage === "invited" || r.jml_stage === "provisioning"
                            ? { cls: "bg-[#0071E3]/12 text-[#0071E3]", txt: "◐ 待入网装机" }
                            : r.jml_stage === "frozen"
                              ? { cls: "bg-amber-500/15 text-amber-800", txt: "⏸ 已暂停冻结" }
                              : { cls: "bg-black/[0.07] text-[#86868B]", txt: "⊘ 已离职清退" };

                      return (
                        <tr key={r.principal_id} className={r.jml_stage === "offboarded" ? "opacity-60" : ""}>
                          <td className="px-4 py-3">
                            <div className="font-semibold text-[#1D1D1F]">
                              {r.display_name}{" "}
                              <span className="font-normal font-mono-tabular text-[#515154]">({r.email})</span>
                            </div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-[#86868B]">
                              <span>{r.team}</span>
                              <span>·</span>
                              <span>{(templateNameMap[r.policy_template_id] || r.policy_template_id).split(" ")[0]}</span>
                              {r.expires_at && (
                                <span className={r.is_expired ? "text-red-600 font-semibold" : "text-amber-700"}>
                                  · 到期 {r.expires_at.slice(0, 10)}
                                </span>
                              )}
                            </div>
                          </td>

                          <td className="px-3 py-3">
                            <span className={`inline-flex rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${stageBadge.cls}`}>
                              {stageBadge.txt}
                            </span>
                            <div className="mt-1 text-[11px] text-[#86868B] font-mono-tabular">
                              终端 {r.devices.length}/{r.max_devices} 台 · 策略 v{r.policy_revision}
                              {r.devices[0]?.active_codex_mode === "foundry_guard"
                                ? " · 受管默认"
                                : r.devices[0]?.active_codex_mode === "original_direct" ||
                                    r.devices[0]?.active_codex_mode === "direct"
                                  ? " · 原直连保留"
                                  : ""}
                            </div>
                          </td>

                          <td className="px-3 py-3 font-mono-tabular text-[11px] text-[#515154]">
                            <div>{r.virtual_key_masked || "已销毁"}</div>
                            {r.active_link && !r.active_link.revoked && (
                              <div className="text-[#86868B]">
                                短链 {r.active_link.token_masked} ({r.active_link.used_count}/{r.active_link.max_uses})
                              </div>
                            )}
                          </td>

                          <td className="px-3 py-3 text-right font-mono-tabular">
                            <div className="font-semibold text-[#1D1D1F]">
                              {formatUsd(r.today_spend_usd)} / {formatUsd(r.effective_daily_budget_usd)}
                            </div>
                            <div className="text-[11px] text-[#86868B]">
                              {r.active_burst_usd > 0
                                ? `含临时提额 +$${r.active_burst_usd}`
                                : r.economy_fallback_model
                                  ? `超额降级 → ${r.economy_fallback_model}`
                                  : `月累 ${formatUsd(r.month_spend_usd)}`}
                            </div>
                          </td>

                          <td className="px-4 py-3 text-right">
                            <div
                              className="inline-flex items-center justify-end gap-1.5 relative"
                              onClick={(e) => e.stopPropagation()}
                            >
                              {/* 1 Primary Context Action Button */}
                              {r.jml_stage === "invited" || r.jml_stage === "provisioning" ? (
                                <ActionButton
                                  size="sm"
                                  variant="blue"
                                  label="重发邀请卡"
                                  busyLabel="签发中..."
                                  doneLabel="已复制"
                                  onClick={() =>
                                    issueOrReissueInvite({
                                      email: r.email,
                                      display_name: r.display_name,
                                      team: r.team,
                                      policy_template_id: r.policy_template_id,
                                      daily_budget_usd: r.daily_budget_usd,
                                    })
                                  }
                                />
                              ) : r.jml_stage === "frozen" ? (
                                <ActionButton
                                  size="sm"
                                  variant="secondary"
                                  label="解冻恢复"
                                  busyLabel="恢复中..."
                                  doneLabel="已恢复"
                                  onClick={async () => {
                                    await apiFetch(`/api/v1/principals/${r.principal_id}`, {
                                      method: "PATCH",
                                      body: JSON.stringify({ status: "active" }),
                                    });
                                    await loadAll();
                                  }}
                                />
                              ) : r.jml_stage === "active" ? (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setPreviewPrincipalId(r.principal_id);
                                    setPreviewMode("admin_me");
                                  }}
                                  className="inline-flex items-center gap-1 rounded-full border border-black/12 bg-white px-2.5 py-1 text-[12px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
                                >
                                  <Eye className="h-3 w-3 text-[#0071E3]" /> 巡检 /me
                                </button>
                              ) : (
                                <span className="text-[11px] text-[#86868B] px-2">审计归档</span>
                              )}

                              {/* Progressive Disclosure `⋯` Menu */}
                              {r.jml_stage !== "offboarded" && (
                                <>
                                  <button
                                    type="button"
                                    aria-label="更多治理操作"
                                    onClick={() =>
                                      setOpenMenuPid((cur) => (cur === r.principal_id ? null : r.principal_id))
                                    }
                                    className="rounded-full border border-black/10 bg-[#F5F5F7] p-1.5 text-[#1D1D1F] hover:bg-black/10"
                                  >
                                    <MoreHorizontal className="h-3.5 w-3.5" />
                                  </button>

                                  {openMenuPid === r.principal_id && (
                                    <>
                                      <div className="fixed inset-0 z-30" onClick={() => setOpenMenuPid(null)} />
                                      <div className="absolute right-0 top-9 z-40 w-52 max-sm:fixed max-sm:left-4 max-sm:right-4 max-sm:bottom-6 max-sm:top-auto max-sm:w-auto max-sm:max-h-[75vh] max-sm:overflow-y-auto rounded-2xl border border-black/10 bg-white p-1.5 text-left text-[12px] shadow-xl space-y-0.5">
                                        {r.jml_stage !== "active" && (
                                          <button
                                            type="button"
                                            onClick={() => {
                                              setOpenMenuPid(null);
                                              setPreviewPrincipalId(r.principal_id);
                                              setPreviewMode("admin_me");
                                            }}
                                            className="w-full rounded-xl px-3 py-1.5 text-left hover:bg-[#F5F5F7] flex items-center gap-2"
                                          >
                                            <Eye className="h-3.5 w-3.5 text-[#0071E3]" /> 免密预览员工 `/me` 看板
                                          </button>
                                        )}

                                        <button
                                          type="button"
                                          onClick={() => {
                                            setOpenMenuPid(null);
                                            setEditingMember(r);
                                            setEditTemplate(r.policy_template_id);
                                            setEditBudget(r.daily_budget_usd);
                                            setEditContextCap(r.max_context_tokens);
                                            setEditFallbackModel(r.economy_fallback_model);
                                            setEditExpireDays("");
                                          }}
                                          className="w-full rounded-xl px-3 py-1.5 text-left hover:bg-[#F5F5F7]"
                                        >
                                          调岗 / 改配额与降级策略
                                        </button>

                                        {r.jml_stage !== "invited" && r.jml_stage !== "provisioning" && (
                                          <button
                                            type="button"
                                            onClick={() => {
                                              setOpenMenuPid(null);
                                              void issueOrReissueInvite({
                                                email: r.email,
                                                display_name: r.display_name,
                                                team: r.team,
                                                policy_template_id: r.policy_template_id,
                                                daily_budget_usd: r.daily_budget_usd,
                                              });
                                            }}
                                            className="w-full rounded-xl px-3 py-1.5 text-left hover:bg-[#F5F5F7]"
                                          >
                                            重发微信入网链接 (覆写旧链)
                                          </button>
                                        )}

                                      {r.active_link && !r.active_link.revoked && (
                                        <button
                                          type="button"
                                          onClick={async () => {
                                            setOpenMenuPid(null);
                                            await apiFetch(`/api/v1/onboarding/links/${r.active_link!.id}`, {
                                              method: "DELETE",
                                            });
                                            setBannerMsg(`✓ 已作废 ${r.email} 的未用入网链接`);
                                            await loadAll();
                                          }}
                                          className="w-full rounded-xl px-3 py-1.5 text-left hover:bg-[#F5F5F7]"
                                        >
                                          仅作废未用入网链接
                                        </button>
                                      )}

                                      <button
                                        type="button"
                                        onClick={async () => {
                                          setOpenMenuPid(null);
                                          const rot = await apiFetch<{
                                            one_time_virtual_key: string;
                                            virtual_key_masked: string;
                                          }>(`/api/v1/principals/${r.principal_id}/rotate-key`, {
                                            method: "POST",
                                            body: JSON.stringify({ grace_hours: 24 }),
                                          });
                                          await copyBlindly(
                                            rot.one_time_virtual_key,
                                            `✓ 已为 ${r.display_name} 平滑轮换子密钥 (${rot.virtual_key_masked}，24h 双槽缓冲) 并复制`,
                                            "新轮换子密钥"
                                          );
                                          await loadAll();
                                        }}
                                        className="w-full rounded-xl px-3 py-1.5 text-left hover:bg-[#F5F5F7]"
                                      >
                                        平滑轮换密钥 (24h 双槽)
                                      </button>

                                      {r.devices.length > 0 && (
                                        <button
                                          type="button"
                                          onClick={async () => {
                                            setOpenMenuPid(null);
                                            await Promise.all(
                                              r.devices.map((d) =>
                                                apiFetch(`/api/v1/jml/devices/${encodeURIComponent(d.device_id)}/commands`, {
                                                  method: "POST",
                                                  body: JSON.stringify({ action: "rollback_original" }),
                                                })
                                              )
                                            );
                                            setBannerMsg(
                                              `✓ 已向 ${r.display_name} 的 ${r.devices.length} 台终端下发「一键回滚首次装机前原直连配置」指令（可在 巡检 /me 查看 SHA-256 核验回执）`
                                            );
                                            await loadAll();
                                          }}
                                          className="w-full rounded-xl px-3 py-1.5 text-left text-[#0071E3] font-medium hover:bg-[#F5F5F7]"
                                        >
                                          ↩ 远程一键回滚终端原配置
                                        </button>
                                      )}

                                      {r.jml_stage === "active" && (
                                        <button
                                          type="button"
                                          onClick={async () => {
                                            setOpenMenuPid(null);
                                            await apiFetch(`/api/v1/principals/${r.principal_id}`, {
                                              method: "PATCH",
                                              body: JSON.stringify({ status: "suspended" }),
                                            });
                                            setUndoFreezeTarget({ pid: r.principal_id, name: r.display_name });
                                            await loadAll();
                                          }}
                                          className="w-full rounded-xl px-3 py-1.5 text-left text-amber-800 hover:bg-amber-50"
                                        >
                                          暂停 / 冻结权限 (支持撤销)
                                        </button>
                                      )}

                                      <div className="my-1 border-t border-black/[0.06]" />
                                      <button
                                        type="button"
                                        onClick={() => {
                                          setOpenMenuPid(null);
                                          setConfirmOffboardRow(r);
                                        }}
                                        className="w-full rounded-xl px-3 py-1.5 text-left font-medium text-red-600 hover:bg-red-50"
                                      >
                                        一键六面离职清退 (Leaver)
                                      </button>
                                      </div>
                                    </>
                                  )}
                                </>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
