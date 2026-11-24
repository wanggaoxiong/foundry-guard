import React, { useMemo, useState } from "react";
import { BarChart3, List, PieChart, TrendingUp } from "lucide-react";
import { formatNumber, formatUsd } from "../lib/api";
import type { ModelBreakdownRow, PulseSummary, TimeSeriesBucket } from "../types/api";
import { HelpTip } from "./ActionPrimitives";

const SLICE_PALETTE = ["#0071E3", "#10B981", "#6366F1", "#F59E0B", "#1D1D1F", "#EC4899", "#14B8A6"];

interface ShareSlice {
  id: string;
  label: string;
  sublabel: string;
  cost_usd: number;
  tokens: number;
  calls: number;
  badge?: string;
}

/**
 * 1. 24-Hour 3-Path Interactive Trend Chart (Area Line <-> Stacked Bar, Tokens / Cost / Calls)
 */
export const TrendTimeSeriesCard: React.FC<{
  buckets: TimeSeriesBucket[];
}> = ({ buckets }) => {
  const [chartType, setChartType] = useState<"area" | "bar">("area");
  const [metric, setMetric] = useState<"tokens" | "cost" | "calls">("tokens");
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const getVals = (b: TimeSeriesBucket) => {
    if (metric === "cost") {
      return { direct: b.direct_cost_usd, builtin: b.builtin_cost_usd, external: b.external_cost_usd, total: b.total_cost_usd };
    }
    if (metric === "calls") {
      return { direct: b.direct_calls, builtin: b.builtin_calls, external: b.external_calls, total: b.total_calls };
    }
    return { direct: b.direct_tokens, builtin: b.builtin_tokens, external: b.external_tokens, total: b.total_tokens };
  };

  const maxVal = useMemo(() => {
    const m = Math.max(...buckets.map((b) => getVals(b).total), 0);
    return m > 0 ? m * 1.12 : 1;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buckets, metric]);

  const formatMetric = (v: number) => {
    if (metric === "cost") return formatUsd(v);
    if (metric === "calls") return `${Math.round(v)} calls`;
    return `${formatNumber(Math.round(v))} tok`;
  };

  const W = 720;
  const H = 190;
  const PAD_L = 12;
  const PAD_R = 12;
  const PAD_T = 14;
  const PAD_B = 26;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;
  const stepX = buckets.length > 1 ? plotW / (buckets.length - 1) : plotW;

  const buildPath = (extractor: (b: TimeSeriesBucket) => number, closeArea: boolean) => {
    if (buckets.length === 0) return "";
    const pts = buckets.map((b, i) => {
      const x = PAD_L + i * stepX;
      const y = PAD_T + plotH - (extractor(b) / maxVal) * plotH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    if (!closeArea) return `M ${pts.join(" L ")}`;
    const firstX = PAD_L.toFixed(1);
    const lastX = (PAD_L + (buckets.length - 1) * stepX).toFixed(1);
    const baseY = (PAD_T + plotH).toFixed(1);
    return `M ${firstX},${baseY} L ${pts.join(" L ")} L ${lastX},${baseY} Z`;
  };

  const hovered = hoverIdx !== null ? buckets[hoverIdx] : null;
  const hoveredVals = hovered ? getVals(hovered) : null;

  return (
    <div className="apple-card p-6 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
            24h 全景三路时序趋势分析
            <HelpTip
              term="24h 分时趋势与异常尖峰定位"
              what="按小时汇总云端直连旁路（翠绿）、内置网关（科技蓝）与远端独立网关（琥珀）的波动曲线，快速识别非工作时段的突发盗刷尖峰。"
            />
          </h3>
          <p className="text-[12px] text-[#86868B]">支持面积趋势线与分时堆叠柱状图一键切换，鼠标悬停查看每小时三路精确构成</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
            {(
              [
                ["tokens", "Token 吞吐"],
                ["cost", "美元成本 ($)"],
                ["calls", "请求频次"],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setMetric(k)}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  metric === k ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => setChartType("area")}
              className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-medium ${
                chartType === "area" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
              }`}
            >
              <TrendingUp className="h-3 w-3" /> 趋势线
            </button>
            <button
              type="button"
              onClick={() => setChartType("bar")}
              className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 font-medium ${
                chartType === "bar" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
              }`}
            >
              <BarChart3 className="h-3 w-3" /> 分时柱状
            </button>
          </div>
        </div>
      </div>

      {/* Legend & Live Hover Readout */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono-tabular">
        <div className="flex flex-wrap items-center gap-4">
          <span className="inline-flex items-center gap-1.5 text-[#1D1D1F]">
            <span className="h-2.5 w-2.5 rounded-full bg-emerald-500" /> 云端直连旁路
          </span>
          <span className="inline-flex items-center gap-1.5 text-[#1D1D1F]">
            <span className="h-2.5 w-2.5 rounded-full bg-[#0071E3]" /> 内置受控网关 (:8787)
          </span>
          <span className="inline-flex items-center gap-1.5 text-[#1D1D1F]">
            <span className="h-2.5 w-2.5 rounded-full bg-amber-500" /> 远端 LiteLLM/NewAPI
          </span>
        </div>

        {hovered && hoveredVals ? (
          <div className="rounded-full bg-[#1D1D1F] px-3 py-1 text-white">
            UTC {hovered.label} · 合计 {formatMetric(hoveredVals.total)} (直连 {formatMetric(hoveredVals.direct)} / 内置 {formatMetric(hoveredVals.builtin)} / 远端 {formatMetric(hoveredVals.external)})
          </div>
        ) : (
          <span className="text-[#86868B]">悬停图表任意时段查看分路明细</span>
        )}
      </div>

      {/* Crisp Responsive SVG Canvas */}
      <div className="relative w-full overflow-hidden">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-48 select-none" onMouseLeave={() => setHoverIdx(null)}>
          <defs>
            <linearGradient id="gradTotal" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#0071E3" stopOpacity="0.20" />
              <stop offset="100%" stopColor="#0071E3" stopOpacity="0.0" />
            </linearGradient>
            <linearGradient id="gradDirect" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#10B981" stopOpacity="0.22" />
              <stop offset="100%" stopColor="#10B981" stopOpacity="0.0" />
            </linearGradient>
          </defs>

          {/* Subtle Horizontal Gridlines */}
          {[0.25, 0.5, 0.75, 1].map((ratio) => {
            const gy = PAD_T + plotH * ratio;
            return <line key={ratio} x1={PAD_L} y1={gy} x2={W - PAD_R} y2={gy} stroke="rgba(0,0,0,0.05)" strokeDasharray="3 3" />;
          })}

          {chartType === "area" ? (
            <>
              <path d={buildPath((b) => getVals(b).total, true)} fill="url(#gradTotal)" />
              <path d={buildPath((b) => getVals(b).direct, true)} fill="url(#gradDirect)" />
              <path d={buildPath((b) => getVals(b).builtin, false)} fill="none" stroke="#0071E3" strokeWidth="2.2" strokeLinecap="round" />
              <path d={buildPath((b) => getVals(b).direct, false)} fill="none" stroke="#10B981" strokeWidth="2.2" strokeLinecap="round" />
              <path d={buildPath((b) => getVals(b).external, false)} fill="none" stroke="#F59E0B" strokeWidth="2" strokeDasharray="4 2" />
            </>
          ) : (
            buckets.map((b, i) => {
              const v = getVals(b);
              const bw = Math.max(8, (plotW / Math.max(1, buckets.length)) * 0.62);
              const cx = PAD_L + i * stepX - bw / 2;
              const hDirect = (v.direct / maxVal) * plotH;
              const hBuiltin = (v.builtin / maxVal) * plotH;
              const hExt = (v.external / maxVal) * plotH;
              const yDirect = PAD_T + plotH - hDirect;
              const yBuiltin = yDirect - hBuiltin;
              const yExt = yBuiltin - hExt;
              return (
                <g key={b.hour_key}>
                  {hDirect > 0 && <rect x={cx} y={yDirect} width={bw} height={Math.max(2, hDirect)} rx={2} fill="#10B981" />}
                  {hBuiltin > 0 && <rect x={cx} y={yBuiltin} width={bw} height={Math.max(2, hBuiltin)} rx={2} fill="#0071E3" />}
                  {hExt > 0 && <rect x={cx} y={yExt} width={bw} height={Math.max(2, hExt)} rx={2} fill="#F59E0B" />}
                </g>
              );
            })
          )}

          {/* Hover Crosshair & X-Axis Labels */}
          {buckets.map((b, i) => {
            const x = PAD_L + i * stepX;
            const showTick = i % 4 === 0 || i === buckets.length - 1;
            return (
              <g key={b.hour_key}>
                {hoverIdx === i && (
                  <>
                    <line x1={x} y1={PAD_T} x2={x} y2={PAD_T + plotH} stroke="#1D1D1F" strokeOpacity="0.25" strokeWidth="1" />
                    <circle
                      cx={x}
                      cy={PAD_T + plotH - (getVals(b).total / maxVal) * plotH}
                      r={4}
                      fill="#1D1D1F"
                      stroke="#FFFFFF"
                      strokeWidth="1.5"
                    />
                  </>
                )}
                {showTick && (
                  <text x={x} y={H - 6} textAnchor="middle" className="fill-[#86868B] text-[10px] font-mono-tabular">
                    {b.label}
                  </text>
                )}
                <rect
                  x={x - stepX / 2}
                  y={0}
                  width={stepX}
                  height={H}
                  fill="transparent"
                  className="cursor-crosshair"
                  onMouseEnter={() => setHoverIdx(i)}
                />
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
};

/**
 * 2. Multi-Dimension Cost & Identity Attribution Card (Donut Pie <-> Horizontal Bar <-> Table)
 * Solves the right-hand attribution gap by uniting all 3 paths across Callers, Regions, Models, Paths & Subscriptions!
 */
export const MultiDimensionBreakdownCard: React.FC<{
  pulse: PulseSummary;
}> = ({ pulse }) => {
  const [dimension, setDimension] = useState<"caller" | "region" | "model" | "path" | "account">("caller");
  const [visual, setVisual] = useState<"donut" | "bar" | "list">("donut");
  const [hoverSlice, setHoverSlice] = useState<string | null>(null);

  const slices: ShareSlice[] = useMemo(() => {
    if (dimension === "region") {
      return pulse.by_region.map((r) => ({
        id: r.region,
        label: r.region,
        sublabel: `直连 ${r.direct_calls ?? 0} · 网关 ${r.gateway_calls ?? r.calls}`,
        cost_usd: r.cost_usd,
        tokens: r.tokens ?? 0,
        calls: r.calls,
      }));
    }
    if (dimension === "model") {
      return (pulse.by_model || []).map((m) => ({
        id: m.model_name,
        label: m.model_name,
        sublabel: `Cache Read ${formatNumber(m.cache_read_tokens)}`,
        cost_usd: m.cost_usd,
        tokens: m.total_tokens,
        calls: m.calls,
      }));
    }
    if (dimension === "path" && pulse.three_path_sources) {
      const s = pulse.three_path_sources;
      return [
        {
          id: "direct",
          label: "路径 1 · 云端直连旁路",
          sublabel: "Azure Monitor 零侵入捕获",
          cost_usd: s.azure_monitor_direct.cost_usd,
          tokens: s.azure_monitor_direct.total_tokens,
          calls: s.azure_monitor_direct.calls,
        },
        {
          id: "builtin",
          label: "路径 2 · 内置网关 (:8787)",
          sublabel: "毫秒级 5W1H 受控代理",
          cost_usd: s.builtin_gateway.cost_usd,
          tokens: s.builtin_gateway.tokens,
          calls: s.builtin_gateway.calls,
        },
        {
          id: "external",
          label: "路径 3 · 远端 LiteLLM/NewAPI",
          sublabel: "跨网轮询 + Webhook",
          cost_usd: s.external_gateways.cost_usd,
          tokens: s.external_gateways.tokens,
          calls: s.external_gateways.calls,
        },
      ].filter((x) => x.calls > 0 || x.tokens > 0);
    }
    if (dimension === "account") {
      return (pulse.by_account_sub || []).map((a) => ({
        id: a.label,
        label: a.label,
        sublabel: "多账号 / 订阅分摊对账",
        cost_usd: a.cost_usd,
        tokens: a.tokens,
        calls: a.calls,
      }));
    }
    return pulse.top_callers.map((c) => ({
      id: c.principal_email,
      label: c.principal_email,
      sublabel: c.team,
      cost_usd: c.cost_usd,
      tokens: c.tokens,
      calls: c.calls,
      badge: c.source_type === "azure_monitor_direct" ? "未过网关" : undefined,
    }));
  }, [dimension, pulse]);

  const totalMetric = useMemo(() => {
    const sumCost = slices.reduce((acc, s) => acc + s.cost_usd, 0);
    const sumTok = slices.reduce((acc, s) => acc + s.tokens, 0);
    return { sumCost, sumTok, useTokensAsWeight: sumCost <= 0 && sumTok > 0 };
  }, [slices]);

  const activeHovered = slices.find((s) => s.id === hoverSlice) || null;
  const R = 58;
  const CIRC = 2 * Math.PI * R;

  return (
    <div className="apple-card p-6 flex flex-col justify-between space-y-4">
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              全景归因与成本分布（含云端直连合流）
              <HelpTip
                term="三路合流归因说明"
                what="已将「云端直连旁路（如未过网关的 Codex -sts）」、「内置网关」与「远端网关」统一去重合算。直连旁路流量按所属 Foundry 资源自动归集。"
              />
            </h3>
            <p className="text-[12px] text-[#86868B]">自由切换统计维度与环形饼图 / 柱状图 / 明细表</p>
          </div>

          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px] shrink-0">
            <button
              type="button"
              onClick={() => setVisual("donut")}
              title="环形饼图"
              className={`rounded-lg p-1.5 ${visual === "donut" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#86868B]"}`}
            >
              <PieChart className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setVisual("bar")}
              title="横向对比柱状图"
              className={`rounded-lg p-1.5 ${visual === "bar" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#86868B]"}`}
            >
              <BarChart3 className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setVisual("list")}
              title="精确数字列表"
              className={`rounded-lg p-1.5 ${visual === "list" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#86868B]"}`}
            >
              <List className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {/* 5-Dimension Selector Pills */}
        <div className="flex flex-wrap gap-1">
          {(
            [
              ["caller", "身份/来源"],
              ["region", "Region 区域"],
              ["model", "模型家族"],
              ["path", "三路通道"],
              ["account", "账号/订阅"],
            ] as const
          ).map(([dKey, lbl]) => (
            <button
              key={dKey}
              type="button"
              onClick={() => {
                setDimension(dKey);
                setHoverSlice(null);
              }}
              className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium transition ${
                dimension === dKey ? "bg-[#1D1D1F] text-white" : "bg-[#F5F5F7] text-[#515154] hover:bg-black/10"
              }`}
            >
              {lbl}
            </button>
          ))}
        </div>

        {slices.length === 0 ? (
          <div className="rounded-xl bg-[#F5F5F7]/70 p-6 text-center text-[12px] text-[#86868B]">
            当前筛选范围内暂无调用分布数据。
          </div>
        ) : visual === "donut" ? (
          <div className="space-y-4 pt-1">
            {/* Interactive Apple-Style SVG Donut */}
            <div className="relative mx-auto flex h-44 w-44 items-center justify-center">
              <svg viewBox="0 0 150 150" className="h-full w-full -rotate-90">
                <circle cx="75" cy="75" r={R} fill="none" stroke="#F5F5F7" strokeWidth="18" />
                {(() => {
                  let offsetAcc = 0;
                  const denom = Math.max(
                    0.000001,
                    totalMetric.useTokensAsWeight ? totalMetric.sumTok : totalMetric.sumCost
                  );
                  return slices.map((s, idx) => {
                    const weight = totalMetric.useTokensAsWeight ? s.tokens : s.cost_usd;
                    const frac = Math.max(0, weight / denom);
                    const segLen = frac * CIRC;
                    const dashOffset = -offsetAcc;
                    offsetAcc += segLen;
                    const isHovered = hoverSlice === s.id;
                    return (
                      <circle
                        key={s.id}
                        cx="75"
                        cy="75"
                        r={R}
                        fill="none"
                        stroke={SLICE_PALETTE[idx % SLICE_PALETTE.length]}
                        strokeWidth={isHovered ? 22 : 18}
                        strokeDasharray={`${Math.max(1, segLen - 1.5)} ${CIRC}`}
                        strokeDashoffset={dashOffset}
                        className="cursor-pointer transition-all duration-200"
                        onMouseEnter={() => setHoverSlice(s.id)}
                        onMouseLeave={() => setHoverSlice(null)}
                      />
                    );
                  });
                })()}
              </svg>
              <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center px-4">
                <div className="text-[10px] text-[#86868B] truncate max-w-28">
                  {activeHovered ? activeHovered.label.replace("⚡ 云端直连旁路 · ", "") : "24h 合计"}
                </div>
                <div className="text-[16px] font-semibold font-mono-tabular text-[#1D1D1F]">
                  {formatUsd(activeHovered ? activeHovered.cost_usd : totalMetric.sumCost)}
                </div>
                <div className="text-[10px] font-mono-tabular text-[#515154]">
                  {activeHovered
                    ? `${Math.round(
                        ((totalMetric.useTokensAsWeight ? activeHovered.tokens : activeHovered.cost_usd) /
                          Math.max(0.000001, totalMetric.useTokensAsWeight ? totalMetric.sumTok : totalMetric.sumCost)) *
                          100
                      )}% · ${activeHovered.calls} calls`
                    : `${formatNumber(totalMetric.sumTok)} tok`}
                </div>
              </div>
            </div>

            {/* Compact Interactive Legend */}
            <div className="space-y-1.5 max-h-48 overflow-y-auto pr-1">
              {slices.map((s, idx) => {
                const denom = Math.max(0.000001, totalMetric.useTokensAsWeight ? totalMetric.sumTok : totalMetric.sumCost);
                const pct = (((totalMetric.useTokensAsWeight ? s.tokens : s.cost_usd) / denom) * 100).toFixed(1);
                return (
                  <div
                    key={s.id}
                    onMouseEnter={() => setHoverSlice(s.id)}
                    onMouseLeave={() => setHoverSlice(null)}
                    className={`flex items-center justify-between rounded-xl px-2.5 py-1.5 text-[12px] transition ${
                      hoverSlice === s.id ? "bg-[#F5F5F7]" : ""
                    }`}
                  >
                    <div className="flex items-center gap-2 min-w-0 pr-2">
                      <span
                        className="h-2.5 w-2.5 shrink-0 rounded-full"
                        style={{ backgroundColor: SLICE_PALETTE[idx % SLICE_PALETTE.length] }}
                      />
                      <div className="truncate">
                        <span className="font-medium text-[#1D1D1F]">{s.label}</span>
                        {s.badge && (
                          <span className="ml-1.5 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[9px] font-semibold text-emerald-800">
                            {s.badge}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="shrink-0 text-right font-mono-tabular text-[11px]">
                      <span className="font-semibold text-[#1D1D1F]">{formatUsd(s.cost_usd)}</span>
                      <span className="ml-1.5 text-[#86868B]">({pct}%)</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        ) : visual === "bar" ? (
          /* Horizontal Bar Ranking View */
          <div className="space-y-3 pt-1 max-h-80 overflow-y-auto pr-1">
            {(() => {
              const maxBar = Math.max(
                ...slices.map((s) => (totalMetric.useTokensAsWeight ? s.tokens : s.cost_usd)),
                0.0001
              );
              return slices.map((s, idx) => {
                const val = totalMetric.useTokensAsWeight ? s.tokens : s.cost_usd;
                const widthPct = Math.max(4, (val / maxBar) * 100);
                return (
                  <div key={s.id} className="space-y-1">
                    <div className="flex items-center justify-between text-[12px]">
                      <span className="font-medium text-[#1D1D1F] truncate pr-2">{s.label}</span>
                      <span className="font-mono-tabular text-[11px] font-semibold shrink-0">
                        {formatUsd(s.cost_usd)} · {formatNumber(s.tokens)} tok ({s.calls})
                      </span>
                    </div>
                    <div className="h-2.5 w-full rounded-full bg-[#F5F5F7] overflow-hidden">
                      <div
                        className="h-full rounded-full transition-all duration-300"
                        style={{
                          width: `${widthPct}%`,
                          backgroundColor: SLICE_PALETTE[idx % SLICE_PALETTE.length],
                        }}
                      />
                    </div>
                  </div>
                );
              });
            })()}
          </div>
        ) : (
          /* Clean Tabular List View */
          <div className="divide-y divide-black/[0.05] max-h-80 overflow-y-auto pr-1">
            {slices.map((s) => (
              <div key={s.id} className="flex items-center justify-between py-2.5">
                <div className="min-w-0 pr-2">
                  <div className="text-[12px] font-medium text-[#1D1D1F] truncate">{s.label}</div>
                  <div className="text-[11px] text-[#86868B] truncate">
                    {s.sublabel} · {s.calls} calls
                  </div>
                </div>
                <div className="text-right font-mono-tabular shrink-0">
                  <div className="text-[12px] font-semibold text-[#1D1D1F]">{formatUsd(s.cost_usd)}</div>
                  <div className="text-[10px] text-[#86868B]">{formatNumber(s.tokens)} tok</div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Always-Visible Compact Region Summary Footer */}
      <div className="border-t border-black/[0.06] pt-3">
        <div className="text-[11px] font-medium text-[#86868B] mb-1.5">Foundry Region 全景成本汇总（网关 + 云端直连）</div>
        <div className="space-y-1">
          {pulse.by_region.map((r) => (
            <div key={r.region} className="flex items-center justify-between text-[11px] font-mono-tabular">
              <span className="text-[#515154]">
                {r.region} <span className="text-[#86868B]">(直连 {r.direct_calls ?? 0} / 网关 {r.gateway_calls ?? r.calls})</span>
              </span>
              <span className="font-semibold text-[#1D1D1F]">
                {r.calls} calls · {formatNumber(r.tokens ?? 0)} tok · {formatUsd(r.cost_usd)}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

/**
 * 3. 4D Token Breakdown Card with Summary Bar <-> Per-Model Stacked Column/Bar Switcher
 */
export const Model4DBreakdownCard: React.FC<{
  window24h: PulseSummary["window_24h"];
  byModel: ModelBreakdownRow[];
}> = ({ window24h: w, byModel }) => {
  const [mode, setMode] = useState<"summary" | "models">("summary");
  const total4d = Math.max(1, w.uncached_input_tokens + w.cache_read_tokens + w.cache_write_tokens + w.output_tokens);

  return (
    <div className="apple-card p-6 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
            4D Token 缓存与模型计费结构拆解
            <HelpTip
              term="四维 (4D) Token 全量统计"
              what="合并统计所选通道的 Uncached Input（原价）、Cache Read（享约 90% 折扣）、Cache Write（构建写）与 Output（含推理）。"
            />
          </h3>
          <p className="text-[12px] text-[#86868B]">可切换查看全局四维比例或各模型的四维堆叠柱状对比</p>
        </div>

        <div className="flex items-center gap-2">
          <span className="text-[12px] font-mono-tabular text-[#515154]">Total {formatNumber(w.total_tokens)} tokens</span>
          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => setMode("summary")}
              className={`rounded-lg px-2.5 py-1 font-medium ${mode === "summary" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"}`}
            >
              全局比例
            </button>
            <button
              type="button"
              onClick={() => setMode("models")}
              className={`rounded-lg px-2.5 py-1 font-medium ${mode === "models" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"}`}
            >
              按模型柱状图
            </button>
          </div>
        </div>
      </div>

      {mode === "summary" ? (
        <>
          <div className="flex h-3.5 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
            <div style={{ width: `${(w.uncached_input_tokens / total4d) * 100}%` }} className="bg-[#1D1D1F] transition-all" title="Uncached Input" />
            <div style={{ width: `${(w.cache_read_tokens / total4d) * 100}%` }} className="bg-indigo-500 transition-all" title="Cache Read" />
            <div style={{ width: `${(w.cache_write_tokens / total4d) * 100}%` }} className="bg-amber-500 transition-all" title="Cache Write" />
            <div style={{ width: `${(w.output_tokens / total4d) * 100}%` }} className="bg-[#0071E3] transition-all" title="Output" />
          </div>

          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                <span className="h-2 w-2 rounded-full bg-[#1D1D1F]" /> Uncached Input (原价)
              </div>
              <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.uncached_input_tokens)}</div>
            </div>
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                <span className="h-2 w-2 rounded-full bg-indigo-500" /> Cache Read (省 ~90%)
              </div>
              <div className="mt-1 text-[16px] font-semibold font-mono-tabular text-indigo-600">{formatNumber(w.cache_read_tokens)}</div>
            </div>
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                <span className="h-2 w-2 rounded-full bg-amber-500" /> Cache Write (构建写)
              </div>
              <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.cache_write_tokens)}</div>
            </div>
            <div className="rounded-xl bg-[#F5F5F7]/70 p-3">
              <div className="flex items-center gap-1.5 text-[11px] text-[#86868B]">
                <span className="h-2 w-2 rounded-full bg-[#0071E3]" /> Output + Reasoning
              </div>
              <div className="mt-1 text-[16px] font-semibold font-mono-tabular">{formatNumber(w.output_tokens)}</div>
            </div>
          </div>
        </>
      ) : (
        <div className="space-y-3 pt-1">
          {byModel.length === 0 ? (
            <div className="text-[12px] text-[#86868B]">暂无模型级分拆记录。</div>
          ) : (
            (() => {
              const maxModTok = Math.max(...byModel.map((m) => m.total_tokens), 1);
              return byModel.map((m) => (
                <div key={m.model_name} className="space-y-1">
                  <div className="flex flex-wrap items-center justify-between text-[12px]">
                    <span className="font-semibold text-[#1D1D1F]">{m.model_name}</span>
                    <span className="font-mono-tabular text-[11px] text-[#515154]">
                      In {formatNumber(m.uncached_input_tokens)} · CacheRead {formatNumber(m.cache_read_tokens)} · Out {formatNumber(m.output_tokens)} ·{" "}
                      <strong>{formatUsd(m.cost_usd)}</strong>
                    </span>
                  </div>
                  <div className="flex h-3 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
                    <div style={{ width: `${(m.uncached_input_tokens / maxModTok) * 100}%` }} className="bg-[#1D1D1F]" title="Uncached Input" />
                    <div style={{ width: `${(m.cache_read_tokens / maxModTok) * 100}%` }} className="bg-indigo-500" title="Cache Read" />
                    <div style={{ width: `${(m.cache_write_tokens / maxModTok) * 100}%` }} className="bg-amber-500" title="Cache Write" />
                    <div style={{ width: `${(m.output_tokens / maxModTok) * 100}%` }} className="bg-[#0071E3]" title="Output" />
                  </div>
                </div>
              ));
            })()
          )}
        </div>
      )}
    </div>
  );
};
