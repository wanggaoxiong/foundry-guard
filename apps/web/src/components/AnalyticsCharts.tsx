import React, { useMemo, useState } from "react";
import { BarChart3, Calculator, Check, ChevronDown, ChevronUp, List, PieChart, SlidersHorizontal, TrendingUp } from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type { ModelBreakdownRow, PathFilter, PulseSummary, TimeSeriesBucket, TimeSeriesMeta } from "../types/api";
import { ActionButton, EstimateBadge, HelpTip } from "./ActionPrimitives";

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

const PATH_LABEL_MAP: Record<PathFilter, string> = {
  all: "全景四路合流",
  direct: "路径 1 · 云端直连旁路",
  builtin: "路径 2 · 内置受控网关 (:8787)",
  litellm: "路径 3 · LiteLLM 代理网关",
  newapi: "路径 4 · NewAPI 渠道网关",
  external: "远端代理合流 (LiteLLM/NewAPI)",
};

export function formatStepPillLabel(stepMins: number): string {
  if (stepMins < 60) return `${stepMins}m`;
  if (stepMins === 60) return "1h";
  if (stepMins < 1440) return `${Math.round(stepMins / 60)}h`;
  if (stepMins === 1440) return "1d";
  if (stepMins === 10080) return "1w";
  if (stepMins >= 43200) return "1mo";
  return `${Math.round(stepMins / 1440)}d`;
}

export function formatBucketClock(
  bucketIso?: string | null,
  fallbackLabel?: string,
  useLocalTz = true,
  showDate = false,
  stepMinutes = 60
): string {
  if (!bucketIso) return fallbackLabel || "--:--";
  const dt = new Date(bucketIso);
  if (Number.isNaN(dt.getTime())) return fallbackLabel || "--:--";
  if (!useLocalTz) {
    const yy = dt.getUTCFullYear();
    const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
    const dd = String(dt.getUTCDate()).padStart(2, "0");
    const hh = String(dt.getUTCHours()).padStart(2, "0");
    const mi = String(dt.getUTCMinutes()).padStart(2, "0");
    if (stepMinutes >= 43200) return `${yy}-${mm}`;
    if (stepMinutes >= 1440) return `${mm}-${dd}`;
    return showDate ? `${mm}-${dd} ${hh}:${mi}` : `${hh}:${mi}`;
  }
  const yy = dt.getFullYear();
  const mm = String(dt.getMonth() + 1).padStart(2, "0");
  const dd = String(dt.getDate()).padStart(2, "0");
  const hh = String(dt.getHours()).padStart(2, "0");
  const mi = String(dt.getMinutes()).padStart(2, "0");
  if (stepMinutes >= 43200) return `${yy}-${mm}`;
  if (stepMinutes >= 1440) return `${mm}-${dd}`;
  return showDate ? `${mm}-${dd} ${hh}:${mi}` : `${hh}:${mi}`;
}

/**
 * Layer 2 Focal Point: Calibrated Time-Series Chart with Y-Axis Scale, Peak Callout, Reference Summary Strip & Local Timezone
 */
export const TrendTimeSeriesCard: React.FC<{
  buckets: TimeSeriesBucket[];
  meta?: TimeSeriesMeta;
  window24h: PulseSummary["window_24h"];
  pathFilter: PathFilter;
  useLocalTz: boolean;
  selectedStepMinutes?: number | null;
  onSelectStepMinutes?: (sm: number | null) => void;
}> = ({ buckets, meta, window24h: w, pathFilter, useLocalTz, selectedStepMinutes = null, onSelectStepMinutes }) => {
  const [chartType, setChartType] = useState<"area" | "bar">("area");
  const [metric, setMetric] = useState<"cost" | "tokens" | "calls">("tokens");
  const [seriesMode, setSeriesMode] = useState<"four_d" | "paths">("four_d");
  const [hiddenSeries, setHiddenSeries] = useState<Set<string>>(new Set());
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const showDateInTick = (meta?.window_hours || 24) > 24;
  // Calls metric doesn't decompose into 4D token categories, so it naturally uses path series
  const effectiveSeriesMode = metric === "calls" ? "paths" : seriesMode;

  interface SeriesDef {
    key: string;
    label: string;
    shortLabel: string;
    color: string;
    dashed?: string;
    getVal: (b: TimeSeriesBucket) => number;
  }

  const seriesDefs: SeriesDef[] = useMemo(() => {
    if (effectiveSeriesMode === "four_d") {
      return [
        {
          key: "uncached_in",
          label: "Input (未命中)",
          shortLabel: "In",
          color: "#1D1D1F",
          getVal: (b) => (metric === "cost" ? b.input_cost_usd ?? 0 : b.uncached_input_tokens ?? 0),
        },
        {
          key: "cache_read",
          label: "Cache Read",
          shortLabel: "C-Read",
          color: "#6366F1",
          getVal: (b) => (metric === "cost" ? b.cache_read_cost_usd ?? 0 : b.cache_read_tokens ?? 0),
        },
        {
          key: "cache_write",
          label: "Cache Write",
          shortLabel: "C-Write",
          color: "#F59E0B",
          dashed: "4 2",
          // Both TTL tiers (short 5m/30m + long 1h/12h) are stacked into the single Cache Write dimension
          getVal: (b) =>
            metric === "cost"
              ? (b.cache_write_cost_usd ?? 0) + (b.cache_write_long_cost_usd ?? 0)
              : (b.cache_write_tokens ?? 0) + (b.cache_write_long_tokens ?? 0),
        },
        {
          key: "output",
          label: "Output 输出",
          shortLabel: "Out",
          color: "#0071E3",
          getVal: (b) => (metric === "cost" ? b.output_cost_usd ?? 0 : b.output_tokens ?? 0),
        },
      ];
    }

    const allPathDefs: Array<SeriesDef & { showWhen: boolean }> = [
      {
        key: "direct",
        label: "云端直连 (Monitor)",
        shortLabel: "直连",
        color: "#10B981",
        showWhen: pathFilter === "all" || pathFilter === "direct",
        getVal: (b) => (metric === "cost" ? b.direct_cost_usd : metric === "calls" ? b.direct_calls : b.direct_tokens),
      },
      {
        key: "builtin",
        label: "内置网关 (:8787)",
        shortLabel: ":8787",
        color: "#0071E3",
        showWhen: pathFilter === "all" || pathFilter === "builtin",
        getVal: (b) => (metric === "cost" ? b.builtin_cost_usd : metric === "calls" ? b.builtin_calls : b.builtin_tokens),
      },
      {
        key: "litellm",
        label: "LiteLLM 代理",
        shortLabel: "LiteLLM",
        color: "#F59E0B",
        dashed: "4 2",
        showWhen: pathFilter === "all" || pathFilter === "litellm" || pathFilter === "external",
        getVal: (b) =>
          metric === "cost" ? b.litellm_cost_usd ?? 0 : metric === "calls" ? b.litellm_calls ?? 0 : b.litellm_tokens ?? 0,
      },
      {
        key: "newapi",
        label: "NewAPI 渠道",
        shortLabel: "NewAPI",
        color: "#8B5CF6",
        dashed: "2 2",
        showWhen: pathFilter === "all" || pathFilter === "newapi" || pathFilter === "external",
        getVal: (b) =>
          metric === "cost" ? b.newapi_cost_usd ?? 0 : metric === "calls" ? b.newapi_calls ?? 0 : b.newapi_tokens ?? 0,
      },
    ];
    return allPathDefs.filter((d) => d.showWhen);
  }, [effectiveSeriesMode, metric, pathFilter]);

  const activeSeries = useMemo(() => {
    const visible = seriesDefs.filter((s) => !hiddenSeries.has(s.key));
    return visible.length > 0 ? visible : seriesDefs;
  }, [hiddenSeries, seriesDefs]);

  const toggleSeriesKey = (key: string) => {
    setHiddenSeries((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        const remaining = seriesDefs.filter((s) => s.key !== key && !next.has(s.key));
        if (remaining.length >= 1) {
          next.add(key);
        }
      }
      return next;
    });
  };

  const getVisibleTotal = (b: TimeSeriesBucket) => activeSeries.reduce((acc, s) => acc + s.getVal(b), 0);

  const seriesTotalsMap = useMemo(() => {
    const m: Record<string, number> = {};
    for (const s of seriesDefs) {
      m[s.key] = buckets.reduce((acc, b) => acc + s.getVal(b), 0);
    }
    return m;
  }, [buckets, seriesDefs]);

  const { rawPeak, peakIdx, yCeiling } = useMemo(() => {
    let maxV = 0;
    let pIdx = -1;
    buckets.forEach((b, i) => {
      const v = getVisibleTotal(b);
      if (v > maxV) {
        maxV = v;
        pIdx = i;
      }
    });
    let ceil = maxV > 0 ? maxV * 1.15 : metric === "cost" ? 1 : metric === "calls" ? 10 : 1000;
    if (metric === "calls" && ceil < 4) ceil = 4;
    return { rawPeak: maxV, peakIdx: pIdx, yCeiling: ceil };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buckets, metric, activeSeries]);

  const formatMetricCompact = (v: number) => {
    if (metric === "cost") {
      if (v === 0) return "$0";
      return v >= 1 ? `$${v.toFixed(2)}` : v >= 0.01 ? `$${v.toFixed(3)}` : `$${v.toFixed(4)}`;
    }
    if (metric === "calls") return `${Math.round(v)}`;
    return formatNumber(Math.round(v));
  };

  const formatMetricFull = (v: number) => {
    if (metric === "cost") return formatUsd(v);
    if (metric === "calls") return `${Math.round(v)} calls`;
    return `${formatNumber(Math.round(v))} tok`;
  };

  // Reference summary values
  const periodSum = useMemo(() => {
    if (metric === "cost") return formatUsd(w.total_cost_usd);
    if (metric === "calls") return `${w.total_requests} calls`;
    return `${formatNumber(w.total_tokens)} tok`;
  }, [metric, w]);

  const avgPerSlot = useMemo(() => {
    const cnt = Math.max(1, buckets.length);
    if (metric === "cost") return formatUsd(w.total_cost_usd / cnt);
    if (metric === "calls") return `${(w.total_requests / cnt).toFixed(1)} calls`;
    return `${formatNumber(Math.round(w.total_tokens / cnt))} tok`;
  }, [buckets.length, metric, w]);

  const peakBucket = peakIdx >= 0 ? buckets[peakIdx] : null;
  const effStepMins = meta?.step_minutes || 60;
  const stepUnitLabel = `每 ${formatStepPillLabel(effStepMins)}`;
  const availSteps = meta?.available_steps && meta.available_steps.length > 0 ? meta.available_steps : [effStepMins];

  const W = 760;
  const H = 216;
  const PAD_L = 56;
  const PAD_R = 18;
  const PAD_T = 22;
  const PAD_B = 28;
  const plotW = W - PAD_L - PAD_R;
  const plotH = H - PAD_T - PAD_B;
  const stepX = buckets.length > 1 ? plotW / (buckets.length - 1) : plotW;

  const buildPath = (extractor: (b: TimeSeriesBucket) => number, closeArea: boolean) => {
    if (buckets.length === 0) return "";
    const pts = buckets.map((b, i) => {
      const x = PAD_L + i * stepX;
      const y = PAD_T + plotH - (extractor(b) / yCeiling) * plotH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    if (!closeArea) return `M ${pts.join(" L ")}`;
    const firstX = PAD_L.toFixed(1);
    const lastX = (PAD_L + (buckets.length - 1) * stepX).toFixed(1);
    const baseY = (PAD_T + plotH).toFixed(1);
    return `M ${firstX},${baseY} L ${pts.join(" L ")} L ${lastX},${baseY} Z`;
  };

  const hovered = hoverIdx !== null ? buckets[hoverIdx] : null;

  const activeStrokeColor = activeSeries[0]?.color || "#0071E3";

  return (
    <div className="apple-card p-6 space-y-4">
      {/* Header Row: Context Title + 4D/Path Dimension Switcher + Metric & Chart Switchers */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              时序趋势与参考标尺 · {PATH_LABEL_MAP[pathFilter]}
              <HelpTip
                term="四维构成拆解 & 点击图例智能重标定"
                what="默认按 Input(未命中) / Cache Read / Cache Write / Output 四维细分展示；点击下方任一图例胶囊即可临时隐藏该维度（例如隐藏百万级 Cache Read 后，Y 轴会自动缩放到原价 Input 与 Output 量级，让细微波动一目了然）。"
              />
            </h3>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px] text-[#86868B]">
            <span>
              当前粒度：{stepUnitLabel}聚合 · 时区：{useLocalTz ? "本地时间" : "UTC"}
            </span>
            {onSelectStepMinutes && availSteps.length > 1 && (
              <div className="inline-flex flex-wrap items-center gap-0.5 rounded-lg bg-[#F5F5F7] p-0.5 font-mono-tabular text-[11px]">
                <button
                  type="button"
                  onClick={() => onSelectStepMinutes(null)}
                  className={`rounded-md px-2 py-0.5 transition ${
                    selectedStepMinutes === null ? "bg-white text-[#1D1D1F] font-semibold shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                  }`}
                >
                  自动
                </button>
                {availSteps.map((st) => (
                  <button
                    key={st}
                    type="button"
                    onClick={() => onSelectStepMinutes(st)}
                    className={`rounded-md px-2 py-0.5 transition ${
                      selectedStepMinutes === st ? "bg-white text-[#1D1D1F] font-semibold shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                    }`}
                  >
                    {formatStepPillLabel(st)}
                  </button>
                ))}
              </div>
            )}
            {effStepMins < 15 && (pathFilter === "all" || pathFilter === "direct") && (
              <span className="text-[11px] text-[#86868B]">
                (注：云端直连按 Azure 15m 桶对齐，受控网关精确到分钟)
              </span>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {metric !== "calls" && (
            <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => {
                  setSeriesMode("four_d");
                  setHiddenSeries(new Set());
                }}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  effectiveSeriesMode === "four_d" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                }`}
              >
                四维拆解 (4D)
              </button>
              <button
                type="button"
                onClick={() => {
                  setSeriesMode("paths");
                  setHiddenSeries(new Set());
                }}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  effectiveSeriesMode === "paths" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
                }`}
              >
                四路通道
              </button>
            </div>
          )}

          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11px]">
            {(
              [
                ["tokens", "Token 吞吐"],
                ["cost", "美元实付 ($)"],
                ["calls", "请求频次"],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => {
                  setMetric(k);
                  setHiddenSeries(new Set());
                }}
                className={`rounded-lg px-2.5 py-1 font-medium transition ${
                  metric === k ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154] hover:text-[#1D1D1F]"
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
              <TrendingUp className="h-3 w-3" /> 面积趋势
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

      {/* Explicit Numeric Reference Strip + Inline 4D Sub-Counts */}
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 rounded-2xl bg-[#F5F5F7]/80 p-3">
        <div className="rounded-xl bg-white px-3.5 py-2.5 border border-black/[0.04]">
          <div className="text-[11px] text-[#86868B]">
            当前视角成本 / 缓存省
            <EstimateBadge />
          </div>
          <div className="mt-0.5 flex items-baseline gap-2 tabular-nums">
            <span className="text-[18px] font-semibold text-[#1D1D1F]">{formatUsd(w.total_cost_usd)}</span>
            {w.cache_savings_usd > 0 ? (
              <span className="text-[11px] font-medium text-indigo-600">省 {formatUsd(w.cache_savings_usd)}</span>
            ) : (
              <span className="text-[11px] text-[#86868B]">命中 {w.cache_hit_rate_pct}%</span>
            )}
          </div>
        </div>

        <div className="rounded-xl bg-white px-3.5 py-2.5 border border-black/[0.04]">
          <div className="text-[11px] text-[#86868B]">区间合计 ({metric === "cost" ? "金额" : metric === "calls" ? "请求" : "四维吞吐"})</div>
          <div className="mt-0.5 flex flex-wrap items-baseline gap-x-2 gap-y-0.5 font-mono-tabular">
            <span className="text-[18px] font-semibold text-[#1D1D1F]">{periodSum}</span>
            <span className="text-[11px] text-[#86868B] whitespace-nowrap">{w.total_requests} 有效请求</span>
            {(w.empty_probes_excluded || 0) > 0 && (
              <span className="text-[11px] text-[#86868B] whitespace-nowrap">· 已剥离 {w.empty_probes_excluded} 空探针</span>
            )}
          </div>
          <div className="mt-0.5 font-mono-tabular text-[11px] text-[#86868B] truncate">
            In {formatNumber(w.uncached_input_tokens)} · CR {formatNumber(w.cache_read_tokens)} · CW {formatNumber(w.cache_write_tokens + (w.cache_write_long_tokens ?? 0))} · Out {formatNumber(w.output_tokens)}
          </div>
        </div>

        <div className="rounded-xl bg-white px-3.5 py-2.5 border border-black/[0.04]">
          <div className="text-[11px] text-[#86868B]">最高可见峰值 · {stepUnitLabel}均值</div>
          <div className="mt-0.5 flex items-baseline gap-1.5 font-mono-tabular">
            <span className="text-[16px] font-semibold text-[#0071E3]">
              {rawPeak > 0 ? formatMetricFull(rawPeak) : "—"}
            </span>
          </div>
          <div className="mt-0.5 font-mono-tabular text-[11px] text-[#86868B] truncate">
            {peakBucket && rawPeak > 0
              ? `@ ${formatBucketClock(peakBucket.bucket_iso, peakBucket.label, useLocalTz, showDateInTick, effStepMins)} · 均 ${avgPerSlot}`
              : `均 ${avgPerSlot}`}
          </div>
        </div>

        <div className="rounded-xl bg-white px-3.5 py-2.5 border border-black/[0.04]">
          <div className="text-[11px] text-[#86868B]">该路径越权阻断 / 告警</div>
          <div className="mt-0.5 flex items-baseline gap-2 font-mono-tabular">
            <span className={`text-[18px] font-semibold ${w.blocked_or_error_count > 0 ? "text-amber-600" : "text-[#1D1D1F]"}`}>
              {w.blocked_or_error_count}
            </span>
            <span className="text-[11px] text-[#86868B]">阻断 · {w.alerts_triggered} 告警</span>
          </div>
        </div>
      </div>

      {/* Interactive Click-to-Hide Series Legend Pills & Live Hover Readout */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono-tabular">
        <div className="flex flex-wrap items-center gap-1.5">
          {seriesDefs.map((s) => {
            const isHidden = hiddenSeries.has(s.key) && activeSeries.some((a) => a.key !== s.key);
            const sumVal = seriesTotalsMap[s.key] || 0;
            return (
              <button
                key={s.key}
                type="button"
                onClick={() => toggleSeriesKey(s.key)}
                title={isHidden ? `点击恢复显示「${s.label}」` : `点击隐藏「${s.label}」并自动重标定 Y 轴`}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 transition ${
                  isHidden
                    ? "border-black/[0.06] bg-[#F5F5F7]/50 text-[#86868B] opacity-50 line-through"
                    : "border-black/[0.08] bg-white text-[#1D1D1F] shadow-2xs hover:bg-[#F5F5F7]"
                }`}
              >
                <span className="h-2.5 w-2.5 rounded-full shrink-0" style={{ backgroundColor: s.color }} />
                <span className="font-sans font-medium">{s.label}</span>
                <span className="text-[11px] text-[#515154]">{formatMetricCompact(sumVal)}</span>
              </button>
            );
          })}
          {hiddenSeries.size > 0 && (
            <button
              type="button"
              onClick={() => setHiddenSeries(new Set())}
              className="rounded-full px-2 py-0.5 text-[11px] font-sans text-[#0071E3] hover:underline"
            >
              恢复全部维度
            </button>
          )}
        </div>

        {hovered ? (
          <div className="rounded-full bg-[#1D1D1F] px-3 py-1 text-white">
            {formatBucketClock(hovered.bucket_iso, hovered.label, useLocalTz, true, effStepMins)} · 合计{" "}
            {formatMetricFull(getVisibleTotal(hovered))} (
            {activeSeries.map((s) => `${s.shortLabel} ${formatMetricCompact(s.getVal(hovered))}`).join(" / ")})
          </div>
        ) : (
          <span className="text-[#86868B] font-sans">点击左侧图例可隐藏/重标定维度 · 悬停查看明细</span>
        )}
      </div>

      {/* Calibrated SVG Chart with Left Y-Axis Labels & Peak Callout */}
      <div className="relative w-full overflow-hidden">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-52 select-none" onMouseLeave={() => setHoverIdx(null)}>
          <defs>
            <linearGradient id="gradSingleActive" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={activeStrokeColor} stopOpacity="0.18" />
              <stop offset="100%" stopColor={activeStrokeColor} stopOpacity="0.0" />
            </linearGradient>
            <linearGradient id="gradPrimarySeries" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#6366F1" stopOpacity="0.14" />
              <stop offset="100%" stopColor="#6366F1" stopOpacity="0.0" />
            </linearGradient>
          </defs>

          {/* Calibrated Horizontal Gridlines + Left Y-Axis Numeric Ticks */}
          {[0, 0.25, 0.5, 0.75, 1].map((ratio) => {
            const gy = PAD_T + plotH * (1 - ratio);
            const tickVal = yCeiling * ratio;
            return (
              <g key={ratio}>
                <line
                  x1={PAD_L}
                  y1={gy}
                  x2={W - PAD_R}
                  y2={gy}
                  stroke={ratio === 0 ? "rgba(0,0,0,0.12)" : "rgba(0,0,0,0.06)"}
                  strokeDasharray={ratio === 0 ? undefined : "3 3"}
                />
                <text
                  x={PAD_L - 8}
                  y={gy + 3.5}
                  textAnchor="end"
                  className="fill-[#86868B] text-[11px] font-mono-tabular"
                >
                  {formatMetricCompact(tickVal)}
                </text>
              </g>
            );
          })}

          {chartType === "area" ? (
            <>
              <path
                d={buildPath((b) => getVisibleTotal(b), true)}
                fill={effectiveSeriesMode === "four_d" ? "url(#gradPrimarySeries)" : "url(#gradSingleActive)"}
              />
              {activeSeries.map((s) => (
                <path
                  key={s.key}
                  d={buildPath((b) => s.getVal(b), false)}
                  fill="none"
                  stroke={s.color}
                  strokeWidth="2.1"
                  strokeDasharray={s.dashed}
                  strokeLinecap="round"
                />
              ))}
            </>
          ) : (
            buckets.map((b, i) => {
              const bw = Math.max(8, (plotW / Math.max(1, buckets.length)) * 0.58);
              const cx = PAD_L + i * stepX - bw / 2;
              let cursorY = PAD_T + plotH;
              return (
                <g key={b.hour_key}>
                  {activeSeries.map((s) => {
                    const val = s.getVal(b);
                    const segH = (val / yCeiling) * plotH;
                    if (segH <= 0) return null;
                    cursorY -= segH;
                    return (
                      <rect
                        key={s.key}
                        x={cx}
                        y={cursorY}
                        width={bw}
                        height={Math.max(2, segH)}
                        rx={2.2}
                        fill={s.color}
                      />
                    );
                  })}
                </g>
              );
            })
          )}

          {/* Automatic Peak Value Reference Badge right on the canvas */}
          {peakIdx >= 0 && rawPeak > 0 && hoverIdx === null && (() => {
            const px = PAD_L + peakIdx * stepX;
            const py = PAD_T + plotH - (rawPeak / yCeiling) * plotH;
            const labelTxt = `峰值 ${formatMetricCompact(rawPeak)}`;
            const boxW = Math.max(58, labelTxt.length * 7.2);
            const clampedX = Math.min(Math.max(px - boxW / 2, PAD_L + 2), W - PAD_R - boxW - 2);
            const pillY = Math.max(2, py - 22);
            return (
              <g>
                <circle cx={px} cy={py} r={4} fill={activeStrokeColor} stroke="#FFFFFF" strokeWidth="1.5" />
                <rect x={clampedX} y={pillY} width={boxW} height={16} rx={8} fill="#1D1D1F" fillOpacity="0.88" />
                <text
                  x={clampedX + boxW / 2}
                  y={pillY + 11}
                  textAnchor="middle"
                  className="fill-white text-[11px] font-mono-tabular font-medium"
                >
                  {labelTxt}
                </text>
              </g>
            );
          })()}

          {/* Hover Crosshair & X-Axis Clock Ticks */}
          {buckets.map((b, i) => {
            const x = PAD_L + i * stepX;
            const stride = buckets.length <= 8 ? 1 : Math.max(2, Math.floor(buckets.length / 6));
            const showTick = i % stride === 0 || i === buckets.length - 1;
            return (
              <g key={b.hour_key}>
                {hoverIdx === i && (
                  <>
                    <line x1={x} y1={PAD_T} x2={x} y2={PAD_T + plotH} stroke="#1D1D1F" strokeOpacity="0.28" strokeWidth="1" />
                    <circle
                      cx={x}
                      cy={PAD_T + plotH - (getVisibleTotal(b) / yCeiling) * plotH}
                      r={4.5}
                      fill="#1D1D1F"
                      stroke="#FFFFFF"
                      strokeWidth="1.5"
                    />
                  </>
                )}
                {showTick && (
                  <text x={x} y={H - 7} textAnchor="middle" className="fill-[#86868B] text-[11px] font-mono-tabular">
                    {formatBucketClock(b.bucket_iso, b.label, useLocalTz, showDateInTick, effStepMins)}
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
 * Layer 3: Transparent 4D Model Billing & Live Unit-Price Calibration Matrix
 * Shows exact Input / Cache Read / Cache Write / Output quantities, sub-costs, unit rates ($/1M), rate provenance, and inline price calibration!
 */
export const Model4DBreakdownCard: React.FC<{
  window24h: PulseSummary["window_24h"];
  byModel: ModelBreakdownRow[];
  pathFilter: PathFilter;
  onRefreshPulse?: () => Promise<void>;
}> = ({ window24h: w, byModel, pathFilter, onRefreshPulse }) => {
  const [expandedModel, setExpandedModel] = useState<string | null>(null);
  const [editingRates, setEditingRates] = useState<{
    model_name: string;
    input_per_1m: string;
    cache_read_per_1m: string;
    cache_write_per_1m: string;
    cache_write_long_per_1m: string;
    output_per_1m: string;
    cliff_k: string;
    long_mult: string;
    long_out_mult: string;
  } | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);

  const wCacheWriteAll = w.cache_write_tokens + (w.cache_write_long_tokens ?? 0);
  const total4d = Math.max(1, w.uncached_input_tokens + w.cache_read_tokens + wCacheWriteAll + w.output_tokens);

  const openInspector = (m: ModelBreakdownRow) => {
    if (expandedModel === m.model_name) {
      setExpandedModel(null);
      setEditingRates(null);
      return;
    }
    setExpandedModel(m.model_name);
    const r = m.rates || {
      input_per_1m: 2.0,
      cache_read_per_1m: 0.2,
      cache_write_per_1m: 2.5,
      output_per_1m: 8.0,
      context_cliff_tokens: 0,
      long_context_multiplier: 1.0,
      rate_source: "catalog",
    };
    setEditingRates({
      model_name: m.model_name,
      input_per_1m: String(r.input_per_1m),
      cache_read_per_1m: String(r.cache_read_per_1m),
      cache_write_per_1m: String(r.cache_write_per_1m),
      cache_write_long_per_1m: String(r.cache_write_long_per_1m ?? 0),
      output_per_1m: String(r.output_per_1m),
      cliff_k: String(Math.round((r.context_cliff_tokens || 0) / 1000)),
      long_mult: String(r.long_context_multiplier || 1.0),
      long_out_mult: String(r.long_context_output_multiplier ?? 0),
    });
  };

  const saveModelRate = async () => {
    if (!editingRates) return;
    const cliffTok = Math.max(0, Math.round((Number(editingRates.cliff_k) || 0) * 1000));
    const longMult = Math.max(1.0, Number(editingRates.long_mult) || 1.0);
    await apiFetch("/api/v1/pricing", {
      method: "PUT",
      body: JSON.stringify({
        model_name: editingRates.model_name,
        input_per_1m: Math.max(0, Number(editingRates.input_per_1m) || 0),
        cache_read_per_1m: Math.max(0, Number(editingRates.cache_read_per_1m) || 0),
        cache_write_per_1m: Math.max(0, Number(editingRates.cache_write_per_1m) || 0),
        // 0 = long-tier (1h / 12h) writes are billed at the short write rate
        cache_write_long_per_1m: Math.max(0, Number(editingRates.cache_write_long_per_1m) || 0),
        output_per_1m: Math.max(0, Number(editingRates.output_per_1m) || 0),
        context_cliff_tokens: cliffTok,
        long_context_multiplier: cliffTok > 0 ? longMult : 1.0,
        // 0 = output multiplier derived from long_context_multiplier
        long_context_output_multiplier: cliffTok > 0 ? Math.min(10, Math.max(0, Number(editingRates.long_out_mult) || 0)) : 0,
      }),
    });
    setSavedNotice(`已更新 ${editingRates.model_name} 阶梯单价并重算账单`);
    if (onRefreshPulse) await onRefreshPulse();
    setTimeout(() => setSavedNotice(null), 2600);
  };

  const rateBadge = (src?: string) => {
    if (src === "custom") return { text: "已手动校准", cls: "bg-indigo-500/12 text-indigo-700" };
    if (src === "catalog") return { text: "内置参考单价", cls: "bg-emerald-500/12 text-emerald-800" };
    if (src === "family_ref") return { text: "同系单价匹配", cls: "bg-sky-500/12 text-sky-800" };
    return { text: "默认兜底估算", cls: "bg-amber-500/15 text-amber-800" };
  };

  return (
    <div className="apple-card p-6 space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
            模型四维 (4D) 透明计费明细与参考单价表 · {PATH_LABEL_MAP[pathFilter]}
            <HelpTip
              term="官方单笔长程阶梯规则 (272K / 200K)"
              what="按 OpenAI 与 Azure Foundry 官方定价定义：长程严格按「单次 API 请求的总 Input（未命中 + Cache Read）」独立判定（GPT-5.4/GPT-6 官方分界线为 272K，Claude 为 200K），绝非按多轮累计或均值判定。"
              basis="受控网关 (:8787 / LiteLLM / NewAPI) 逐笔精确判定；Azure Monitor 旁路结合单笔峰值 (Maximum) 精确区分标准档与长程笔数，确保计费 100% 准确。"
            />
          </h3>
          <p className="text-[12px] text-[#86868B] mt-0.5">
            点击任意模型行可展开精确计费算式，并支持按你们的企业专属折扣直接校准 $/1M 单价
          </p>
        </div>

        {savedNotice && (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-3 py-1 text-[11px] font-medium text-emerald-800">
            <Check className="h-3 w-3" /> {savedNotice}
          </span>
        )}
      </div>

      {/* Compact Global 4D Proportion Summary Bar */}
      <div className="space-y-2.5">
        <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-[#F5F5F7]">
          <div style={{ width: `${(w.uncached_input_tokens / total4d) * 100}%` }} className="bg-[#1D1D1F] transition-all" />
          <div style={{ width: `${(w.cache_read_tokens / total4d) * 100}%` }} className="bg-indigo-500 transition-all" />
          <div style={{ width: `${(wCacheWriteAll / total4d) * 100}%` }} className="bg-amber-500 transition-all" />
          <div style={{ width: `${(w.output_tokens / total4d) * 100}%` }} className="bg-[#0071E3] transition-all" />
        </div>

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 text-[12px]">
          <div className="flex items-center justify-between rounded-xl bg-[#F5F5F7]/70 px-3 py-2">
            <span className="inline-flex items-center gap-1.5 text-[#515154]">
              <span className="h-2 w-2 rounded-full bg-[#1D1D1F]" /> Input (未命中)
            </span>
            <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{formatNumber(w.uncached_input_tokens)}</span>
          </div>
          <div className="flex items-center justify-between rounded-xl bg-[#F5F5F7]/70 px-3 py-2">
            <span className="inline-flex items-center gap-1.5 text-[#515154]">
              <span className="h-2 w-2 rounded-full bg-indigo-500" /> Cache Read
            </span>
            <span className="font-mono-tabular font-semibold text-indigo-600">{formatNumber(w.cache_read_tokens)}</span>
          </div>
          <div className="flex items-center justify-between rounded-xl bg-[#F5F5F7]/70 px-3 py-2">
            <span className="inline-flex items-center gap-1.5 text-[#515154]">
              <span className="h-2 w-2 rounded-full bg-amber-500" /> Cache Write
            </span>
            <span
              className="font-mono-tabular font-semibold text-[#1D1D1F]"
              title={`短 (5m/30m) ${formatNumber(w.cache_write_tokens)} · 长 (1h/12h) ${formatNumber(w.cache_write_long_tokens ?? 0)}`}
            >
              {formatNumber(wCacheWriteAll)}
            </span>
          </div>
          <div className="flex items-center justify-between rounded-xl bg-[#F5F5F7]/70 px-3 py-2">
            <span className="inline-flex items-center gap-1.5 text-[#515154]">
              <span className="h-2 w-2 rounded-full bg-[#0071E3]" /> Output (含推理)
            </span>
            <span className="font-mono-tabular font-semibold text-[#0071E3]">{formatNumber(w.output_tokens)}</span>
          </div>
        </div>
      </div>

      {/* High-Clarity 4D Model Table */}
      {byModel.length === 0 ? (
        <div className="rounded-2xl bg-[#F5F5F7]/70 p-8 text-center text-[12px] text-[#86868B]">
          当前筛选路径与时间窗口内暂无模型调用消耗。
        </div>
      ) : (
        <div className="overflow-x-auto rounded-2xl border border-black/[0.06]">
          <table className="w-full text-left text-[12px]">
            <thead>
              <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/80 text-[11px] text-[#86868B]">
                <th className="px-4 py-2.5 font-medium">模型 & Foundry 资源归属</th>
                <th className="px-3 py-2.5 font-medium text-right">调用次数</th>
                <th className="px-3 py-2.5 font-medium text-right">Input (未命中)</th>
                <th className="px-3 py-2.5 font-medium text-right">Cache Read</th>
                <th className="px-3 py-2.5 font-medium text-right">
                  Cache Write
                  <HelpTip
                    term="为什么 GPT 系列 Cache Write (CW) 为 0？"
                    what="多数 GPT 部署采用免费自动前缀缓存（不收也不返回 CW，命中记入 Cache Read）。Anthropic Claude 的缓存写入分 5 分钟 / 1 小时两档；GPT-5.6+ / GPT-6.x 的显式缓存写入分 30 分钟 / 12 小时两档。主数字为短档 (5m/30m)，下方「长」行为长档 (1h/12h)，按各自单价计费。"
                  />
                </th>
                <th className="px-3 py-2.5 font-medium text-right">Output 输出</th>
                <th className="px-4 py-2.5 font-medium text-right">实付总额 · 单价依据</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.05] bg-white">
              {byModel.map((m) => {
                const r = m.rates || {
                  input_per_1m: 2.0,
                  cache_read_per_1m: 0.2,
                  cache_write_per_1m: 2.5,
                  output_per_1m: 8.0,
                  rate_source: "catalog",
                };
                const inCost = m.input_cost_usd ?? (m.uncached_input_tokens * r.input_per_1m) / 1_000_000;
                const crCost = m.cache_read_cost_usd ?? (m.cache_read_tokens * r.cache_read_per_1m) / 1_000_000;
                const cwCost = m.cache_write_cost_usd ?? (m.cache_write_tokens * r.cache_write_per_1m) / 1_000_000;
                const cwlTokens = m.cache_write_long_tokens ?? 0;
                const cwlRate =
                  r.cache_write_long_per_1m !== undefined && r.cache_write_long_per_1m > 0 ? r.cache_write_long_per_1m : r.cache_write_per_1m;
                const cwlCost = m.cache_write_long_cost_usd ?? (cwlTokens * cwlRate) / 1_000_000;
                const showCwl = cwlTokens > 0 || (r.cache_write_long_per_1m ?? 0) > 0;
                const outCost = m.output_cost_usd ?? (m.output_tokens * r.output_per_1m) / 1_000_000;
                const badge = rateBadge(r.rate_source);
                const isExp = expandedModel === m.model_name;

                return (
                  <React.Fragment key={m.model_name}>
                    <tr
                      onClick={() => openInspector(m)}
                      className={`cursor-pointer transition hover:bg-[#F5F5F7]/70 ${isExp ? "bg-[#F5F5F7]/60" : ""}`}
                    >
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-[#1D1D1F]">{m.model_name}</span>
                          {(m.paths || []).map((p) => (
                            <span
                              key={p}
                              className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                                p === "direct"
                                  ? "bg-emerald-500/12 text-emerald-800"
                                  : p === "builtin"
                                  ? "bg-[#0071E3]/10 text-[#0071E3]"
                                  : p === "newapi"
                                  ? "bg-violet-500/15 text-violet-900"
                                  : "bg-amber-500/15 text-amber-800"
                              }`}
                            >
                              {p === "direct"
                                ? "直连"
                                : p === "builtin"
                                ? "内置网关"
                                : p === "litellm"
                                ? "LiteLLM"
                                : p === "newapi"
                                ? "NewAPI"
                                : "远端网关"}
                            </span>
                          ))}
                          {m.pricing_tier_badge && (
                            <span
                              className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${
                                (m.long_context_calls || 0) > 0
                                  ? "bg-purple-500/15 text-purple-900"
                                  : m.pricing_tier_badge.includes("近")
                                  ? "bg-amber-500/15 text-amber-900"
                                  : "bg-[#F5F5F7] text-[#515154]"
                              }`}
                              title="自动识别长程上下文阶梯单价（如 Astra/GPT >272K 或 Claude >200K 跳档）"
                            >
                              {m.pricing_tier_badge}
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 text-[11px] text-[#86868B] font-mono-tabular truncate max-w-64">
                          {m.deployments && m.deployments.length > 0 ? m.deployments.join(" · ") : "跨区域聚合"}
                        </div>
                      </td>

                      <td className="px-3 py-3 text-right font-mono-tabular">
                        <div className="font-semibold text-[#1D1D1F]">{m.calls}</div>
                        {(m.zero_token_calls || 0) > 0 && (
                          <div className="text-[11px] text-[#86868B]" title="已从主调用数与趋势图中剥离 0-token 控制面同步/连接预检，不污染真实推理次数">
                            {m.total_tokens === 0 ? "0-tok 预检/探针" : `已剥离 ${m.zero_token_calls} 空探针`}
                          </div>
                        )}
                      </td>

                      <td className="px-3 py-3 text-right font-mono-tabular">
                        <div className="font-medium text-[#1D1D1F]">{formatNumber(m.uncached_input_tokens)}</div>
                        <div className="text-[11px] text-[#86868B]">
                          {formatUsd(inCost)} <span className="opacity-80">@ ${r.input_per_1m}/M</span>
                        </div>
                      </td>

                      <td className="px-3 py-3 text-right font-mono-tabular">
                        <div className={`font-medium ${m.cache_read_tokens > 0 ? "text-indigo-600" : "text-[#86868B]"}`}>
                          {formatNumber(m.cache_read_tokens)}
                        </div>
                        <div className="text-[11px] text-[#86868B]">
                          {formatUsd(crCost)} <span className="opacity-80">@ ${r.cache_read_per_1m}/M</span>
                        </div>
                      </td>

                      <td className="px-3 py-3 text-right font-mono-tabular">
                        <div className={`font-medium ${m.cache_write_tokens > 0 ? "text-amber-700" : "text-[#86868B]"}`}>
                          {formatNumber(m.cache_write_tokens)}
                        </div>
                        <div className="text-[11px] text-[#86868B]">
                          {formatUsd(cwCost)} <span className="opacity-80">@ ${r.cache_write_per_1m}/M</span>
                        </div>
                        {showCwl && (
                          <div
                            className={`text-[11px] ${cwlTokens > 0 ? "text-amber-700" : "text-[#86868B]"}`}
                            title={`长档缓存写入 (Claude 1h / OpenAI 12h)：${cwlTokens.toLocaleString()} tokens · ${formatUsd(cwlCost)}${
                              (r.cache_write_long_per_1m ?? 0) > 0 ? "" : "（未配置长档单价，按短档单价计）"
                            }`}
                          >
                            长 {formatNumber(cwlTokens)} <span className="opacity-80">@ ${cwlRate}/M</span>
                          </div>
                        )}
                      </td>

                      <td className="px-3 py-3 text-right font-mono-tabular">
                        <div className="font-medium text-[#0071E3]">{formatNumber(m.output_tokens)}</div>
                        <div className="text-[11px] text-[#86868B]">
                          {formatUsd(outCost)} <span className="opacity-80">@ ${r.output_per_1m}/M</span>
                        </div>
                      </td>

                      <td className="px-4 py-3 text-right font-mono-tabular">
                        <div className="flex items-center justify-end gap-1.5">
                          <span className="text-[13px] font-semibold text-[#1D1D1F]">{formatUsd(m.cost_usd)}</span>
                          {isExp ? (
                            <ChevronUp className="h-3.5 w-3.5 text-[#86868B]" />
                          ) : (
                            <ChevronDown className="h-3.5 w-3.5 text-[#86868B]" />
                          )}
                        </div>
                        <div className="mt-0.5 flex items-center justify-end gap-1">
                          <span className={`rounded px-1.5 py-0.5 font-sans text-[11px] font-medium ${badge.cls}`}>
                            {badge.text}
                          </span>
                        </div>
                      </td>
                    </tr>

                    {/* Expandable Exact Formula & Clean Single-Line Unit-Price Calibration Drawer */}
                    {isExp && editingRates && (
                      <tr className="bg-[#F5F5F7]/75">
                        <td colSpan={7} className="px-5 py-3.5">
                          <div className="space-y-2.5">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="inline-flex items-center gap-1.5 text-[12px] font-semibold text-[#1D1D1F]">
                                <Calculator className="h-3.5 w-3.5 text-[#0071E3]" /> {m.model_name} 精确四维计费算式核验
                              </div>
                              <div className="font-mono-tabular text-[11px] text-[#515154]">
                                ({m.uncached_input_tokens.toLocaleString()} × ${r.input_per_1m} +{" "}
                                {m.cache_read_tokens.toLocaleString()} × ${r.cache_read_per_1m} +{" "}
                                {m.cache_write_tokens.toLocaleString()} × ${r.cache_write_per_1m} +{" "}
                                {cwlTokens.toLocaleString()} × ${cwlRate} (长档写入) +{" "}
                                {m.output_tokens.toLocaleString()} × ${r.output_per_1m}) ÷ 1,000,000 ={" "}
                                <span className="font-semibold text-[#1D1D1F]">{formatUsd(m.cost_usd)}</span>
                                {(m.cache_savings_usd || 0) > 0 && (
                                  <span className="ml-2 text-indigo-600">（较无缓存原价已省 {formatUsd(m.cache_savings_usd || 0)}）</span>
                                )}
                              </div>
                            </div>

                            <div
                              onClick={(e) => e.stopPropagation()}
                              className="flex flex-wrap items-end justify-between gap-2 rounded-2xl border border-black/[0.06] bg-white px-3.5 py-2.5"
                            >
                              <div className="flex flex-wrap items-end gap-2">
                                <div className="flex items-center gap-1 text-[11px] font-medium text-[#515154] pb-1.5 mr-1">
                                  <SlidersHorizontal className="h-3.5 w-3.5 text-[#0071E3]" /> 校准单价 ($/1M)：
                                </div>
                                {(
                                  [
                                    ["input_per_1m", "Input"],
                                    ["cache_read_per_1m", "Cache Read"],
                                    ["cache_write_per_1m", "Cache Write 短 (5m/30m)"],
                                    ["cache_write_long_per_1m", "Cache Write 长 (1h/12h)"],
                                    ["output_per_1m", "Output"],
                                  ] as const
                                ).map(([field, lbl]) => (
                                  <label key={field} className="block">
                                    <span className="block text-[11px] text-[#86868B]">{lbl}</span>
                                    <input
                                      type="number"
                                      step="0.01"
                                      min="0"
                                      value={editingRates[field]}
                                      onChange={(e) => setEditingRates({ ...editingRates, [field]: e.target.value })}
                                      className="w-17 rounded-lg border border-black/12 bg-[#F5F5F7] px-2 py-1 text-[11px] font-mono-tabular"
                                    />
                                  </label>
                                ))}
                                <label className="block" title="单次请求输入超过该千 Token 数时自动切换长程高阶单价（官方 GPT 默认 272K，Claude 200K；填 0 代表不设跳档）">
                                  <span className="block text-[11px] text-purple-700 font-medium">单笔长程线(K)</span>
                                  <input
                                    type="number"
                                    step="1"
                                    min="0"
                                    value={editingRates.cliff_k}
                                    onChange={(e) => setEditingRates({ ...editingRates, cliff_k: e.target.value })}
                                    className="w-20 rounded-lg border border-purple-500/25 bg-purple-50/50 px-2 py-1 text-[11px] font-mono-tabular"
                                  />
                                </label>
                                <label className="block" title="单次请求跨越长程阈值后的输入/缓存单价倍率（如 2.0x 代表整笔输入翻倍、输出 1.5x）">
                                  <span className="block text-[11px] text-purple-700 font-medium">长程倍率</span>
                                  <input
                                    type="number"
                                    step="0.1"
                                    min="1"
                                    value={editingRates.long_mult}
                                    onChange={(e) => setEditingRates({ ...editingRates, long_mult: e.target.value })}
                                    className="w-15 rounded-lg border border-purple-500/25 bg-purple-50/50 px-2 py-1 text-[11px] font-mono-tabular"
                                  />
                                </label>
                                <label
                                  className="block"
                                  title="可选：单次请求跨越长程阈值后的输出单价倍率（如 gpt-6.3-astra 输入 2.0x、输出 1.5x）；填 0 代表按长程倍率自动推导"
                                >
                                  <span className="block text-[11px] text-purple-700 font-medium">输出长程倍率</span>
                                  <input
                                    type="number"
                                    step="0.1"
                                    min="0"
                                    value={editingRates.long_out_mult}
                                    onChange={(e) => setEditingRates({ ...editingRates, long_out_mult: e.target.value })}
                                    className="w-15 rounded-lg border border-purple-500/25 bg-purple-50/50 px-2 py-1 text-[11px] font-mono-tabular"
                                  />
                                </label>
                              </div>
                              <ActionButton
                                size="sm"
                                variant="primary"
                                label="保存单价并重算"
                                busyLabel="重算中..."
                                doneLabel="已校准"
                                onClick={saveModelRate}
                              />
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

/**
 * Layer 4 Left: Multi-Dimension Cost & Identity Attribution Card (Strictly Scoped to Active Path!)
 */
export const MultiDimensionBreakdownCard: React.FC<{
  pulse: PulseSummary;
  pathFilter: PathFilter;
}> = ({ pulse, pathFilter }) => {
  const [dimension, setDimension] = useState<"caller" | "region" | "model" | "account" | "path">("caller");
  const [visual, setVisual] = useState<"donut" | "bar" | "list">("donut");
  const [hoverSlice, setHoverSlice] = useState<string | null>(null);

  const slices: ShareSlice[] = useMemo(() => {
    if (dimension === "region") {
      return pulse.by_region.map((r) => ({
        id: r.region,
        label: r.region,
        sublabel:
          pathFilter === "direct"
            ? `云端直连 ${r.direct_calls ?? r.calls} calls`
            : pathFilter === "all"
            ? `直连 ${r.direct_calls ?? 0} · 网关 ${r.gateway_calls ?? 0}`
            : `受控网关 ${r.gateway_calls ?? r.calls} calls`,
        cost_usd: r.cost_usd,
        tokens: r.tokens ?? 0,
        calls: r.calls,
      }));
    }
    if (dimension === "model") {
      return (pulse.by_model || []).map((m) => ({
        id: m.model_name,
        label: m.model_name,
        sublabel: `In ${formatNumber(m.uncached_input_tokens)} · Out ${formatNumber(m.output_tokens)}`,
        cost_usd: m.cost_usd,
        tokens: m.total_tokens,
        calls: m.calls,
      }));
    }
    if (dimension === "path" && pulse.three_path_sources) {
      const s = pulse.three_path_sources;
      const allCandidates = [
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
      ];
      return allCandidates.filter(
        (x) => (pathFilter === "all" || x.id === pathFilter) && (x.calls > 0 || x.tokens > 0)
      );
    }
    if (dimension === "account") {
      return (pulse.by_account_sub || []).map((a) => ({
        id: a.label,
        label: a.label,
        sublabel: "账号 / 订阅分摊对账",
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
      badge: c.source_type === "azure_monitor_direct" ? "直连云端" : undefined,
    }));
  }, [dimension, pathFilter, pulse]);

  const totalMetric = useMemo(() => {
    const sumCost = slices.reduce((acc, s) => acc + s.cost_usd, 0);
    const sumTok = slices.reduce((acc, s) => acc + s.tokens, 0);
    return { sumCost, sumTok, useTokensAsWeight: sumCost <= 0 && sumTok > 0 };
  }, [slices]);

  const activeHovered = slices.find((s) => s.id === hoverSlice) || null;
  const R = 56;
  const CIRC = 2 * Math.PI * R;

  return (
    <div className="apple-card p-6 flex flex-col justify-between space-y-4">
      <div className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              身份、区域与订阅归因占比
              <HelpTip
                term="当前筛选视角归因构成"
                what="严格遵循上方选中的流量路径与时间窗口，支持按调用方、Region、模型或订阅切换饼图/柱状图。"
              />
            </h3>
            <p className="text-[12px] text-[#86868B]">{PATH_LABEL_MAP[pathFilter]}</p>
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

        <div className="flex flex-wrap gap-1">
          {(
            [
              ["caller", "身份/来源"],
              ["region", "Region 区域"],
              ["model", "模型占比"],
              ["account", "账号/订阅"],
              ["path", "三路通道"],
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
            当前筛选范围内暂无归因分布数据。
          </div>
        ) : visual === "donut" ? (
          <div className="space-y-4 pt-1">
            <div className="relative mx-auto flex h-40 w-40 items-center justify-center">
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
                        strokeDasharray={`${Math.max(1, segLen - 1.2)} ${CIRC}`}
                        strokeDashoffset={dashOffset}
                        className="cursor-pointer transition-all duration-200"
                        onMouseEnter={() => setHoverSlice(s.id)}
                        onMouseLeave={() => setHoverSlice(null)}
                      />
                    );
                  });
                })()}
              </svg>
              <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center px-3">
                <div className="text-[11px] text-[#86868B] truncate max-w-28">
                  {activeHovered ? activeHovered.label.replace("⚡ 云端直连旁路 · ", "") : "视角合计"}
                </div>
                <div className="text-[15px] font-semibold tabular-nums text-[#1D1D1F]" title="由 Foundry Guard 按价目表估算，非 Azure 账单">
                  {formatUsd(activeHovered ? activeHovered.cost_usd : totalMetric.sumCost)}
                </div>
                <div className="text-[11px] font-mono-tabular text-[#515154]">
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

            <div className="space-y-1.5 max-h-44 overflow-y-auto pr-1">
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
                          <span className="ml-1.5 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-800">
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
          <div className="space-y-3 pt-1 max-h-72 overflow-y-auto pr-1">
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
                    <div className="h-2 w-full rounded-full bg-[#F5F5F7] overflow-hidden">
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
          <div className="divide-y divide-black/[0.05] max-h-72 overflow-y-auto pr-1">
            {slices.map((s) => (
              <div key={s.id} className="flex items-center justify-between py-2">
                <div className="min-w-0 pr-2">
                  <div className="text-[12px] font-medium text-[#1D1D1F] truncate">{s.label}</div>
                  <div className="text-[11px] text-[#86868B] truncate">
                    {s.sublabel} · {s.calls} calls
                  </div>
                </div>
                <div className="text-right font-mono-tabular shrink-0">
                  <div className="text-[12px] font-semibold text-[#1D1D1F]">{formatUsd(s.cost_usd)}</div>
                  <div className="text-[11px] text-[#86868B]">{formatNumber(s.tokens)} tok</div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
