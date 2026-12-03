import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Bot,
  Flame,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Unlock,
} from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import { ActionButton, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";

interface SentinelOverview {
  policy: {
    daily_ai_budget_usd: number;
    auto_tarpit_on_canary: boolean;
    tarpit_chunk_delay_ms: number;
  };
  finops_guard: {
    today_ai_spend_usd: number;
    daily_ai_budget_usd: number;
    remaining_budget_usd: number;
    denial_of_wallet_protected: boolean;
  };
  kpis: {
    total_security_events: number;
    canary_honeypot_hits: number;
    active_tarpits: number;
    active_blocks: number;
    attacker_requests_trapped: number;
    foundry_tokens_saved_est: number;
  };
  canary_endpoints: string[];
  events: Array<{
    id: string;
    timestamp: string;
    layer: string;
    event_type: string;
    severity: string;
    source_ip: string;
    principal_email: string;
    endpoint: string;
    detail: string;
    countermeasure: string;
    status: string;
  }>;
  countermeasures: Array<{
    target_key: string;
    target_type: "ip" | "principal";
    target_value: string;
    mode: "tarpit_deception" | "block_403";
    reason: string;
    hits_trapped: number;
    tokens_saved_est: number;
    created_at: string;
    expires_at: string;
  }>;
  recent_platform_traces: Array<{
    trace_id: string;
    endpoint: string;
    method: string;
    status_code: number;
    latency_ms: number;
    timestamp: string;
  }>;
}

interface L2Verdict {
  source_ip: string;
  threat_level: string;
  is_ai_agent_attack: boolean;
  confidence_pct: number;
  kill_chain: string;
  attack_classification: string;
  recommended_countermeasure: string;
  ai_magic_rationale: string;
}

export const SentinelDefenseView: React.FC<{ availableModels?: string[] }> = ({ availableModels = ["gpt-5.4"] }) => {
  const [data, setData] = useState<SentinelOverview | null>(null);
  const [tab, setTab] = useState<"hunter" | "traces">("hunter");
  const [sentinelModel, setSentinelModel] = useState(availableModels[0] || "gpt-5.4");
  const [l2Report, setL2Report] = useState<{
    analyzed_at: string;
    model_used: string;
    budget_capped: boolean;
    analysis_cost_usd: number;
    verdicts: L2Verdict[];
  } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);

  const loadOverview = useCallback(async () => {
    try {
      setLoadErr(null);
      const res = await apiFetch<SentinelOverview>("/api/v1/sentinel/overview");
      setData(res);
    } catch (e) {
      setLoadErr((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  const runDrill = async (scenario: "canary_recon_chain" | "prompt_injection_matrix" | "distillation_scraping") => {
    const res = await apiFetch<{ message: string }>("/api/v1/sentinel/simulate-attack", {
      method: "POST",
      body: JSON.stringify({ scenario }),
    });
    setNotice(res.message);
    await loadOverview();
  };

  const runL2Analyze = async () => {
    const res = await apiFetch<NonNullable<typeof l2Report>>("/api/v1/sentinel/analyze", {
      method: "POST",
      body: JSON.stringify({ authorized_model: sentinelModel, auto_engage_tarpit_on_high: false }),
    });
    setL2Report(res);
    setNotice(`✓ L2 AI 安全哨兵已完成攻击链归因研判（本次防御开销 ${formatUsd(res.analysis_cost_usd)}，严格受控于每日上限内）。`);
    await loadOverview();
  };

  const setCountermeasure = async (
    targetType: "ip" | "principal",
    targetValue: string,
    mode: "tarpit_deception" | "block_403" | "release",
    reason: string
  ) => {
    await apiFetch("/api/v1/sentinel/countermeasure", {
      method: "POST",
      body: JSON.stringify({ target_type: targetType, target_value: targetValue, mode, reason }),
    });
    setNotice(
      mode === "release"
        ? `✓ 已解除对 ${targetValue} 的拦截策略。`
        : mode === "tarpit_deception"
        ? `✓ 已对 ${targetValue} 开启 $0 蜜罐泥潭 (Tarpit) 反制：慢速投喂合成伪造流以耗尽攻击者 AI 并发槽位！`
        : `✓ 已对 ${targetValue} 开启 403 硬封禁。`
    );
    await loadOverview();
  };

  if (!data) {
    return (
      <div className="apple-card p-8 text-center text-[13px] text-[#86868B] space-y-2">
        <div>{loadErr ? `加载 AI 哨兵状态失败：${loadErr}` : "正在加载平台 AI 哨兵与全量安全 Trace..."}</div>
        {loadErr && (
          <button
            type="button"
            onClick={() => void loadOverview()}
            className="rounded-full bg-[#1D1D1F] px-3.5 py-1 text-[12px] text-white"
          >
            重试加载
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header & Red-Team Simulation Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <ModuleGuideBanner
            storageKey="ai_sentinel_v6"
            title="平台自卫 AI 哨兵（用 AI 魔法打败 AI 攻击）"
            summary="L1 零成本金丝雀诱捕蜜罐 (<1ms) + L2 有界预算防注入 AI 研判 + $0 蜜罐泥潭 (Tarpit) 反向锁死攻击 Agent"
            steps={[
              { label: "① L1 零误报金丝雀蜜罐 ($0)", detail: "埋设 /.env、/v1/admin/keys 诱饵接口投喂水印假 Key；攻击 Agent 一旦提取回放即 100% 实锤。" },
              { label: "② 防钱包耗尽与防二次注入", detail: "L2 研判设硬性日预算锁（默认 $0.50/天），且攻击者报文隔离在不可信信封内防止反向催眠。" },
              { label: "③ 蜜罐泥潭主动反制 ($0)", detail: "不调真实 Azure 模型，向攻击者慢速滴灌合成流，零成本耗尽攻击 AI 的并发连接与上下文窗口。" },
            ]}
          />

          <div className="inline-flex flex-wrap rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
            <button
              type="button"
              onClick={() => setTab("hunter")}
              className={`rounded-xl px-3.5 py-1.5 font-medium ${
                tab === "hunter" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
              }`}
            >
              AI 威胁猎手与蜜罐泥潭 ({data.countermeasures.length})
            </button>
            <button
              type="button"
              onClick={() => setTab("traces")}
              className={`rounded-xl px-3.5 py-1.5 font-medium ${
                tab === "traces" ? "bg-[#1D1D1F] text-white" : "text-[#515154]"
              }`}
            >
              安全事件与平台全量 Trace ({data.events.length})
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            size="sm"
            variant="amber"
            icon={<Flame className="h-3.5 w-3.5" />}
            label="演练：AI 扫蜜罐盗刷链"
            busyLabel="诱捕中..."
            doneLabel="已诱捕"
            onClick={() => runDrill("canary_recon_chain")}
          />
          <ActionButton
            size="sm"
            variant="secondary"
            label="演练：越狱矩阵扫描"
            busyLabel="生成中..."
            doneLabel="已记录"
            onClick={() => runDrill("prompt_injection_matrix")}
          />
          <ActionButton
            size="sm"
            variant="blue"
            icon={<Bot className="h-3.5 w-3.5" />}
            label="唤醒 L2 AI 哨兵研判"
            busyLabel="AI 研判中..."
            doneLabel="研判完成"
            onClick={runL2Analyze}
          />
          <ActionButton
            size="sm"
            variant="secondary"
            icon={<RefreshCw className="h-3 w-3" />}
            label="刷新"
            busyLabel="..."
            doneLabel="OK"
            onClick={loadOverview}
          />
        </div>
      </div>

      {notice && (
        <div className="rounded-2xl border border-indigo-500/25 bg-indigo-50/70 px-4 py-2.5 text-[12px] text-indigo-950 flex items-center justify-between gap-2">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="text-[11px] text-indigo-800">
            关闭 ×
          </button>
        </div>
      )}

      {/* 4 KPI Cards */}
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">
            L1 零误报金丝雀蜜罐命中
            <HelpTip
              term="诱捕端点与水印假密钥"
              what={`已激活诱捕路径：${data.canary_endpoints.join(", ")}。正常业务绝不触碰，自动化攻击代理一旦读取并回放假密钥立即实锤。`}
            />
          </div>
          <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
            <span className="text-2xl font-semibold text-[#1D1D1F]">{data.kpis.canary_honeypot_hits}</span>
            <span className="text-[11px] text-emerald-700 font-medium">$0 线速诱捕</span>
          </div>
          <div className="mt-1 text-[11px] text-[#515154]">累计捕获 {data.kpis.total_security_events} 条异常安全信号</div>
        </div>

        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">
            蜜罐泥潭 (Tarpit) 反制成效
            <HelpTip
              term="什么是 $0 蜜罐泥潭 (Honey-Stream Tarpit)？"
              what="面对恶意爬取或盗刷 AI Agent，系统不调用真实 Azure Foundry 模型（$0 算力损耗），而是以慢速 SSE 流滴灌带水印的合成伪造报文，反向拖垮攻击者的并发连接池与上下文窗口。"
            />
          </div>
          <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
            <span className="text-2xl font-semibold text-indigo-700">{data.kpis.attacker_requests_trapped} 次</span>
            <span className="text-[11px] text-emerald-700">免刷 {formatNumber(data.kpis.foundry_tokens_saved_est)} tok</span>
          </div>
          <div className="mt-1 text-[11px] text-[#515154]">
            活跃泥潭 {data.kpis.active_tarpits} 个 · 硬封禁 {data.kpis.active_blocks} 个
          </div>
        </div>

        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">
            L2 AI 哨兵自卫预算锁 (防刷爆)
            <HelpTip
              term="防钱包耗尽攻击 (Anti Denial-of-Wallet)"
              what="绝不对每笔垃圾请求同步调大模型！仅对聚合后的异常簇按微批唤醒 L2 研判，且设硬性每日成本封顶（超限自动降级确定性规则）。"
            />
          </div>
          <div className="mt-1 flex items-baseline justify-between font-mono-tabular">
            <span className="text-2xl font-semibold text-[#1D1D1F]">{formatUsd(data.finops_guard.today_ai_spend_usd)}</span>
            <span className="text-[11px] text-[#515154]">/ 日上限 {formatUsd(data.finops_guard.daily_ai_budget_usd)}</span>
          </div>
          <div className="mt-1 text-[11px] text-emerald-700">✓ Meta-Prompt 防二次注入隔离已开启</div>
        </div>

        <div className="apple-card p-4">
          <div className="text-[11px] font-medium text-[#86868B]">L2 哨兵研判授权模型</div>
          <select
            value={sentinelModel}
            onChange={(e) => setSentinelModel(e.target.value)}
            className="mt-1.5 w-full rounded-xl border border-black/10 bg-[#F5F5F7] px-2.5 py-1.5 font-mono-tabular text-[12px]"
          >
            {availableModels.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
          <div className="mt-1 text-[10.5px] text-[#86868B]">仅输出固定枚举 JSON，禁调外部工具</div>
        </div>
      </div>

      {tab === "hunter" ? (
        <div className="space-y-4">
          {/* L2 AI Threat Verdicts */}
          {l2Report && l2Report.verdicts.length > 0 && (
            <div className="apple-card p-5 border border-indigo-500/25 space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 text-[14px] font-semibold text-[#1D1D1F]">
                  <Sparkles className="h-4 w-4 text-indigo-600" />
                  <span>L2 AI 威胁猎手攻击链研判报告（模型：{l2Report.model_used}）</span>
                </div>
                <span className="font-mono-tabular text-[11px] text-[#86868B]">{l2Report.analyzed_at.slice(0, 19)}</span>
              </div>

              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {l2Report.verdicts.map((v) => (
                  <div key={v.source_ip} className="rounded-2xl border border-black/[0.07] bg-[#F5F5F7]/75 p-4 space-y-2 text-[12px]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono-tabular font-semibold text-[#1D1D1F]">来源 IP: {v.source_ip}</span>
                      <div className="flex items-center gap-1.5">
                        {v.is_ai_agent_attack && (
                          <span className="rounded-full bg-purple-500/15 px-2 py-0.5 text-[10px] font-semibold text-purple-900">
                            🤖 识别为 AI 攻击代理 ({v.confidence_pct}%)
                          </span>
                        )}
                        <span className="rounded-full bg-red-500/15 px-2 py-0.5 text-[10px] font-semibold text-red-800 uppercase">
                          {v.threat_level}
                        </span>
                      </div>
                    </div>
                    <div className="font-semibold text-[#1D1D1F]">{v.attack_classification}</div>
                    <div className="font-mono-tabular text-[11px] text-indigo-800">Kill-Chain: {v.kill_chain}</div>
                    <div className="text-[11.5px] text-[#515154]">{v.ai_magic_rationale}</div>
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <ActionButton
                        size="sm"
                        variant="blue"
                        label="🕸️ Approve 切入 $0 蜜罐泥潭"
                        busyLabel="切入中..."
                        doneLabel="已切入泥潭"
                        onClick={() =>
                          setCountermeasure("ip", v.source_ip, "tarpit_deception", v.attack_classification)
                        }
                      />
                      <ActionButton
                        size="sm"
                        variant="secondary"
                        label="403 硬封禁"
                        busyLabel="封禁中..."
                        doneLabel="已封禁"
                        onClick={() => setCountermeasure("ip", v.source_ip, "block_403", v.attack_classification)}
                      />
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Active Countermeasures Table */}
          <div className="apple-card overflow-hidden">
            <div className="border-b border-black/[0.05] px-5 py-3 flex items-center justify-between">
              <span className="text-[13.5px] font-semibold text-[#1D1D1F]">
                当前生效的主动反制与蜜罐泥潭名单 (HITL 可一键解除)
              </span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-[12px]">
                <thead>
                  <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/75 text-[11px] text-[#86868B]">
                    <th className="px-4 py-2.5">反制目标</th>
                    <th className="px-3 py-2.5">反制策略</th>
                    <th className="px-3 py-2.5">触发原因</th>
                    <th className="px-3 py-2.5 text-right">已诱捕请求 / 保护 Token</th>
                    <th className="px-4 py-2.5 text-right">HITL 管控</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-black/[0.05]">
                  {data.countermeasures.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-[#86868B]">
                        当前无活跃泥潭或封禁目标。可点击右上角「演练：AI 扫蜜罐盗刷链」实测毫秒级自动诱捕反制。
                      </td>
                    </tr>
                  ) : (
                    data.countermeasures.map((cm) => (
                      <tr key={cm.target_key}>
                        <td className="px-4 py-2.5 font-mono-tabular font-semibold text-[#1D1D1F]">
                          {cm.target_type.toUpperCase()}: {cm.target_value}
                        </td>
                        <td className="px-3 py-2.5">
                          <span
                            className={`rounded-full px-2.5 py-0.5 text-[10.5px] font-semibold ${
                              cm.mode === "tarpit_deception"
                                ? "bg-indigo-500/15 text-indigo-900"
                                : "bg-red-500/15 text-red-800"
                            }`}
                          >
                            {cm.mode === "tarpit_deception" ? "🕸️ $0 蜜罐泥潭滴灌中" : "⛔ 403 硬阻断"}
                          </span>
                        </td>
                        <td className="px-3 py-2.5 text-[#515154]">{cm.reason}</td>
                        <td className="px-3 py-2.5 text-right font-mono-tabular">
                          {cm.hits_trapped} 次 · 省 {formatNumber(cm.tokens_saved_est)} tok
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <ActionButton
                            size="sm"
                            variant="secondary"
                            icon={<Unlock className="h-3 w-3" />}
                            label="解除反制"
                            busyLabel="解除中..."
                            doneLabel="已解除"
                            onClick={() =>
                              setCountermeasure(cm.target_type, cm.target_value, "release", "Admin HITL release")
                            }
                          />
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <div className="apple-card overflow-hidden lg:col-span-7">
            <div className="border-b border-black/[0.05] px-4 py-3 text-[13px] font-semibold text-[#1D1D1F] flex items-center gap-1.5">
              <ShieldAlert className="h-4 w-4 text-red-600" /> 安全风险事件流 (L1 蜜罐 + 行为特征)
            </div>
            <div className="divide-y divide-black/[0.05] max-h-96 overflow-auto text-[12px]">
              {data.events.length === 0 ? (
                <div className="p-8 text-center text-[#86868B]">暂无安全异常事件</div>
              ) : (
                data.events.map((ev) => (
                  <div key={ev.id} className="p-3.5 space-y-1">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            ev.severity === "critical"
                              ? "bg-red-500/15 text-red-800"
                              : ev.severity === "high"
                              ? "bg-amber-500/15 text-amber-900"
                              : "bg-[#F5F5F7] text-[#515154]"
                          }`}
                        >
                          {ev.layer} · {ev.event_type}
                        </span>
                        <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{ev.source_ip}</span>
                      </div>
                      <span className="font-mono-tabular text-[10.5px] text-[#86868B]">
                        {ev.timestamp.slice(0, 19).replace("T", " ")}
                      </span>
                    </div>
                    <div className="text-[#515154]">{ev.detail}</div>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="apple-card overflow-hidden lg:col-span-5">
            <div className="border-b border-black/[0.05] px-4 py-3 text-[13px] font-semibold text-[#1D1D1F] flex items-center gap-1.5">
              <Activity className="h-4 w-4 text-[#0071E3]" /> 平台控制面访问 Trace 审计流
            </div>
            <div className="divide-y divide-black/[0.05] max-h-96 overflow-auto text-[11.5px] font-mono-tabular">
              {data.recent_platform_traces.length === 0 ? (
                <div className="p-8 text-center font-sans text-[#86868B]">暂无变更 Trace 记录</div>
              ) : (
                data.recent_platform_traces.map((tr) => (
                  <div key={tr.trace_id} className="px-4 py-2.5 flex items-center justify-between gap-2">
                    <div className="truncate">
                      <span className="font-semibold text-[#1D1D1F]">{tr.method}</span>{" "}
                      <span className="text-[#515154]">{tr.endpoint}</span>
                    </div>
                    <div className="shrink-0 flex items-center gap-2">
                      <span className={tr.status_code >= 400 ? "text-red-600 font-semibold" : "text-emerald-700"}>
                        {tr.status_code}
                      </span>
                      <span className="text-[#86868B]">{tr.latency_ms}ms</span>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
