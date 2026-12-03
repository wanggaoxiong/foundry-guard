import React, { useEffect, useState } from "react";
import {
  Activity,
  ArrowRight,
  ChevronDown,
  ChevronUp,
  GitBranch,
  HelpCircle,
  ListOrdered,
  Server,
  ShieldCheck,
  X,
} from "lucide-react";
import { apiFetch, formatUsd } from "../lib/api";
import type { LiveTopologyData, PathFilter, PulseSummary, TabId } from "../types/api";
import { HelpTip } from "./ActionPrimitives";

/**
 * Header-Anchored `?` Capability Compass Popover:
 * Zero vertical space on the canvas — opens only when the user clicks the `?` compass button in the top bar.
 */
export const CapabilityCompassStrip: React.FC<{
  onNavigateTab: (tab: TabId) => void;
}> = ({ onNavigateTab }) => {
  const [open, setOpen] = useState(false);

  const domains: Array<{
    domain: string;
    title: string;
    desc: string;
    tab: TabId;
    icon: React.ComponentType<{ className?: string }>;
  }> = [
    {
      domain: "01 · 态势",
      title: "全景态势与流向图",
      desc: "动态 Flowchart 全链路监控与本机配置防线",
      tab: "pulse",
      icon: Activity,
    },
    {
      domain: "02 · 接入",
      title: "账号、网关与 Codex",
      desc: "Azure 多租户授权、LiteLLM/NewAPI 幂等安装与 Codex 下发",
      tab: "gateways",
      icon: Server,
    },
    {
      domain: "03 · 护栏",
      title: "模型配额、权限与熔断",
      desc: "跨区配额/测速、按订阅最小权限与告警自动归档",
      tab: "access",
      icon: ShieldCheck,
    },
    {
      domain: "04 · 一本账",
      title: "五维 4D 与 Copilot 专账",
      desc: "Input/Cache Read/Write/Output 精算、密钥寿命与 ACR 对账",
      tab: "ledger",
      icon: ListOrdered,
    },
  ];

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        title="查看平台四大能力域全景导览"
        className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] font-medium transition ${
          open
            ? "border-[#0071E3] bg-[#0071E3] text-white"
            : "border-black/10 bg-white/80 text-[#515154] hover:text-[#1D1D1F]"
        }`}
      >
        <HelpCircle className="h-3.5 w-3.5" />
        <span className="hidden sm:inline">导览</span>
      </button>

      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full z-50 mt-2 w-[340px] sm:w-[560px] max-sm:fixed max-sm:left-4 max-sm:right-4 max-sm:top-16 max-sm:w-auto rounded-3xl border border-black/10 bg-white p-4 shadow-2xl space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-[13px] font-semibold text-[#1D1D1F]">Foundry Guard 四大能力域快速导览</span>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-full p-1 text-[#86868B] hover:bg-[#F5F5F7] hover:text-[#1D1D1F]"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {domains.map((d) => {
                const Icon = d.icon;
                return (
                  <button
                    key={d.domain}
                    type="button"
                    onClick={() => {
                      onNavigateTab(d.tab);
                      setOpen(false);
                    }}
                    className="group rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/70 p-3 text-left transition hover:bg-white hover:border-[#0071E3]/35"
                  >
                    <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[#86868B]">
                      <span>{d.domain}</span>
                      <Icon className="h-3.5 w-3.5 text-[#0071E3]" />
                    </div>
                    <div className="mt-1 text-[12.5px] font-semibold text-[#1D1D1F] group-hover:text-[#0071E3] flex items-center gap-1">
                      {d.title} <ArrowRight className="h-3 w-3 opacity-0 group-hover:opacity-100 transition" />
                    </div>
                    <div className="mt-0.5 text-[11px] text-[#515154]">{d.desc}</div>
                  </button>
                );
              })}
            </div>
          </div>
        </>
      )}
    </div>
  );
};

/**
 * Interactive Animated SVG Live Flowchart:
 * Visualizes Client Sources -> 3 Governance/Telemetry Paths (+ SaaS Copilot) -> Real Azure Foundry Cloud Assets (+ ACR)
 * with directional Bezier curves and animated moving flow particles.
 */
export const LiveTopologyDiagram: React.FC<{
  pulse?: PulseSummary;
  windowHours: number;
  scopeKey?: string;
  activePathFilter: PathFilter;
  onSelectPath: (pf: PathFilter) => void;
  onNavigateTab: (tab: TabId) => void;
  onRefreshPulse?: () => Promise<void>;
}> = ({ pulse, windowHours, scopeKey = "all", activePathFilter, onSelectPath, onNavigateTab, onRefreshPulse }) => {
  const [topo, setTopo] = useState<LiveTopologyData | null>(null);
  const [expandedDiagram, setExpandedDiagram] = useState<boolean>(true);
  const [showFoldedClassic, setShowFoldedClassic] = useState<boolean>(false);
  const [selectedInfo, setSelectedInfo] = useState<{
    title: string;
    body?: string;
    badges?: string[];
    models?: Array<{ model_name: string; calls: number; cost_usd: number }>;
    actionTab?: TabId;
  } | null>(null);
  const reconciledWindowRef = React.useRef<string>("");

  const liveRefreshSig = `${windowHours}:${scopeKey}:${pulse?.window_24h.total_requests ?? 0}:${pulse?.window_24h.total_tokens ?? 0}:${pulse?.three_path_sources?.all_combined?.calls ?? 0}:${pulse?.monitor_synced_lookback_hours ?? 0}:${pulse?.cache_meta?.last_synced_at ?? ""}`;

  useEffect(() => {
    const sp = new URLSearchParams({ window_hours: String(windowHours) });
    if (scopeKey.startsWith("acct:")) sp.set("account_id", scopeKey.slice(5));
    if (scopeKey.startsWith("sub:")) sp.set("subscription_id", scopeKey.slice(4));
    void apiFetch<LiveTopologyData>(`/api/v1/topology/live?${sp.toString()}`)
      .then((freshTopo) => {
        setTopo(freshTopo);
        const topoDirect = freshTopo.paths.find((p) => p.id === "direct")?.calls || 0;
        const pulseMatchesWin = pulse?.window_hours === windowHours;
        const pulseDirect = pulseMatchesWin ? pulse?.three_path_sources?.azure_monitor_direct.calls || 0 : 0;
        const sig = `${scopeKey}:${windowHours}:${topoDirect}`;
        if (topoDirect > pulseDirect && onRefreshPulse && reconciledWindowRef.current !== sig) {
          reconciledWindowRef.current = sig;
          void onRefreshPulse();
        }
      })
      .catch(() => null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [windowHours, scopeKey, liveRefreshSig]);

  if (!topo) return null;

  const topoMatchesWin = topo.window_hours === windowHours;
  const pDirect = topoMatchesWin ? topo.paths.find((p) => p.id === "direct") : undefined;
  const pBuiltin = topoMatchesWin ? topo.paths.find((p) => p.id === "builtin") : undefined;
  const pLitellm = topoMatchesWin ? topo.paths.find((p) => p.id === "litellm") : undefined;
  const pNewapi = topoMatchesWin ? topo.paths.find((p) => p.id === "newapi") : undefined;
  const sLive = pulse?.window_hours === windowHours ? pulse?.three_path_sources : undefined;
  const directCalls = Math.max(sLive ? sLive.azure_monitor_direct.calls : 0, pDirect?.calls || 0);
  const directCost = Math.max(sLive ? sLive.azure_monitor_direct.cost_usd : 0, pDirect?.cost_usd || 0);
  const builtinCalls = Math.max(sLive ? sLive.builtin_gateway.calls : 0, pBuiltin?.calls || 0);
  const builtinCost = Math.max(sLive ? sLive.builtin_gateway.cost_usd : 0, pBuiltin?.cost_usd || 0);
  const litellmCalls = Math.max(sLive?.litellm_gateway ? sLive.litellm_gateway.calls : 0, pLitellm?.calls || 0);
  const litellmCost = Math.max(sLive?.litellm_gateway ? sLive.litellm_gateway.cost_usd : 0, pLitellm?.cost_usd || 0);
  const newapiCalls = Math.max(sLive?.newapi_gateway ? sLive.newapi_gateway.calls : 0, pNewapi?.calls || 0);
  const newapiCost = Math.max(sLive?.newapi_gateway ? sLive.newapi_gateway.cost_usd : 0, pNewapi?.cost_usd || 0);

  const foldedClassicTargets = topo.foundry_targets.filter((t) => t.is_classic_empty_openai);
  const visiblePool = showFoldedClassic
    ? topo.foundry_targets
    : topo.foundry_targets.filter((t) => !t.is_classic_empty_openai);
  const targets = (visiblePool.length > 0 ? visiblePool : topo.foundry_targets).slice(0, 4);

  // Pure Azure Foundry 4-Path SVG Coordinate System (980 x 292 — extra top breathing room & active model pills!)
  const bridgedDownstreamCalls = litellmCalls + newapiCalls;
  const pathNodes = [
    {
      id: "direct" as PathFilter,
      y: 34,
      cy: 58,
      color: "#10B981",
      title: "路径 1 · Azure Monitor",
      tag: "零侵入旁路 · 单笔峰值感知",
      calls: directCalls,
      cost: directCost,
      active: directCalls > 0,
      detail: pDirect?.how_it_works || "",
    },
    {
      id: "builtin" as PathFilter,
      y: 96,
      cy: 120,
      color: "#0071E3",
      title: "路径 2 · :8787 终端直连",
      tag:
        builtinCalls === 0 && bridgedDownstreamCalls > 0
          ? `直连 0 笔 · 正为下方网关免密桥接 ${bridgedDownstreamCalls} 笔`
          : "5W1H · 最小权限 · 长程精算",
      calls: builtinCalls,
      cost: builtinCost,
      active: builtinCalls > 0,
      detail: pBuiltin?.how_it_works || "",
    },
    {
      id: "litellm" as PathFilter,
      y: 158,
      cy: 182,
      color: "#F59E0B",
      title: "路径 3 · LiteLLM 代理网关",
      tag: "经 :8787 免密桥接 · 后端统一路由",
      calls: litellmCalls,
      cost: litellmCost,
      active: litellmCalls > 0,
      detail: pLitellm?.how_it_works || "",
    },
    {
      id: "newapi" as PathFilter,
      y: 220,
      cy: 244,
      color: "#8B5CF6",
      title: "路径 4 · NewAPI 渠道网关",
      tag: "经 :8787 免密桥接 · 多渠道门户分发",
      calls: newapiCalls,
      cost: newapiCost,
      active: newapiCalls > 0,
      detail: pNewapi?.how_it_works || "",
    },
  ];

  const baseTargets =
    targets.length > 0
      ? targets
      : [
          {
            id: "res-placeholder",
            name: "Azure Foundry 云资源",
            region: "eastus",
            deployments_count: 0,
            security_mode: "entra_rbac" as const,
            subscription_name: "",
            disable_local_auth: 1,
            window_calls: 0,
            window_cost_usd: 0,
            active_paths: [] as string[],
            active_models: [] as Array<{ model_name: string; calls: number; tokens: number; cost_usd: number }>,
          },
        ];

  // Adaptive vertical layout: active resources get generous 80px breathing room so metadata & model pill never collide!
  let runningY = 34;
  const gapY = baseTargets.length >= 4 ? 10 : 14;
  const targetSlots = baseTargets.map((ft) => {
    const hasActiveModels = (ft.active_models?.length || 0) > 0 || (ft.window_calls || 0) > 0;
    const h = hasActiveModels ? 80 : 52;
    const slot = {
      ...ft,
      y: runningY,
      h,
      cy: runningY + Math.round(h / 2),
    };
    runningY += h + gapY;
    return slot;
  });

  // Client -> 4 Foundry Paths curved edges
  const clientToPathEdges = [
    { d: "M 218 88 C 275 88, 285 58, 342 58", color: "#10B981", active: pathNodes[0].active || activePathFilter === "direct", dur: "2.6s" },
    { d: "M 218 88 C 275 88, 285 120, 342 120", color: "#0071E3", active: pathNodes[1].active || activePathFilter === "builtin", dur: "2.1s" },
    { d: "M 218 202 C 275 202, 285 120, 342 120", color: "#0071E3", active: pathNodes[1].active || activePathFilter === "builtin", dur: "2.4s" },
    { d: "M 218 202 C 275 202, 285 182, 342 182", color: "#F59E0B", active: pathNodes[2].active || activePathFilter === "litellm", dur: "2.8s" },
    { d: "M 218 202 C 275 202, 285 244, 342 244", color: "#8B5CF6", active: pathNodes[3].active || activePathFilter === "newapi", dur: "3.0s" },
  ];

  // Path -> Cloud Foundry Resource curved edges (Strictly highlights ONLY the target resources actually receiving traffic!)
  const pathToTargetEdges: Array<{ d: string; color: string; active: boolean; dur: string }> = [];
  pathNodes.forEach((pn, pIdx) => {
    targetSlots.forEach((ts, tIdx) => {
      const isFocused =
        activePathFilter === "all" ||
        activePathFilter === pn.id ||
        (activePathFilter === "external" && (pn.id === "litellm" || pn.id === "newapi"));
      const targetPaths = ts.active_paths || [];
      const hasResourceTrafficOnPath = targetPaths.includes(pn.id);
      pathToTargetEdges.push({
        d: `M 618 ${pn.cy} C 678 ${pn.cy}, 682 ${ts.cy}, 742 ${ts.cy}`,
        color: pn.color,
        active:
          isFocused &&
          pn.active &&
          (hasResourceTrafficOnPath ||
            (targetPaths.length === 0 && tIdx === 0 && !targetSlots.some((x) => (x.active_paths || []).includes(pn.id)))),
        dur: `${2.1 + pIdx * 0.3 + tIdx * 0.2}s`,
      });
    });
  });

  return (
    <div className="apple-card p-4 sm:p-5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <GitBranch className="h-4 w-4 text-[#0071E3]" />
          <h3 className="text-[14px] font-semibold text-[#1D1D1F]">Azure Foundry 全链路实时动态流向图</h3>
          <HelpTip
            term="四路独立采集与治理通道"
            what="纯粹聚焦 Azure Foundry 云端推理链路：路径 1 为 Azure Monitor 零侵入旁路，路径 2 为 :8787 受控反向代理，路径 3 为独立 LiteLLM 代理，路径 4 为独立 NewAPI 渠道门户（GitHub Copilot 属独立 SaaS 维度，已归入左侧「Copilot & ACR 专账」）。"
            tip="点击图中任一通道节点即可全局过滤下方卡片、趋势图与四维计费表。"
          />
          {activePathFilter !== "all" && (
            <button
              type="button"
              onClick={() => onSelectPath("all")}
              className="ml-2 rounded-full bg-[#1D1D1F] px-2.5 py-0.5 text-[10.5px] font-medium text-white"
            >
              过滤中: {activePathFilter} · 重置
            </button>
          )}
        </div>

        <div className="flex items-center gap-3 text-[11px]">
          <span className="hidden md:inline-flex items-center gap-3 text-[#86868B]">
            <span className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-[#10B981]" /> 流动粒子 = 活跃流量走向
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-0.5 w-3 border-t border-dashed border-[#86868B]" /> 虚线 = 待命通道
            </span>
          </span>
          <button
            type="button"
            onClick={() => setExpandedDiagram((v) => !v)}
            className="inline-flex items-center gap-1 rounded-full bg-[#F5F5F7] px-2.5 py-1 text-[11px] font-medium text-[#515154] hover:text-[#1D1D1F]"
          >
            {expandedDiagram ? (
              <>
                收起 <ChevronUp className="h-3 w-3" />
              </>
            ) : (
              <>
                展开流向图 <ChevronDown className="h-3 w-3" />
              </>
            )}
          </button>
        </div>
      </div>

      {expandedDiagram && (
        <div className="space-y-2.5">
          <div className="w-full overflow-x-auto rounded-2xl border border-black/[0.05] bg-gradient-to-b from-[#FBFBFC] to-[#F5F5F7]/70 px-2 pt-3 pb-2">
            <svg
              viewBox={`0 0 1050 ${Math.max(296, runningY + 10)}`}
              className="w-full min-w-[780px] h-auto select-none"
              role="img"
              aria-label="Foundry Guard 动态数据流向架构图"
            >
              <defs>
                <style>{`
                  @keyframes fgDashFlow {
                    to { stroke-dashoffset: -24; }
                  }
                  .fg-flow-active {
                    stroke-dasharray: 6 6;
                    animation: fgDashFlow 1.1s linear infinite;
                  }
                `}</style>
                <marker id="arrow-emerald" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#10B981" />
                </marker>
                <marker id="arrow-blue" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#0071E3" />
                </marker>
                <marker id="arrow-amber" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#F59E0B" />
                </marker>
                <marker id="arrow-violet" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#8B5CF6" />
                </marker>
                <marker id="arrow-muted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#C7C7CC" />
                </marker>
              </defs>

              {/* Column Headers */}
              <text x="24" y="20" fontSize="10.5" fontWeight="600" fill="#86868B">① 调用源 (Clients)</text>
              <text x="346" y="20" fontSize="10.5" fontWeight="600" fill="#86868B">② 四路采集与网关通道 (点击过滤)</text>
              <text x="746" y="20" fontSize="10.5" fontWeight="600" fill="#86868B">③ Foundry 资源与实际被调模型</text>

              {/* Directed Edges: Client -> Path */}
              {clientToPathEdges.map((edge, idx) => {
                const marker =
                  !edge.active
                    ? "url(#arrow-muted)"
                    : edge.color === "#10B981"
                    ? "url(#arrow-emerald)"
                    : edge.color === "#0071E3"
                    ? "url(#arrow-blue)"
                    : edge.color === "#F59E0B"
                    ? "url(#arrow-amber)"
                    : "url(#arrow-violet)";
                return (
                  <g key={`cp-${idx}`}>
                    <path
                      d={edge.d}
                      fill="none"
                      stroke={edge.active ? edge.color : "#D2D2D7"}
                      strokeWidth={edge.active ? 2 : 1.2}
                      strokeDasharray={edge.active ? undefined : "4 4"}
                      className={edge.active ? "fg-flow-active" : ""}
                      markerEnd={marker}
                      opacity={edge.active ? 0.92 : 0.55}
                    />
                    {edge.active && (
                      <circle r="3.5" fill={edge.color}>
                        <animateMotion dur={edge.dur} repeatCount="indefinite" path={edge.d} />
                      </circle>
                    )}
                  </g>
                );
              })}

              {/* Directed Edges: Path -> Cloud Foundry Targets */}
              {pathToTargetEdges.map((edge, idx) => {
                const marker =
                  !edge.active
                    ? "url(#arrow-muted)"
                    : edge.color === "#10B981"
                    ? "url(#arrow-emerald)"
                    : edge.color === "#0071E3"
                    ? "url(#arrow-blue)"
                    : edge.color === "#F59E0B"
                    ? "url(#arrow-amber)"
                    : "url(#arrow-violet)";
                return (
                  <g key={`pt-${idx}`}>
                    <path
                      d={edge.d}
                      fill="none"
                      stroke={edge.active ? edge.color : "#D2D2D7"}
                      strokeWidth={edge.active ? 2 : 1.15}
                      strokeDasharray={edge.active ? undefined : "4 4"}
                      className={edge.active ? "fg-flow-active" : ""}
                      markerEnd={marker}
                      opacity={edge.active ? 0.88 : 0.45}
                    />
                    {edge.active && (
                      <circle r="3.5" fill={edge.color}>
                        <animateMotion dur={edge.dur} repeatCount="indefinite" path={edge.d} />
                      </circle>
                    )}
                  </g>
                );
              })}

              {/* LEFT COLUMN NODES: Client Tools */}
              <g
                className="cursor-pointer"
                onClick={() =>
                  setSelectedInfo({
                    title: "Codex App / Codex CLI",
                    body: topo.clients[0]?.desc || "既可零改动直连 Azure Foundry（走路径 1），也可指向 :8787/v1 享受最小权限与秒级熔断（走路径 2）。",
                    actionTab: "codex",
                  })
                }
              >
                <rect
                  x="18"
                  y="58"
                  width="200"
                  height="60"
                  rx="14"
                  fill="#FFFFFF"
                  stroke={directCalls > 0 || builtinCalls > 0 ? "#10B981" : "#E5E5EA"}
                  strokeWidth={directCalls > 0 || builtinCalls > 0 ? "1.6" : "1.2"}
                />
                <circle cx="36" cy="80" r="4" fill="#0071E3" />
                <text x="48" y="84" fontSize="12" fontWeight="600" fill="#1D1D1F">Codex CLI / App</text>
                <text x="36" y="102" fontSize="10" fill="#86868B">直连微软云 或 :8787 受控代理</text>
              </g>

              <g
                className="cursor-pointer"
                onClick={() =>
                  setSelectedInfo({
                    title: "Claude Code / Cursor / 业务 SDK",
                    body: topo.clients[1]?.desc || "后端微服务与多团队门户可分别经由 LiteLLM 代理（路径 3）或 NewAPI 渠道（路径 4）接入。",
                    actionTab: "gateways",
                  })
                }
              >
                <rect
                  x="18"
                  y="172"
                  width="200"
                  height="60"
                  rx="14"
                  fill="#FFFFFF"
                  stroke={litellmCalls > 0 || newapiCalls > 0 ? "#F59E0B" : "#E5E5EA"}
                  strokeWidth={litellmCalls > 0 || newapiCalls > 0 ? "1.6" : "1.2"}
                />
                <circle cx="36" cy="194" r="4" fill="#F59E0B" />
                <text x="48" y="198" fontSize="12" fontWeight="600" fill="#1D1D1F">Claude / IDE / 业务系统</text>
                <text x="36" y="216" fontSize="10" fill="#86868B">LiteLLM 代理 · NewAPI 门户分发</text>
              </g>

              {/* CENTER COLUMN NODES: 4 Distinct Foundry Paths */}
              {pathNodes.map((pn) => {
                const selected = activePathFilter === pn.id;
                return (
                  <g
                    key={pn.id}
                    className="cursor-pointer"
                    onClick={() => {
                      onSelectPath(selected ? "all" : pn.id);
                      setSelectedInfo({ title: pn.title, body: pn.detail });
                    }}
                  >
                    <rect
                      x="342"
                      y={pn.y}
                      width="276"
                      height="48"
                      rx="13"
                      fill={selected ? "#1D1D1F" : "#FFFFFF"}
                      stroke={selected ? "#1D1D1F" : pn.active ? pn.color : "#E5E5EA"}
                      strokeWidth={selected || pn.active ? "1.8" : "1.2"}
                    />
                    <circle cx="360" cy={pn.y + 18} r="4.2" fill={pn.color} />
                    <text
                      x="372"
                      y={pn.y + 22}
                      fontSize="11.4"
                      fontWeight="600"
                      fill={selected ? "#FFFFFF" : "#1D1D1F"}
                    >
                      {pn.title}
                    </text>
                    <text
                      x="372"
                      y={pn.y + 37}
                      fontSize="9.8"
                      fill={selected ? "#D1D1D6" : "#86868B"}
                    >
                      {pn.tag}
                    </text>
                    <text
                      x="604"
                      y={pn.y + 22}
                      textAnchor="end"
                      fontSize="10.5"
                      fontWeight="600"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      fill={selected ? "#34D399" : "#1D1D1F"}
                    >
                      {formatUsd(pn.cost)}
                    </text>
                    <text
                      x="604"
                      y={pn.y + 37}
                      textAnchor="end"
                      fontSize="9.5"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      fill={selected ? "#D1D1D6" : "#86868B"}
                    >
                      {pn.calls} calls
                    </text>
                  </g>
                );
              })}

              {/* RIGHT COLUMN NODES: Real Azure Foundry Cloud Resources + Crisp Spacious Active Model Pills */}
              {targetSlots.map((ft) => {
                const resActive = (ft.window_calls || 0) > 0;
                const activeModels = ft.active_models || [];
                const twoModelPair =
                  activeModels.length === 2
                    ? `⚡ ${activeModels[0].model_name} (${activeModels[0].calls}笔) · ${activeModels[1].model_name} (${activeModels[1].calls}笔)`
                    : "";
                const modelSummaryChip =
                  activeModels.length === 1
                    ? `⚡ ${activeModels[0].model_name} · ${activeModels[0].calls} 笔`
                    : activeModels.length === 2 && twoModelPair.length <= 36
                    ? twoModelPair
                    : activeModels.length > 1
                    ? `⚡ ${activeModels[0].model_name} (${activeModels[0].calls}笔)  +${activeModels.length - 1} 模型`
                    : "";

                return (
                  <g
                    key={ft.id}
                    className="cursor-pointer"
                    opacity={resActive ? 1 : 0.85}
                    onClick={() =>
                      setSelectedInfo({
                        title: `${ft.name} (${ft.region})`,
                        badges: [
                          ft.kind === "OpenAI" ? "经典 Azure OpenAI" : "Microsoft Foundry",
                          ft.subscription_name || "默认订阅",
                          `已部署 ${ft.deployments_count} 个模型`,
                          ft.disable_local_auth === 1 ? "Entra 免密已开启" : "静态 Key 仍开启",
                        ],
                        models: activeModels,
                        body: activeModels.length === 0 ? "当前时间窗口内暂无活跃模型调用。" : undefined,
                        actionTab: "studio",
                      })
                    }
                  >
                    <rect
                      x="742"
                      y={ft.y}
                      width="290"
                      height={ft.h}
                      rx="14"
                      fill="#FFFFFF"
                      stroke={resActive ? "#10B981" : ft.kind === "OpenAI" ? "#CBD5E1" : "#D1E4FF"}
                      strokeWidth={resActive ? "1.8" : "1.2"}
                    />
                    <circle
                      cx="758"
                      cy={ft.y + 19}
                      r="4"
                      fill={resActive ? "#10B981" : ft.kind === "OpenAI" ? "#64748B" : "#0071E3"}
                    />
                    <text x="770" y={ft.y + 22} fontSize="11.2" fontWeight="600" fill="#1D1D1F">
                      {ft.name.length > 23 ? `${ft.name.slice(0, 22)}…` : ft.name}
                    </text>
                    {resActive ? (
                      <text
                        x="1018"
                        y={ft.y + 22}
                        textAnchor="end"
                        fontSize="10.5"
                        fontWeight="600"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        fill="#059669"
                      >
                        {formatUsd(ft.window_cost_usd || 0)}
                      </text>
                    ) : (
                      <text
                        x="1018"
                        y={ft.y + 21}
                        textAnchor="end"
                        fontSize="9.5"
                        fontWeight="600"
                        fill={ft.kind === "OpenAI" ? "#64748B" : "#0071E3"}
                      >
                        {ft.kind === "OpenAI" ? "经典OpenAI" : "Foundry"}
                      </text>
                    )}
                    <text x="770" y={ft.y + 38} fontSize="9.5" fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace" fill="#515154">
                      {resActive
                        ? `${ft.region} · ${ft.window_calls} 笔调用 · 已部署 ${ft.deployments_count}`
                        : `${ft.region} · 已部署 ${ft.deployments_count} 个模型`}
                    </text>
                    {resActive && modelSummaryChip && ft.h >= 74 && (
                      <g>
                        <rect x="754" y={ft.y + 47} width="266" height="23" rx="7.5" fill="#F0FDF4" stroke="#A7F3D0" strokeWidth="1" />
                        <text
                          x="764"
                          y={ft.y + 62}
                          fontSize="9.8"
                          fontWeight="600"
                          fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                          fill="#065F46"
                        >
                          {modelSummaryChip.length > 37 ? `${modelSummaryChip.slice(0, 36)}…` : modelSummaryChip}
                        </text>
                      </g>
                    )}
                  </g>
                );
              })}
            </svg>
          </div>

          {foldedClassicTargets.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[#F5F5F7]/85 px-3.5 py-2 text-[11px] text-[#515154]">
              <span>
                {showFoldedClassic
                  ? `当前已展开显示 ${foldedClassicTargets.length} 个 0 部署经典 Azure OpenAI 测试资源（${foldedClassicTargets
                      .map((t) => t.name)
                      .join(", ")} · 区别于 Microsoft Foundry 多模型资产）`
                  : `已默认折叠 ${foldedClassicTargets.length} 个 0 部署的经典 Azure OpenAI 测试资源（${foldedClassicTargets
                      .map((t) => t.name)
                      .join(", ")}），聚焦 Microsoft Foundry 活跃资产`}
              </span>
              <button
                type="button"
                onClick={() => setShowFoldedClassic((v) => !v)}
                className="shrink-0 font-medium text-[#0071E3] hover:underline"
              >
                {showFoldedClassic ? "重新折叠经典空资源" : "展开查看经典 OpenAI 资源"}
              </button>
            </div>
          )}

          {/* Apple Light-Surface Structured Node Inspector Card (Replaces harsh black text bar!) */}
          {selectedInfo && (
            <div className="rounded-2xl border border-black/[0.07] bg-[#F5F5F7]/90 px-4 py-3 text-[12px] space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <span className="h-2 w-2 rounded-full bg-emerald-500 shrink-0" />
                  <span className="font-semibold text-[#1D1D1F]">{selectedInfo.title}</span>
                  {(selectedInfo.badges || []).map((b) => (
                    <span
                      key={b}
                      className="rounded-full border border-black/[0.06] bg-white px-2.5 py-0.5 text-[10.5px] font-medium text-[#515154]"
                    >
                      {b}
                    </span>
                  ))}
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {selectedInfo.actionTab && (
                    <button
                      type="button"
                      onClick={() => onNavigateTab(selectedInfo.actionTab!)}
                      className="rounded-full bg-[#0071E3] px-3 py-1 text-[11px] font-medium text-white hover:bg-[#0062C4]"
                    >
                      前往配置 →
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setSelectedInfo(null)}
                    className="rounded-full p-1 text-[#86868B] hover:bg-black/5 hover:text-[#1D1D1F]"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              {selectedInfo.models && selectedInfo.models.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-[#86868B] mr-0.5">实际被调模型：</span>
                  {selectedInfo.models.map((m) => (
                    <span
                      key={m.model_name}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/25 bg-white px-2.5 py-1 font-mono-tabular text-[11px] text-[#1D1D1F] shadow-2xs"
                    >
                      <span className="font-semibold text-emerald-800">⚡ {m.model_name}</span>
                      <span className="text-[#86868B]">·</span>
                      <span>{m.calls} 笔</span>
                      <span className="text-[#86868B]">·</span>
                      <span className="font-semibold text-emerald-700">{formatUsd(m.cost_usd)}</span>
                    </span>
                  ))}
                </div>
              )}

              {selectedInfo.body && <div className="text-[11.5px] text-[#515154]">{selectedInfo.body}</div>}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
