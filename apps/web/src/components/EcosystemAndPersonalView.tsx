import React, { useCallback, useEffect, useState } from "react";
import {
  Check,
  Copy,
  KeyRound,
  Link2,
  RefreshCw,
  RotateCw,
  ShieldCheck,
  Sparkles,
  Terminal,
  UserCheck,
  Wrench,
} from "lucide-react";
import { API_BASE, copyTextSafely, formatNumber, formatUsd } from "../lib/api";
import { apiFetch } from "../lib/api";
import { ActionButton, HelpTip, MaskedSecretInput, ModuleGuideBanner } from "./ActionPrimitives";

interface HarnessItem {
  id: string;
  name: string;
  region_group: "global" | "domestic_cn";
  adapter_family: string;
  protocol: string;
  config_rel_path: string;
  installed_on_host: boolean;
  detected_path: string;
  sandbox_synced: boolean;
  models_ready_count: number;
}

interface OnboardingLinkItem {
  id: string;
  email: string;
  display_name: string;
  team: string;
  token_masked: string;
  daily_budget_usd: number;
  recommended_harnesses: string[];
  used_count: number;
  max_uses: number;
  expires_at: string;
  created_at: string;
}

interface MeDashboardData {
  who: {
    email: string;
    display_name: string;
    team: string;
    virtual_key_masked: string;
    auth_mode: string;
    rpm_limit: number;
    tpm_limit: number;
    daily_budget_usd: number;
    today_spend_usd: number;
    daily_remaining_usd: number;
    monthly_budget_usd: number;
    allowed_models: string[];
  };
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
    let detail = `HTTP ${resp.status}`;
    try {
      const jb = (await resp.json()) as { detail?: string };
      if (jb.detail) detail = jb.detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export const EmployeeSelfServicePortal: React.FC<{
  initialJoinToken?: string;
  embeddedPreviewToken?: string;
  onClosePreview?: () => void;
}> = ({ initialJoinToken = "", embeddedPreviewToken = "", onClosePreview }) => {
  const [joinToken] = useState(initialJoinToken);
  const [meToken, setMeToken] = useState<string>(() => embeddedPreviewToken || "");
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
  const [redeemResult, setRedeemResult] = useState<{
    virtual_key_masked: string;
    bootstrap_command_macos_linux: string;
    bootstrap_command_windows_ps1: string;
  } | null>(null);
  const [meData, setMeData] = useState<MeDashboardData | null>(null);
  const [meTab, setMeTab] = useState<"5w1h" | "doctor">("5w1h");
  const [checkupModel, setCheckupModel] = useState("gpt-5.4");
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

  useEffect(() => {
    if (embeddedPreviewToken) setMeToken(embeddedPreviewToken);
  }, [embeddedPreviewToken]);

  useEffect(() => {
    if (!joinToken) return;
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
  }, [joinToken]);

  const loadMeDashboard = useCallback(async (tok: string) => {
    if (!tok) return;
    try {
      setErrMsg(null);
      const res = await meFetch<MeDashboardData>("/api/v1/me/dashboard", tok);
      setMeData(res);
      if (res.who.allowed_models.length > 0) {
        setCheckupModel(res.who.allowed_models[0]);
      }
    } catch (e) {
      setMeData(null);
      setMeToken("");
      setErrMsg((e as Error).message);
    }
  }, []);

  useEffect(() => {
    if (meToken) {
      void loadMeDashboard(meToken);
    }
  }, [loadMeDashboard, meToken]);

  const copyBlindly = async (raw: string, okMsg: string, label: string) => {
    if (await copyTextSafely(raw)) {
      setPendingSyncCopy(null);
      setNotice(okMsg);
    } else {
      setPendingSyncCopy({ label, text: raw });
      setNotice("浏览器限制异步剪贴板写入，请点击下方黑色按钮一键确认复制。");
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
      const jb = (await resp.json().catch(() => ({}))) as { detail?: string };
      throw new Error(jb.detail || `激活失败 (HTTP ${resp.status})`);
    }
    const body = (await resp.json()) as {
      virtual_key_masked: string;
      me_session_token_once: string;
      bootstrap_command_macos_linux: string;
      bootstrap_command_windows_ps1: string;
    };
    setRedeemResult({
      virtual_key_masked: body.virtual_key_masked,
      bootstrap_command_macos_linux: body.bootstrap_command_macos_linux,
      bootstrap_command_windows_ps1: body.bootstrap_command_windows_ps1,
    });
    setMeToken(body.me_session_token_once);
    setNotice(`✓ 已激活专属免密模型池（子密钥 ${body.virtual_key_masked}），下方可复制终端一键安装配置命令！`);
  };

  const runSecurityCheckup = async (useLlm: boolean) => {
    if (!meToken) return;
    const res = await meFetch<NonNullable<typeof checkupResult>>("/api/v1/me/security-checkup", meToken, {
      method: "POST",
      body: JSON.stringify({ use_llm: useLlm, authorized_model: checkupModel }),
    });
    setCheckupResult(res);
    if (useLlm) {
      await loadMeDashboard(meToken);
    }
  };

  return (
    <div className={onClosePreview ? "space-y-4" : "min-h-screen bg-[#F5F5F7] p-4 sm:p-6"}>
      <div className="mx-auto max-w-5xl space-y-4">
        <div className="apple-card px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#1D1D1F] text-white">
              <UserCheck className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[14px] font-semibold text-[#1D1D1F]">
                Foundry Guard · 个人 AI 编程一站式入网与 5W1H 自助工作台
              </div>
              <div className="text-[11px] text-[#86868B]">
                严格租户隔离：仅展示您本人的模型调用 5W1H 与脱敏安全体检，零代码上传、零明文密钥落盘
              </div>
            </div>
          </div>
          {onClosePreview && (
            <button
              type="button"
              onClick={onClosePreview}
              className="rounded-full bg-[#F5F5F7] px-3 py-1 text-[12px] font-medium text-[#1D1D1F] hover:bg-black/10"
            >
              返回管理员控制台 ×
            </button>
          )}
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
        {joinManifest && !redeemResult && (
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
              <div className="text-[11.5px] font-medium text-[#515154] mb-1.5">
                勾选需要在本机自动检测安装并同步 Foundry 模型清单的工具：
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
                <span>我已知悉上述授权范围，同意在本机配置企业免密 Foundry 模型池</span>
              </label>
              <ActionButton
                variant="blue"
                disabled={!consentChecked || selectedJoinHarnesses.length === 0}
                label="同意授权并生成本机一站式安装命令"
                busyLabel="签发专属凭证中..."
                doneLabel="已激活"
                onClick={redeemJoinNow}
              />
            </div>
          </div>
        )}

        {/* One-Time Bootstrap Script Card after Consent Approval (Zero Raw Key Rendered!) */}
        {redeemResult && (
          <div className="apple-card p-4 border border-emerald-500/25 bg-emerald-50/45 space-y-2.5 text-[12px]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-emerald-950">
                ✓ 专属子密钥 ({redeemResult.virtual_key_masked}) 已签发！复制下方单行命令到电脑终端执行即可自动装工具 + 同步全量模型（一次性 15 分钟有效）：
              </span>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() =>
                    void copyBlindly(
                      redeemResult.bootstrap_command_macos_linux,
                      "✓ 已复制 macOS / Linux 一站式安装配置命令（一次性兑换码未上屏）",
                      "macOS/Linux 安装命令"
                    )
                  }
                  className="inline-flex items-center gap-1.5 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11.5px] font-medium text-white"
                >
                  <Terminal className="h-3.5 w-3.5" /> 盲复制 macOS / Linux 命令
                </button>
                <button
                  type="button"
                  onClick={() =>
                    void copyBlindly(
                      redeemResult.bootstrap_command_windows_ps1,
                      "✓ 已复制 Windows PowerShell 一站式命令",
                      "Windows 命令"
                    )
                  }
                  className="inline-flex items-center gap-1.5 rounded-full border border-black/15 bg-white px-3 py-1 text-[11.5px] font-medium text-[#1D1D1F]"
                >
                  <Copy className="h-3.5 w-3.5" /> 复制 Windows 命令
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Login with personal fg-vk-* if opened directly via ?portal=me (stays mounted on invalid key so user can retry!) */}
        {!meData && !joinManifest && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (manualKeyInput.trim()) setMeToken(manualKeyInput.trim());
            }}
            className="apple-card p-6 max-w-md mx-auto space-y-3"
          >
            <div className="text-[14px] font-semibold text-[#1D1D1F]">输入您的个人受控子密钥 (`fg-vk-...`) 查看个人 5W1H 看板</div>
            <MaskedSecretInput
              value={manualKeyInput}
              onChange={setManualKeyInput}
              placeholder="fg-vk-..."
              ariaLabel="个人受控子密钥"
              className="rounded-xl border border-black/15 bg-[#F5F5F7] px-3 py-2 text-[12.5px]"
            />
            <button
              type="submit"
              disabled={!manualKeyInput.trim()}
              className="w-full rounded-full bg-[#1D1D1F] py-2 text-[12.5px] font-medium text-white disabled:opacity-40"
            >
              进入我的 5W1H 工作台
            </button>
          </form>
        )}

        {/* 2. Personal 5W1H Self-Service Dashboard + Consent-Gated AI Endpoint Doctor */}
        {meData && (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="apple-card p-4">
                <div className="text-[11px] text-[#86868B]">Who · 我的身份与今日剩余额度</div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(meData.who.daily_remaining_usd)}</span>
                  <span className="text-[11px] text-[#515154]">/ 日限 {formatUsd(meData.who.daily_budget_usd)}</span>
                </div>
                <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-[#515154]">
                  <span className="truncate">{meData.who.virtual_key_masked}</span>
                  <ActionButton
                    size="sm"
                    variant="secondary"
                    icon={<RotateCw className="h-3 w-3" />}
                    label="自助轮换"
                    busyLabel="轮换中..."
                    doneLabel="已轮换"
                    onClick={async () => {
                      try {
                        const rot = await meFetch<{ virtual_key_once: string; virtual_key_masked: string }>(
                          "/api/v1/me/rotate-key",
                          meToken,
                          { method: "POST" }
                        );
                        setMeToken(rot.virtual_key_once);
                        await copyBlindly(
                          rot.virtual_key_once,
                          `✓ 已自助平滑轮换新密钥 (${rot.virtual_key_masked}) 并写入剪贴板（旧密钥保留 24h 缓冲）`,
                          "新轮换子密钥"
                        );
                      } catch (e) {
                        setErrMsg((e as Error).message);
                      }
                    }}
                  />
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
                <div className="text-[11px] text-[#86868B]">How Much · 7天折算消耗与缓存节省</div>
                <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
                  <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(meData.how_much_and_many.total_cost_usd)}</span>
                  <span className="text-[11px] text-emerald-700">省 {formatUsd(meData.how_much_and_many.cache_savings_usd)}</span>
                </div>
                <div className="mt-1 text-[11px] text-[#515154]">速率上限：{meData.who.rpm_limit} RPM / {formatNumber(meData.who.tpm_limit)} TPM</div>
              </div>

              <div className="apple-card p-4">
                <div className="text-[11px] text-[#86868B]">Where · 常用编程工具分布</div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {meData.where_tools.length > 0 ? (
                    meData.where_tools.slice(0, 3).map((t) => (
                      <span key={t.tool} className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular text-[#1D1D1F]">
                        {t.tool} ({t.calls})
                      </span>
                    ))
                  ) : (
                    <span className="text-[11.5px] text-[#86868B]">待首次发起模型调用</span>
                  )}
                </div>
                <div className="mt-1.5 text-[11px] text-[#515154]">可用模型：{meData.who.allowed_models.length} 个</div>
              </div>
            </div>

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
                  个人电脑 AI 安全体检 (授权式)
                </button>
              </div>
              <ActionButton
                size="sm"
                variant="secondary"
                icon={<RefreshCw className="h-3 w-3" />}
                label="刷新我的账单"
                busyLabel="同步中..."
                doneLabel="已刷新"
                onClick={() => loadMeDashboard(meToken)}
              />
            </div>

            {meTab === "5w1h" ? (
              <div className="apple-card overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-[12px]">
                    <thead>
                      <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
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
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <h3 className="text-[14px] font-semibold text-[#1D1D1F]">
                      两段式个人电脑 AI 安全体检（本地 $0 脱敏初筛 → 显式授权大模型处方）
                    </h3>
                    <p className="text-[11.5px] text-[#515154]">
                      第一步仅在本地内存扫描硬编码密钥权限与局域网裸奔端口并自动掩码；只有您点击右侧蓝色授权按钮后，才会将纯脱敏摘要发送给指定模型生成修复方案。
                    </p>
                  </div>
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
                      className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[11.5px] font-mono-tabular"
                    >
                      {meData.who.allowed_models.map((m) => (
                        <option key={m} value={m}>
                          授权模型: {m}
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
                              本次诊断消耗 {formatUsd(checkupResult.estimated_llm_cost_usd)}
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

export const EcosystemHarnessesHubView: React.FC = () => {
  const [subTab, setSubTab] = useState<"harnesses" | "onboarding">("harnesses");
  const [regionFilter, setRegionFilter] = useState<"all" | "global" | "domestic_cn">("all");
  const [catalog, setCatalog] = useState<{
    items: HarnessItem[];
    governed_models: Array<{ deployment_name: string; region: string }>;
    counts: { total: number; installed: number; global: number; domestic_cn: number };
  } | null>(null);
  const [selectedHarnesses, setSelectedHarnesses] = useState<string[]>(["codex", "claude-code", "opencode", "doubao-trae"]);
  const [authStrategy, setAuthStrategy] = useState<"fg_bridge_subkey" | "entra_dynamic_helper" | "key_vault_rotated">("fg_bridge_subkey");
  const [syncReceipts, setSyncReceipts] = useState<
    Array<{ harness_id: string; harness_name: string; target_home_path: string; config_preview_masked: string }>
  >([]);
  const [installScriptPreview, setInstallScriptPreview] = useState<string>("");

  // Onboarding Link Form
  const [empEmail, setEmpEmail] = useState("dev.alice@contoso.com");
  const [empName, setEmpName] = useState("Alice Chen");
  const [empTeam, setEmpTeam] = useState("AI Product Team");
  const [empBudget, setEmpBudget] = useState(15);
  const [links, setLinks] = useState<OnboardingLinkItem[]>([]);
  const [latestJoinToken, setLatestJoinToken] = useState<string>("");
  const [previewMode, setPreviewMode] = useState<"none" | "me" | "join">("none");
  const [bannerMsg, setBannerMsg] = useState<string | null>(null);
  const [pendingSyncCopy, setPendingSyncCopy] = useState<{ label: string; text: string } | null>(null);

  const loadAll = useCallback(async () => {
    const [cat, lnk] = await Promise.all([
      apiFetch<NonNullable<typeof catalog>>("/api/v1/harnesses/catalog"),
      apiFetch<{ items: OnboardingLinkItem[] }>("/api/v1/onboarding/links"),
    ]);
    setCatalog(cat);
    setLinks(lnk.items);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const copyBlindly = async (raw: string, okMsg: string, label: string) => {
    if (await copyTextSafely(raw)) {
      setPendingSyncCopy(null);
      setBannerMsg(okMsg);
    } else {
      setPendingSyncCopy({ label, text: raw });
      setBannerMsg("当前 HTTP 环境需二次点击确认写入系统剪贴板：");
    }
  };

  if (previewMode !== "none") {
    return (
      <EmployeeSelfServicePortal
        initialJoinToken={previewMode === "join" ? latestJoinToken : ""}
        onClosePreview={() => setPreviewMode("none")}
      />
    );
  }

  const visibleHarnesses = (catalog?.items || []).filter(
    (h) => regionFilter === "all" || h.region_group === regionFilter
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <ModuleGuideBanner
            storageKey="ecosystem_harnesses_v6"
            title="全生态 AI 编程工具 & 微信一链入网中心"
            summary="统一纳管 Codex / Claude Code / Cursor 及豆包 Trae / 通义灵码 / 智谱 / 混元等 10+ 工具，支持微信分享链接一站式授权装机与员工 /me 个人 5W1H 看板"
            steps={[
              { label: "① 存在即跳过，缺失按需装", detail: "自动嗅探本机已安装的 CLI 与 IDE；新模型部署后无损增量合入配置并加密快照备份。" },
              { label: "② 微信/链接一键授权入网", detail: "生成带 HMAC 签名与有效期的专属链接，员工点开确认授权即可完成工具安装、免密配模与个人看板激活。" },
              { label: "③ 员工个人 5W1H 与安全体检", detail: "每位开发者拥有独立隔离的 /me 页面查看个人调用明细并授权大模型做本机脱敏体检。" },
            ]}
          />

          <div className="inline-flex flex-wrap rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
            <button
              type="button"
              onClick={() => setSubTab("harnesses")}
              className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 font-medium transition ${
                subTab === "harnesses" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Wrench className="h-3.5 w-3.5 shrink-0" /> 国内外 10+ 编程工具配模 ({catalog?.counts.total || 10})
            </button>
            <button
              type="button"
              onClick={() => setSubTab("onboarding")}
              className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 font-medium transition ${
                subTab === "onboarding" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
              }`}
            >
              <Link2 className="h-3.5 w-3.5 shrink-0" /> 微信/链接一链入网 & `/me` 看板 ({links.length})
            </button>
          </div>
        </div>

        <button
          type="button"
          onClick={() => setPreviewMode("me")}
          className="inline-flex items-center gap-1.5 rounded-full border border-[#0071E3]/30 bg-white px-3.5 py-1.5 text-[12px] font-medium text-[#0071E3] hover:bg-[#0071E3]/10"
        >
          <UserCheck className="h-3.5 w-3.5 shrink-0" /> 预览员工个人 `/me` 5W1H 看板
        </button>
      </div>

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
                  ["all", `全部工具 (${catalog?.counts.total || 10})`],
                  ["global", `国际编程生态 (${catalog?.counts.global || 6})`],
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
                className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1.5 text-[11.5px]"
              >
                <option value="fg_bridge_subkey">安全模式：受控网关免密子密钥 (推荐 · 支持轮换)</option>
                <option value="entra_dynamic_helper">安全模式：Entra RBAC 动态 apiKeyHelper 脚本</option>
                <option value="key_vault_rotated">安全模式：Azure Key Vault 双槽自动轮换桥接</option>
              </select>

              <ActionButton
                size="sm"
                variant="secondary"
                icon={<Terminal className="h-3.5 w-3.5" />}
                label="生成缺失工具自动安装脚本"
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
                      <span className="text-[13.5px] font-semibold text-[#1D1D1F]">{h.name}</span>
                    </div>
                    <span
                      className={`shrink-0 whitespace-nowrap rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        h.installed_on_host
                          ? "bg-emerald-500/12 text-emerald-800"
                          : "bg-[#F5F5F7] text-[#515154]"
                      }`}
                    >
                      {h.installed_on_host ? "✓ 本机已装" : "可按需自动装"}
                    </span>
                  </div>
                  <div className="text-[11px] text-[#515154]">{h.protocol}</div>
                  <div className="flex items-center justify-between text-[10.5px] font-mono-tabular text-[#86868B]">
                    <span>~/{h.config_rel_path}</span>
                    {h.sandbox_synced && <span className="text-[#0071E3] font-sans font-medium">已生成受控配置</span>}
                  </div>
                </label>
              );
            })}
          </div>

          {installScriptPreview && (
            <div className="rounded-2xl bg-[#1D1D1F] p-4 text-white space-y-2 text-[11.5px]">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-emerald-400">幂等自动安装脚本预览（已存在环境自动跳过，不重复安装）</span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      void copyBlindly(installScriptPreview, "✓ 已复制幂等安装脚本", "自动安装脚本")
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
              <div className="flex items-center justify-between text-[12.5px] font-semibold text-[#1D1D1F]">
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
                    <pre className="max-h-40 overflow-auto text-[10.5px] font-mono-tabular text-white/90">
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
          <div className="apple-card p-5 space-y-4 border border-[#0071E3]/20">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-[14px] font-semibold text-[#1D1D1F]">
                  签发「微信 / Teams 电脑一链授权包」
                  <HelpTip
                    term="为什么电脑使用推荐签名短链？"
                    what="管理员发一条链接到微信或 Teams，员工在电脑点开后先看清授权清单并点同意，即可一键完成缺失编程工具安装、Foundry 免密模型同步，并立即开启个人 /me 5W1H 看板。"
                  />
                </h3>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 text-[12px]">
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">员工邮箱</label>
                <input
                  value={empEmail}
                  onChange={(e) => setEmpEmail(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 font-mono-tabular"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">姓名 / 备注</label>
                <input
                  value={empName}
                  onChange={(e) => setEmpName(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">所属团队</label>
                <input
                  value={empTeam}
                  onChange={(e) => setEmpTeam(e.target.value)}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">个人日预算上限 (USD)</label>
                <input
                  type="number"
                  min={1}
                  value={empBudget}
                  onChange={(e) => setEmpBudget(Number(e.target.value))}
                  className="w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-3 py-2 font-mono-tabular"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <div className="text-[11.5px] text-[#515154]">
                默认随链接推荐安装工具：<strong className="font-mono-tabular">{selectedHarnesses.join(", ")}</strong>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <ActionButton
                  variant="blue"
                  icon={<KeyRound className="h-3.5 w-3.5" />}
                  label="生成并盲复制微信分享邀请卡"
                  busyLabel="签发 HMAC 链接中..."
                  doneLabel="已盲复制邀请卡"
                  onClick={async () => {
                    const created = await apiFetch<{
                      token_once: string;
                      token_masked: string;
                      join_url_once: string;
                      wechat_share_text_once: string;
                    }>("/api/v1/onboarding/links", {
                      method: "POST",
                      body: JSON.stringify({
                        email: empEmail,
                        display_name: empName,
                        team: empTeam,
                        daily_budget_usd: empBudget,
                        recommended_harnesses: selectedHarnesses,
                        public_base_url: window.location.origin,
                      }),
                    });
                    setLatestJoinToken(created.token_once);
                    await copyBlindly(
                      created.wechat_share_text_once,
                      `✓ 已签发授权短链 (${created.token_masked}) 并将微信分享文案写入剪贴板！可点右侧「模拟员工点开此链接」实测全流程。`,
                      "微信分享邀请卡"
                    );
                    await loadAll();
                  }}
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

          <div className="apple-card overflow-hidden">
            <div className="border-b border-black/[0.05] px-5 py-3 text-[13.5px] font-semibold text-[#1D1D1F]">
              已签发入网授权链接台账（数据库仅存 SHA-256 哈希，零明文令牌留存）
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[12px]">
                <thead>
                  <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                    <th className="px-4 py-2.5">目标成员 & 团队</th>
                    <th className="px-3 py-2.5">签名令牌指纹</th>
                    <th className="px-3 py-2.5">预配工具包</th>
                    <th className="px-3 py-2.5 text-right">日预算</th>
                    <th className="px-4 py-2.5 text-right">激活次数 / 过期时间</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-black/[0.05]">
                  {links.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-[#86868B]">
                        尚未签发员工入网链接，点击上方「生成并盲复制微信分享邀请卡」即可体验一站式入网闭环。
                      </td>
                    </tr>
                  ) : (
                    links.map((lk) => (
                      <tr key={lk.id}>
                        <td className="px-4 py-2.5">
                          <div className="font-semibold text-[#1D1D1F]">
                            {lk.display_name} ({lk.email})
                          </div>
                          <div className="text-[11px] text-[#86868B]">{lk.team}</div>
                        </td>
                        <td className="px-3 py-2.5 font-mono-tabular text-[#515154]">{lk.token_masked}</td>
                        <td className="px-3 py-2.5 font-mono-tabular text-[11px]">
                          {lk.recommended_harnesses.join(", ")}
                        </td>
                        <td className="px-3 py-2.5 text-right font-mono-tabular">{formatUsd(lk.daily_budget_usd)}</td>
                        <td className="px-4 py-2.5 text-right font-mono-tabular text-[11px]">
                          <div>
                            {lk.used_count} / {lk.max_uses} 次
                          </div>
                          <div className="text-[#86868B]">{lk.expires_at.slice(0, 16).replace("T", " ")}</div>
                        </td>
                      </tr>
                    ))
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
