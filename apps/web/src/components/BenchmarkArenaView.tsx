import React, { useEffect, useRef, useState } from "react";
import { Calculator, Gauge, Play, Sparkles, Zap } from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type { FinopsScenarioPreset, Watermark } from "../types/api";
import { ActionButton, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";

interface BenchmarkResultRow {
  model_name: string;
  region: string;
  resource_name?: string;
  subscription_name?: string;
  ttft_ms: number;
  e2e_latency_ms: number;
  output_tps: number;
  allocated_rpm: number;
  allocated_tpm: number;
  est_max_concurrency: number;
  single_call_cost_usd: number;
  cached_70_cost_usd: number;
  value_score: number;
}

interface CostComparisonRow {
  model_name: string;
  modality?: "text" | "realtime_voice";
  tier: string;
  is_deployed: boolean;
  is_long_context?: boolean;
  fit_badge?: string;
  cost_per_minute_usd?: number;
  per_1k_calls_usd: number;
  daily_cost_usd: number;
  monthly_cost_usd: number;
  monthly_without_cache_usd: number;
  monthly_cache_savings_usd: number;
  reference_ttft_ms: number;
  reference_output_tps: number;
  required_peak_tpm: number;
}

const resolvePresetCachePct = (sp: FinopsScenarioPreset): number => {
  if (typeof sp.cache_hit_pct === "number" && Number.isFinite(sp.cache_hit_pct)) {
    return Math.max(0, Math.min(95, Math.round(sp.cache_hit_pct)));
  }
  if (typeof sp.cache_hit_ratio === "number" && Number.isFinite(sp.cache_hit_ratio)) {
    const scaled = sp.cache_hit_ratio <= 1 ? sp.cache_hit_ratio * 100 : sp.cache_hit_ratio;
    return Math.max(0, Math.min(95, Math.round(scaled)));
  }
  return 70;
};

const DEFAULT_SCENARIO_PRESETS: FinopsScenarioPreset[] = [
  {
    id: "codex_team_dev",
    modality: "text",
    label: "👨‍💻 研发团队 Codex / IDE 编程",
    subtitle: "50 人研发团队多文件重构与代码评审（高 Prompt 缓存命中）",
    daily_requests: 4500,
    avg_input_tokens: 18000,
    cache_hit_pct: 78,
    cache_hit_ratio: 0.78,
    avg_output_tokens: 1100,
  },
  {
    id: "enterprise_rag_kb",
    modality: "text",
    label: "📚 企业知识库 RAG 智能问答",
    subtitle: "内网制度与技术文档检索回答（中等上下文 · 中等缓存复用）",
    daily_requests: 12000,
    avg_input_tokens: 8500,
    cache_hit_pct: 55,
    cache_hit_ratio: 0.55,
    avg_output_tokens: 650,
  },
  {
    id: "multi_agent_reasoning",
    modality: "text",
    label: "🤖 多步 Agent 深度规划与工具调用",
    subtitle: "长链路自主工具编排与思考推理（超长上下文 + 高缓存复用）",
    daily_requests: 2000,
    avg_input_tokens: 36000,
    cache_hit_pct: 85,
    cache_hit_ratio: 0.85,
    avg_output_tokens: 2400,
  },
  {
    id: "batch_doc_extraction",
    modality: "text",
    label: "📄 批量合同 / 单据结构化提取",
    subtitle: "非交互高吞吐单据解析流水线（低缓存命中 · 输出精炼 JSON）",
    daily_requests: 25000,
    avg_input_tokens: 5200,
    cache_hit_pct: 15,
    cache_hit_ratio: 0.15,
    avg_output_tokens: 420,
  },
  {
    id: "realtime_voice_agent",
    modality: "realtime_voice",
    label: "🎙️ 实时语音客服 / AI 语音坐席",
    subtitle: "WebRTC 全双工低延迟打断对话（按通话分钟独立核算，对比级联 STT+TTS）",
    daily_requests: 800,
    avg_input_tokens: 6000,
    cache_hit_pct: 60,
    cache_hit_ratio: 0.6,
    avg_output_tokens: 2600,
    daily_voice_sessions: 800,
    avg_session_minutes: 3.5,
  },
];

export const BenchmarkArenaView: React.FC<{
  availableModels: string[];
  deployments?: Watermark[];
}> = ({ availableModels, deployments = [] }) => {
  const [selectedModels, setSelectedModels] = useState<string[]>(() => {
    const preferred = ["gpt-6.2-terra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-luna", "gpt-5.4"];
    const pool = Array.from(new Set([...availableModels, "gpt-6.2-terra", "gpt-6.1-luna"]));
    const matched = preferred.filter((m) => pool.includes(m));
    return matched.length >= 2 ? matched.slice(0, 4) : pool.slice(0, 4);
  });
  const [showCatalogRefs, setShowCatalogRefs] = useState(false);
  const [arenaSubMode, setArenaSubMode] = useState<"speed" | "cost">("speed");
  const [activeScenarioId, setActiveScenarioId] = useState<string>("custom");
  const [scenarioPresets, setScenarioPresets] = useState<FinopsScenarioPreset[]>(DEFAULT_SCENARIO_PRESETS);
  const [preset, setPreset] = useState<"coding_refactor" | "rag_synthesis" | "agent_tool_call">("coding_refactor");
  const [expectedOut, setExpectedOut] = useState(320);
  const [liveProbe, setLiveProbe] = useState(false);

  const [benchResults, setBenchResults] = useState<BenchmarkResultRow[]>([]);
  const [probeModeUsed, setProbeModeUsed] = useState<string>("calibrated_zero_cost");
  const [passiveMetrics, setPassiveMetrics] = useState<
    Array<{
      model_name: string;
      sample_calls: number;
      success_rate_pct: number;
      p50_ttft_ms: number;
      p95_ttft_ms: number;
      observed_output_tps: number;
      avg_cost_per_call_usd: number;
    }>
  >([]);

  // Equal-condition What-If Cost Simulator Sliders (Text/Code Track vs Realtime Voice Track)
  const [simModality, setSimModality] = useState<"text" | "realtime_voice">("text");
  const [dailyReqs, setDailyReqs] = useState(5000);
  const [avgInputTok, setAvgInputTok] = useState(12000);
  const [cacheHitPct, setCacheHitPct] = useState(70);
  const [avgOutputTok, setAvgOutputTok] = useState(1200);
  const [dailyVoiceSessions, setDailyVoiceSessions] = useState(800);
  const [avgSessionMinutes, setAvgSessionMinutes] = useState(3.5);
  const [costRows, setCostRows] = useState<CostComparisonRow[]>([]);
  const [simUpdating, setSimUpdating] = useState(false);

  useEffect(() => {
    void (async () => {
      const ov = await apiFetch<{
        passive_live_metrics: typeof passiveMetrics;
        recent_runs: Array<{ probe_mode: string; results: BenchmarkResultRow[] }>;
        default_cost_simulation: { comparisons: CostComparisonRow[] };
        scenario_presets?: FinopsScenarioPreset[];
      }>("/api/v1/benchmark/overview");
      setPassiveMetrics(ov.passive_live_metrics);
      if (ov.recent_runs.length > 0) {
        setBenchResults(ov.recent_runs[0].results);
        setProbeModeUsed(ov.recent_runs[0].probe_mode);
      }
      if (ov.scenario_presets && ov.scenario_presets.length > 0) {
        setScenarioPresets(ov.scenario_presets);
      }
      setCostRows(ov.default_cost_simulation.comparisons);
    })();
  }, []);

  const toggleCandidate = (m: string) => {
    setSelectedModels((prev) => (prev.includes(m) ? (prev.length > 1 ? prev.filter((x) => x !== m) : prev) : [...prev, m].slice(0, 6)));
  };

  const runArena = async () => {
    const res = await apiFetch<{ probe_mode: string; results: BenchmarkResultRow[] }>("/api/v1/benchmark/run", {
      method: "POST",
      body: JSON.stringify({
        target_models: selectedModels,
        prompt_preset: preset,
        expected_output_tokens: expectedOut,
        live_probe: liveProbe,
      }),
    });
    setBenchResults(res.results);
    setProbeModeUsed(res.probe_mode);
  };

  const executeCostSimRequest = async (params: {
    modality: "text" | "realtime_voice";
    daily_requests: number;
    avg_input_tokens: number;
    cache_hit_pct: number;
    avg_output_tokens: number;
    daily_voice_sessions: number;
    avg_session_minutes: number;
  }) => {
    const safePct = Number.isFinite(params.cache_hit_pct) ? Math.max(0, Math.min(95, params.cache_hit_pct)) : 70;
    setSimUpdating(true);
    try {
      const res = await apiFetch<{ comparisons: CostComparisonRow[] }>("/api/v1/benchmark/cost-sim", {
        method: "POST",
        body: JSON.stringify({
          modality: params.modality,
          daily_requests: Math.max(1, Math.round(params.daily_requests)),
          avg_input_tokens: Math.max(10, Math.round(params.avg_input_tokens)),
          cache_hit_ratio: safePct / 100.0,
          cache_write_ratio: 0.05,
          avg_output_tokens: Math.max(1, Math.round(params.avg_output_tokens)),
          daily_voice_sessions: Math.max(1, Math.round(params.daily_voice_sessions)),
          avg_session_minutes: Math.max(0.2, params.avg_session_minutes),
        }),
      });
      setCostRows(res.comparisons);
    } finally {
      setSimUpdating(false);
    }
  };

  const hasMountedSim = useRef(false);

  useEffect(() => {
    if (!hasMountedSim.current) {
      hasMountedSim.current = true;
      return;
    }
    const timer = window.setTimeout(() => {
      void executeCostSimRequest({
        modality: simModality,
        daily_requests: dailyReqs,
        avg_input_tokens: avgInputTok,
        cache_hit_pct: cacheHitPct,
        avg_output_tokens: avgOutputTok,
        daily_voice_sessions: dailyVoiceSessions,
        avg_session_minutes: avgSessionMinutes,
      });
    }, 120);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [simModality, dailyReqs, avgInputTok, cacheHitPct, avgOutputTok, dailyVoiceSessions, avgSessionMinutes]);

  const deployedModelMap = new Map<string, Watermark[]>();
  for (const d of deployments) {
    const key = d.model_name || d.deployment_name;
    const arr = deployedModelMap.get(key) || [];
    arr.push(d);
    deployedModelMap.set(key, arr);
  }
  const deployedCandidates = Array.from(deployedModelMap.keys());
  const catalogReferenceCandidates = [
    "gpt-6.2-terra",
    "gpt-6.1-terra",
    "gpt-6.1-luna",
    "gpt-6.2-sol",
    "gpt-6.2-astra",
    "DeepSeek-V4-Pro",
    "local:foundry-local",
  ].filter((m) => !deployedModelMap.has(m));
  const fallbackPool = deployedCandidates.length > 0 ? deployedCandidates : availableModels;

  const applyScenarioPreset = (sp: FinopsScenarioPreset) => {
    const nextModality = sp.modality === "realtime_voice" ? "realtime_voice" : "text";
    const nextPct = resolvePresetCachePct(sp);
    const nextSessions = sp.daily_voice_sessions ?? 800;
    const nextMins = sp.avg_session_minutes ?? 3.5;
    setActiveScenarioId(sp.id);
    setSimModality(nextModality);
    setDailyReqs(sp.daily_requests);
    setAvgInputTok(sp.avg_input_tokens);
    setCacheHitPct(nextPct);
    setAvgOutputTok(sp.avg_output_tokens);
    setDailyVoiceSessions(nextSessions);
    setAvgSessionMinutes(nextMins);
    void executeCostSimRequest({
      modality: nextModality,
      daily_requests: sp.daily_requests,
      avg_input_tokens: sp.avg_input_tokens,
      cache_hit_pct: nextPct,
      avg_output_tokens: sp.avg_output_tokens,
      daily_voice_sessions: nextSessions,
      avg_session_minutes: nextMins,
    });
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <ModuleGuideBanner
          storageKey="benchmark_arena"
          title="性能测速与月费沙盘"
          summary="回答“选哪个模型最快、配额能扛多少并发、同样业务量每月花多少钱”"
          steps={[
            { label: "① 真实流量 + 主动拨测", detail: "汇总过去 24h 真实请求的 P50/P95 首字延迟，也支持多模型同台测速。" },
            { label: "② 零成本基线 vs 流式探测", detail: "默认架构基线零成本测算（不扣 Token）；勾选真实拨测则发送轻量流式请求。" },
            { label: "③ 同等条件横向比价", detail: "一键套用 Evaluate 场景模板或拖动滑块，实时对比各模型月账单。" },
          ]}
        />

        <div className="inline-flex rounded-2xl border border-black/[0.06] bg-white p-1 text-[12px] shadow-2xs">
          <button
            type="button"
            onClick={() => setArenaSubMode("speed")}
            className={`rounded-xl px-4 py-1.5 font-medium transition ${
              arenaSubMode === "speed" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            TTFT 并发测速竞技场
          </button>
          <button
            type="button"
            onClick={() => setArenaSubMode("cost")}
            className={`rounded-xl px-4 py-1.5 font-medium transition ${
              arenaSubMode === "cost" ? "bg-[#1D1D1F] text-white" : "text-[#515154] hover:text-[#1D1D1F]"
            }`}
          >
            Evaluate 月度费用沙盘
          </button>
        </div>
      </div>

      {/* 1. Active Multi-Model Benchmark Runner */}
      {arenaSubMode === "speed" && (
      <>
      <div className="apple-card p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Gauge className="h-4 w-4 text-[#0071E3]" />
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                多模型 TTFT / 吞吐速率 / 并发承载力同台竞技
                <HelpTip
                  term="TTFT & Output TPS"
                  what="TTFT (Time To First Token) 衡量用户发出请求到看见第一个字的等待毫秒数；Output TPS 衡量每秒生成的 Token 数。"
                  basis="并发承载上限根据该部署在 Azure 的实际分配 TPM 配额除以单次请求总 Token 得出。"
                  tip="交互式 IDE/Codex 优先选 TTFT < 260ms 且 TPS > 85 的模型（如 gpt-6.2-sol、gpt-5.4-mini）。"
                />
              </h3>
              <p className="text-[12px] text-[#86868B]">点选最多 6 个云端或本机模型（`local:foundry-local`）进行横向对比</p>
            </div>
          </div>

          <ActionButton
            variant="primary"
            label="开始横向基准测试"
            busyLabel="正在并发测速..."
            doneLabel="测速已完成"
            actionHint={
              liveProbe
                ? "将使用当前 Entra 令牌向选中的真实 Azure Foundry 部署发起轻量流式请求并实测首字毫秒数"
                : "零成本校准基准模式：不消耗真实 Azure Token 账单即可对比架构延迟、配额并发与成本"
            }
            icon={<Play className="h-3.5 w-3.5" />}
            onClick={runArena}
          />
        </div>

        <div className="space-y-2.5 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/60 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-semibold text-[#1D1D1F]">
              ① 你当前订阅已部署的 Azure Foundry 模型（标注精确资源与区域归属）
            </span>
            <button
              type="button"
              onClick={() => setShowCatalogRefs((v) => !v)}
              className="text-[11px] font-medium text-[#0071E3] hover:underline"
            >
              {showCatalogRefs ? "收起平台新一代参考模型池" : "+ 展开新一代参考模型池 (gpt-6.2-terra / luna 6.1 等)"}
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {fallbackPool.slice(0, 14).map((m) => {
              const active = selectedModels.includes(m);
              const deps = deployedModelMap.get(m) || [];
              const tag =
                deps.length > 0
                  ? `${deps[0].resource_name} · ${deps[0].region}${deps.length > 1 ? ` +${deps.length - 1}` : ""}`
                  : "当前订阅已授权";
              return (
                <button
                  key={m}
                  type="button"
                  onClick={() => toggleCandidate(m)}
                  title={
                    deps.length > 0
                      ? deps.map((d) => `${d.subscription_name || d.subscription_id || "Azure"} / ${d.resource_name} (${d.region})`).join(" | ")
                      : m
                  }
                  className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-mono-tabular transition ${
                    active ? "bg-[#1D1D1F] text-white shadow-2xs" : "bg-white border border-black/10 text-[#1D1D1F] hover:bg-black/[0.04]"
                  }`}
                >
                  <span>
                    {active ? "✓ " : "+ "}
                    {m}
                  </span>
                  <span
                    className={`rounded-full px-1.5 py-0.2 text-[9.5px] font-sans ${
                      active ? "bg-white/15 text-white/90" : "bg-[#0071E3]/10 text-[#0071E3]"
                    }`}
                  >
                    {tag}
                  </span>
                </button>
              );
            })}
          </div>

          {showCatalogRefs && catalogReferenceCandidates.length > 0 && (
            <div className="pt-2 border-t border-black/[0.06] space-y-1.5">
              <div className="text-[10.5px] text-[#86868B]">
                ② 平台内置新一代旗舰与本机零成本参考基准（尚未在当前订阅部署，可用于架构选型与单价沙盘横向对比）：
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {catalogReferenceCandidates.map((m) => {
                  const active = selectedModels.includes(m);
                  return (
                    <button
                      key={m}
                      type="button"
                      onClick={() => toggleCandidate(m)}
                      className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-mono-tabular transition ${
                        active
                          ? "bg-[#0071E3] text-white"
                          : "border border-dashed border-black/15 bg-white/80 text-[#515154] hover:bg-white"
                      }`}
                    >
                      <span>
                        {active ? "✓ " : "+ "}
                        {m}
                      </span>
                      <span className={`text-[9.5px] font-sans ${active ? "text-white/85" : "text-[#86868B]"}`}>
                        {m.startsWith("local:") ? "本机折算基准" : "目录参考"}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 pt-1 text-[12px]">
          <div>
            <label className="block text-[11px] text-[#86868B] mb-1">标准测试负载场景</label>
            <select
              value={preset}
              onChange={(e) => setPreset(e.target.value as typeof preset)}
              className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2"
            >
              <option value="coding_refactor">Codex 代码重构与安全审计</option>
              <option value="rag_synthesis">企业知识库长上下文 RAG 总结</option>
              <option value="agent_tool_call">Agent JSON 结构化工具编排</option>
            </select>
          </div>

          <div>
            <div className="flex justify-between text-[11px] text-[#86868B] mb-1">
              <span>目标生成长度 (Output Tokens)</span>
              <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{expectedOut} tokens</span>
            </div>
            <input
              type="range"
              min={64}
              max={1500}
              step={64}
              value={expectedOut}
              onChange={(e) => setExpectedOut(Number(e.target.value))}
              className="w-full accent-[#1D1D1F] mt-2"
            />
          </div>

          <div className="flex items-end pb-1">
            <label className="flex items-center gap-2 text-[12px] text-[#515154] cursor-pointer">
              <input type="checkbox" checked={liveProbe} onChange={(e) => setLiveProbe(e.target.checked)} />
              <span>向云端发起真实流式拨测（消耗极少量 Token）</span>
            </label>
          </div>
        </div>

        {benchResults.length > 0 && (
          <div className="pt-2 overflow-x-auto">
            <div className="text-[11px] text-[#86868B] mb-2 font-mono-tabular">
              数据标识：{probeModeUsed === "azure_live_stream" ? "● Azure 真实流式网络拨测结果" : "● 架构基准校准测算（0 Token 消耗）"}
            </div>
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] text-[11px] uppercase tracking-wider text-[#86868B]">
                  <th className="pb-2.5">模型 / 部署区域</th>
                  <th className="pb-2.5">首字响应 TTFT</th>
                  <th className="pb-2.5">输出速度 (TPS)</th>
                  <th className="pb-2.5">端到端耗时</th>
                  <th className="pb-2.5">配额支持峰值并发</th>
                  <th className="pb-2.5">单次费用 (70%缓存)</th>
                  <th className="pb-2.5 text-right">综合性价比分</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05] font-mono-tabular">
                {benchResults.map((r, i) => (
                  <tr key={r.model_name}>
                    <td className="py-3 font-sans font-semibold text-[#1D1D1F]">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {i === 0 && <Sparkles className="h-3.5 w-3.5 text-[#0071E3]" />}
                        <span>{r.model_name}</span>
                        <span className="rounded bg-[#F5F5F7] px-1.5 py-0.5 text-[10px] font-mono-tabular text-[#515154]">
                          {r.resource_name && r.resource_name !== "catalog-reference" && r.resource_name !== "local-machine"
                            ? `${r.resource_name} (${r.region})`
                            : r.region === "local-device"
                            ? "本机离线参考"
                            : `目录基准 (${r.region})`}
                        </span>
                      </div>
                    </td>
                    <td className="py-3">
                      <span className={r.ttft_ms <= 250 ? "text-emerald-600 font-semibold" : "text-[#1D1D1F]"}>{r.ttft_ms} ms</span>
                    </td>
                    <td className="py-3 font-semibold text-[#0071E3]">{r.output_tps} tok/s</td>
                    <td className="py-3 text-[#515154]">{r.e2e_latency_ms} ms</td>
                    <td className="py-3 text-[#515154]">
                      ~{r.est_max_concurrency} 路 ({formatNumber(r.allocated_tpm)} TPM)
                    </td>
                    <td className="py-3 font-semibold">{formatUsd(r.cached_70_cost_usd)}</td>
                    <td className="py-3 text-right">
                      <span className="rounded-full bg-emerald-500/12 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700">
                        {r.value_score} / 100
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 2. Passive Real-Traffic Observed Metrics */}
      {passiveMetrics.length > 0 && (
        <div className="apple-card p-6 space-y-3">
          <div className="flex items-center gap-2">
            <Zap className="h-4 w-4 text-amber-500" />
            <h3 className="text-[14px] font-semibold text-[#1D1D1F]">过去 24h 真实业务网关实测延迟与吞吐统计（源自 5W1H 账本）</h3>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {passiveMetrics.slice(0, 6).map((pm) => (
              <div key={pm.model_name} className="rounded-xl bg-[#F5F5F7]/70 p-3.5 text-[12px] space-y-1">
                <div className="flex justify-between font-semibold text-[#1D1D1F]">
                  <span>{pm.model_name}</span>
                  <span className="font-mono-tabular text-emerald-600">{pm.success_rate_pct}% OK</span>
                </div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">
                  P50 TTFT: <strong>{pm.p50_ttft_ms}ms</strong> · P95: {pm.p95_ttft_ms}ms · 实测 {pm.observed_output_tps} tok/s
                </div>
                <div className="font-mono-tabular text-[11px] text-[#86868B]">
                  样本 {pm.sample_calls} 次 · 均次实付 {formatUsd(pm.avg_cost_per_call_usd)}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 3. Equal-Condition What-If Cost & FinOps Simulator */}
      </>
      )}

      {arenaSubMode === "cost" && (
      <div className="apple-card p-6 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Calculator className="h-4 w-4 text-[#0071E3]" />
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                同等条件月度费用沙盘测算器 (What-If FinOps Calculator)
                <HelpTip
                  term="文本/长程模型 vs 实时语音流分轨测算"
                  what="文本/编程/Agent 负载按四维 Token 与单笔 >272K 长程倍率实时比价；gpt-realtime-2.1 全双工实时语音流独立按通话分钟与音频 Token 测算，不再与文本单据场景混排。"
                  basis="点击任一 Evaluate 场景卡片或拖动滑块将立即实时重算下方月账单。"
                />
              </h3>
              <p className="text-[12px] text-[#86868B]">
                支持一键套用 Azure Evaluate 行业模板或拖动滑块实时重算
                {simUpdating && <span className="ml-2 text-[#0071E3]">· 重算中...</span>}
              </p>
            </div>
          </div>

          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11.5px]">
            <button
              type="button"
              onClick={() => setSimModality("text")}
              className={`rounded-lg px-3 py-1 font-medium transition ${
                simModality === "text" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
              }`}
            >
              文本 / 代码 / Agent 模型轨
            </button>
            <button
              type="button"
              onClick={() => setSimModality("realtime_voice")}
              className={`rounded-lg px-3 py-1 font-medium transition ${
                simModality === "realtime_voice" ? "bg-white text-[#0071E3] shadow-2xs" : "text-[#515154]"
              }`}
            >
              🎙️ Realtime 实时语音轨
            </button>
          </div>
        </div>

        {/* Azure Evaluate-style One-Click Scenario Presets (4 Text + 1 Realtime Voice) */}
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
          {scenarioPresets.map((sp) => {
            const active = activeScenarioId === sp.id;
            const isVoice = sp.modality === "realtime_voice";
            const pct = resolvePresetCachePct(sp);
            return (
              <button
                key={sp.id}
                type="button"
                onClick={() => applyScenarioPreset(sp)}
                className={`rounded-2xl border p-3 text-left transition ${
                  active
                    ? "border-[#0071E3] bg-[#0071E3]/[0.06] ring-1 ring-[#0071E3]/25"
                    : isVoice
                    ? "border-indigo-500/20 bg-indigo-50/25 hover:border-indigo-500/40"
                    : "border-black/[0.07] bg-white hover:border-black/20"
                }`}
              >
                <div className="flex items-start justify-between gap-1.5">
                  <span className="text-[12px] font-semibold text-[#1D1D1F] leading-snug">{sp.label}</span>
                  <span className="shrink-0 whitespace-nowrap rounded-full bg-[#F5F5F7] px-2 py-0.5 text-[10px] font-mono-tabular text-[#515154]">
                    {pct}% 缓存
                  </span>
                </div>
                <div className="mt-1 text-[10.5px] text-[#86868B] line-clamp-2">{sp.subtitle}</div>
                <div className="mt-1.5 text-[10px] font-mono-tabular text-[#515154] whitespace-nowrap truncate">
                  {isVoice
                    ? `${(sp.daily_voice_sessions ?? 800).toLocaleString()} 通/日 · 均 ${sp.avg_session_minutes ?? 3.5} 分钟`
                    : `${sp.daily_requests.toLocaleString()} 次/日 · 入 ${(sp.avg_input_tokens / 1000).toFixed(1).replace(/\.0$/, "")}K / 出 ${sp.avg_output_tokens}`}
                </div>
              </button>
            );
          })}
        </div>

        {simModality === "text" ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4 rounded-2xl bg-[#F5F5F7]/75 p-4 text-[12px]">
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">日均请求次数</span>
                <span className="font-mono-tabular font-semibold">{dailyReqs.toLocaleString()} 次/天</span>
              </div>
              <input
                type="range"
                min={100}
                max={50000}
                step={100}
                value={dailyReqs}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setDailyReqs(Number(e.target.value));
                }}
                className="w-full accent-[#1D1D1F]"
              />
            </div>
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">单次平均输入上下文</span>
                <span className={`font-mono-tabular font-semibold ${avgInputTok > 272000 ? "text-amber-700" : ""}`}>
                  {formatNumber(avgInputTok)} tok {avgInputTok > 272000 ? "(>272K长程)" : ""}
                </span>
              </div>
              <input
                type="range"
                min={1000}
                max={320000}
                step={1000}
                value={avgInputTok}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setAvgInputTok(Number(e.target.value));
                }}
                className="w-full accent-[#1D1D1F]"
              />
            </div>
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">Prompt 缓存命中率</span>
                <span className="font-mono-tabular font-semibold text-indigo-600">{cacheHitPct}%</span>
              </div>
              <input
                type="range"
                min={0}
                max={90}
                step={5}
                value={cacheHitPct}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setCacheHitPct(Number(e.target.value));
                }}
                className="w-full accent-indigo-600"
              />
            </div>
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">单次平均输出长度</span>
                <span className="font-mono-tabular font-semibold">{formatNumber(avgOutputTok)} tok</span>
              </div>
              <input
                type="range"
                min={100}
                max={8000}
                step={100}
                value={avgOutputTok}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setAvgOutputTok(Number(e.target.value));
                }}
                className="w-full accent-[#1D1D1F]"
              />
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3 rounded-2xl bg-indigo-50/55 border border-indigo-500/15 p-4 text-[12px]">
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">日均语音会话通数</span>
                <span className="font-mono-tabular font-semibold">{dailyVoiceSessions.toLocaleString()} 通/天</span>
              </div>
              <input
                type="range"
                min={50}
                max={10000}
                step={50}
                value={dailyVoiceSessions}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setDailyVoiceSessions(Number(e.target.value));
                }}
                className="w-full accent-[#0071E3]"
              />
            </div>
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">单通平均对话时长</span>
                <span className="font-mono-tabular font-semibold">
                  {avgSessionMinutes.toFixed(1)} 分钟（日共 {Math.round(dailyVoiceSessions * avgSessionMinutes).toLocaleString()} 分钟）
                </span>
              </div>
              <input
                type="range"
                min={0.5}
                max={20}
                step={0.5}
                value={avgSessionMinutes}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setAvgSessionMinutes(Number(e.target.value));
                }}
                className="w-full accent-[#0071E3]"
              />
            </div>
            <div>
              <div className="flex justify-between mb-1">
                <span className="text-[#515154]">系统设定与多轮语音缓存复用</span>
                <span className="font-mono-tabular font-semibold text-indigo-600">{cacheHitPct}%</span>
              </div>
              <input
                type="range"
                min={0}
                max={90}
                step={5}
                value={cacheHitPct}
                onChange={(e) => {
                  setActiveScenarioId("custom");
                  setCacheHitPct(Number(e.target.value));
                }}
                className="w-full accent-indigo-600"
              />
            </div>
          </div>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead>
              <tr className="border-b border-black/[0.06] text-[11px] uppercase tracking-wider text-[#86868B]">
                <th className="pb-2.5">{simModality === "realtime_voice" ? "语音架构 / 模型方案" : "对比模型 (纯文本/编程轨)"}</th>
                <th className="pb-2.5">{simModality === "realtime_voice" ? "每分钟通话成本" : "每千次调用成本"}</th>
                <th className="pb-2.5">预估日账单</th>
                <th className="pb-2.5">预估月度实付 (30天)</th>
                <th className="pb-2.5">缓存每月净省</th>
                <th className="pb-2.5">参考首响 / 速率</th>
                <th className="pb-2.5 text-right">建议分配 TPM</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.05] font-mono-tabular">
              {costRows.slice(0, 14).map((row) => (
                <tr key={row.model_name} className={row.tier === "local_edge" ? "bg-emerald-50/40" : ""}>
                  <td className="py-2.5 font-sans font-medium text-[#1D1D1F]">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span>{row.model_name}</span>
                      {row.tier === "local_edge" ? (
                        row.is_deployed ? (
                          <span className="rounded-full bg-emerald-500/12 px-2 py-0.5 text-[10px] text-emerald-700">本机运行中</span>
                        ) : (
                          <span className="rounded-full bg-black/[0.06] px-2 py-0.5 text-[10px] text-[#86868B]">本机未运行 · 省费对比参考</span>
                        )
                      ) : row.tier === "cascaded_pipeline" ? (
                        <span className="rounded-full bg-indigo-500/10 px-2 py-0.5 text-[10px] text-indigo-700">级联替代参考</span>
                      ) : row.is_deployed ? (
                        <span className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10px] text-[#0071E3]">当前订阅已部署</span>
                      ) : (
                        <span className="rounded-full bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-800">目录参考单价</span>
                      )}
                      {row.fit_badge && (
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] ${
                            row.is_long_context ? "bg-amber-500/15 text-amber-900 font-semibold" : "bg-[#F5F5F7] text-[#515154]"
                          }`}
                        >
                          {row.fit_badge}
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="py-2.5">
                    {simModality === "realtime_voice" && typeof row.cost_per_minute_usd === "number"
                      ? `$${row.cost_per_minute_usd.toFixed(3)} / min`
                      : `$${row.per_1k_calls_usd.toFixed(2)}`}
                  </td>
                  <td className="py-2.5">${row.daily_cost_usd.toFixed(2)}</td>
                  <td className="py-2.5 font-semibold text-[#1D1D1F]">${row.monthly_cost_usd.toLocaleString()}</td>
                  <td className="py-2.5 text-emerald-600 font-medium">省 ${row.monthly_cache_savings_usd.toLocaleString()}</td>
                  <td className="py-2.5 text-[#515154]">
                    {row.reference_ttft_ms}ms · {row.reference_output_tps} tok/s
                  </td>
                  <td className="py-2.5 text-right text-[#515154]">
                    {row.required_peak_tpm > 0 ? `${Math.max(10, Math.ceil(row.required_peak_tpm / 1000))}K TPM` : "本机算力免配额"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      )}
    </div>
  );
};
