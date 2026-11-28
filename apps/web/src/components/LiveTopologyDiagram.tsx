import React, { useEffect, useState } from "react";
import {
  Activity,
  ArrowRight,
  ChevronDown,
  ChevronUp,
  Cpu,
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
          <div className="absolute right-0 top-full z-50 mt-2 w-[340px] sm:w-[560px] rounded-3xl border border-black/10 bg-white p-4 shadow-2xl space-y-3">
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
  activePathFilter: PathFilter;
  onSelectPath: (pf: PathFilter) => void;
  onNavigateTab: (tab: TabId) => void;
}> = ({ pulse, windowHours, activePathFilter, onSelectPath, onNavigateTab }) => {
  const [topo, setTopo] = useState<LiveTopologyData | null>(null);
  const [expandedDiagram, setExpandedDiagram] = useState<boolean>(true);
  const [selectedInfo, setSelectedInfo] = useState<{ title: string; body: string; actionTab?: TabId } | null>(null);

  const liveRefreshSig = `${windowHours}:${pulse?.window_24h.total_requests ?? 0}:${pulse?.window_24h.total_tokens ?? 0}:${pulse?.cache_meta?.last_synced_at ?? ""}`;

  useEffect(() => {
    void apiFetch<LiveTopologyData>(`/api/v1/topology/live?window_hours=${windowHours}`)
      .then(setTopo)
      .catch(() => null);
  }, [windowHours, liveRefreshSig]);

  if (!topo) return null;

  const pDirect = topo.paths.find((p) => p.id === "direct");
  const pBuiltin = topo.paths.find((p) => p.id === "builtin");
  const pExt = topo.paths.find((p) => p.id === "external");
  const sLive = pulse?.three_path_sources;
  const directCalls = sLive ? sLive.azure_monitor_direct.calls : pDirect?.calls || 0;
  const directCost = sLive ? sLive.azure_monitor_direct.cost_usd : pDirect?.cost_usd || 0;
  const builtinCalls = sLive ? sLive.builtin_gateway.calls : pBuiltin?.calls || 0;
  const builtinCost = sLive ? sLive.builtin_gateway.cost_usd : pBuiltin?.cost_usd || 0;
  const extCalls = sLive ? sLive.external_gateways.calls : pExt?.calls || 0;
  const extCost = sLive ? sLive.external_gateways.cost_usd : pExt?.cost_usd || 0;

  const targets = topo.foundry_targets.slice(0, 3);
  const copilot = topo.github_copilot_track;

  // SVG Coordinate System (980 x 326 — extra top breathing room so Path 1 never clips)
  const pathNodes = [
    {
      id: "direct" as PathFilter,
      y: 30,
      cy: 56,
      color: "#10B981",
      title: "路径 1 · Azure Monitor 旁路",
      tag: "零侵入只读拉取",
      calls: directCalls,
      cost: directCost,
      active: directCalls > 0,
      detail: pDirect?.how_it_works || "",
    },
    {
      id: "builtin" as PathFilter,
      y: 106,
      cy: 132,
      color: "#0071E3",
      title: "路径 2 · :8787/v1 受控网关",
      tag: "5W1H · 最小权限 · 秒级熔断",
      calls: builtinCalls,
      cost: builtinCost,
      active: builtinCalls > 0,
      detail: pBuiltin?.how_it_works || "",
    },
    {
      id: "external" as PathFilter,
      y: 182,
      cy: 208,
      color: "#F59E0B",
      title: "路径 3 · LiteLLM / NewAPI",
      tag: "独立代理 · 免密长效桥接",
      calls: extCalls,
      cost: extCost,
      active: extCalls > 0 || Boolean(pExt?.active && (pExt?.calls || 0) === 0 && !sLive),
      detail: pExt?.how_it_works || "",
    },
  ];

  const targetSlots = (targets.length > 0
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
        },
      ]
  ).map((ft, idx) => ({
    ...ft,
    y: 30 + idx * 76,
    cy: 56 + idx * 76,
  }));

  // Client -> Path curved edges
  const clientToPathEdges = [
    { d: "M 218 68 C 275 68, 285 56, 342 56", color: "#10B981", active: pathNodes[0].active || activePathFilter === "direct", dur: "2.6s" },
    { d: "M 218 68 C 275 68, 285 132, 342 132", color: "#0071E3", active: pathNodes[1].active || activePathFilter === "builtin", dur: "2.1s" },
    { d: "M 218 170 C 275 170, 285 132, 342 132", color: "#0071E3", active: pathNodes[1].active || activePathFilter === "builtin", dur: "2.4s" },
    { d: "M 218 170 C 275 170, 285 208, 342 208", color: "#F59E0B", active: pathNodes[2].active || activePathFilter === "external", dur: "3.0s" },
    // SaaS Copilot independent lower track
    { d: "M 218 284 C 275 284, 285 284, 342 284", color: "#6366F1", active: copilot.enabled, dur: "3.2s" },
    { d: "M 618 284 C 675 284, 685 284, 742 284", color: "#6366F1", active: copilot.enabled, dur: "3.2s" },
  ];

  // Path -> Cloud Foundry Resource curved edges (Strictly highlights ONLY the target resources actually receiving traffic!)
  const pathToTargetEdges: Array<{ d: string; color: string; active: boolean; dur: string }> = [];
  pathNodes.forEach((pn, pIdx) => {
    targetSlots.forEach((ts, tIdx) => {
      const isFocused = activePathFilter === "all" || activePathFilter === pn.id;
      const targetPaths = ts.active_paths || [];
      const hasResourceTrafficOnPath = targetPaths.includes(pn.id);
      pathToTargetEdges.push({
        d: `M 618 ${pn.cy} C 678 ${pn.cy}, 682 ${ts.cy}, 742 ${ts.cy}`,
        color: pn.color,
        active: isFocused && pn.active && (hasResourceTrafficOnPath || targetPaths.length === 0 && tIdx === 0 && !targetSlots.some((x) => (x.active_paths || []).includes(pn.id))),
        dur: `${2.1 + pIdx * 0.35 + tIdx * 0.2}s`,
      });
    });
  });

  return (
    <div className="apple-card p-4 sm:p-5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <GitBranch className="h-4 w-4 text-[#0071E3]" />
          <h3 className="text-[14px] font-semibold text-[#1D1D1F]">全链路实时动态流向图 (Live Flowchart)</h3>
          <HelpTip
            term="全链路三路采集 + Copilot 双轨流向"
            what="左侧为本机/业务客户端，中间为三条并行采集与治理通道，右侧为你真实的微软云 Azure Foundry 区域资产（所有大模型均在云端机房推理，:8787 仅为本地/内网受控反向代理）。底部紫线为独立的企业 EMEU GitHub Copilot SaaS → Azure ACR 对账轨。"
            tip="点击图中任一节点即可联动过滤全页图表，并查看该节点详情。"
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
              <span className="h-2 w-2 rounded-full bg-[#0071E3]" /> 流动粒子 = 活跃流量走向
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
          <div className="w-full overflow-x-auto rounded-2xl border border-black/[0.05] bg-gradient-to-b from-[#FBFBFC] to-[#F5F5F7]/70 p-2">
            <svg
              viewBox="0 0 980 326"
              className="w-full min-w-[760px] h-auto select-none"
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
                <marker id="arrow-indigo" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#6366F1" />
                </marker>
                <marker id="arrow-muted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#C7C7CC" />
                </marker>
              </defs>

              {/* Column Headers */}
              <text x="24" y="18" fontSize="10" fontWeight="600" fill="#86868B">① 调用源 (Clients)</text>
              <text x="346" y="18" fontSize="10" fontWeight="600" fill="#86868B">② 采集与受控网关 (Paths · 点击过滤)</text>
              <text x="746" y="18" fontSize="10" fontWeight="600" fill="#86868B">③ 云端推理资产 & ACR 账池</text>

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
                    : "url(#arrow-indigo)";
                return (
                  <g key={`cp-${idx}`}>
                    <path
                      d={edge.d}
                      fill="none"
                      stroke={edge.active ? edge.color : "#D2D2D7"}
                      strokeWidth={edge.active ? 2 : 1.25}
                      strokeDasharray={edge.active ? undefined : "4 4"}
                      className={edge.active ? "fg-flow-active" : ""}
                      markerEnd={marker}
                      opacity={edge.active ? 0.9 : 0.65}
                    />
                    <circle r={edge.active ? 3.5 : 2.2} fill={edge.active ? edge.color : "#AEAEB2"} opacity={edge.active ? 1 : 0.45}>
                      <animateMotion dur={edge.active ? edge.dur : "5.5s"} repeatCount="indefinite" path={edge.d} />
                    </circle>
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
                    : "url(#arrow-amber)";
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
                      opacity={edge.active ? 0.88 : 0.5}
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
                <rect x="18" y="40" width="200" height="56" rx="14" fill="#FFFFFF" stroke={directCalls > 0 || builtinCalls > 0 ? "#10B981" : "#E5E5EA"} strokeWidth={directCalls > 0 || builtinCalls > 0 ? "1.6" : "1.2"} />
                <circle cx="36" cy="60" r="4" fill="#0071E3" />
                <text x="48" y="64" fontSize="12" fontWeight="600" fill="#1D1D1F">Codex CLI / App</text>
                <text x="36" y="82" fontSize="10" fill="#86868B">直连微软云 或 :8787 受控代理</text>
              </g>

              <g
                className="cursor-pointer"
                onClick={() =>
                  setSelectedInfo({
                    title: "Claude Code / Cursor / 业务 SDK",
                    body: topo.clients[1]?.desc || "支持 OpenAI /v1/responses、/v1/chat/completions 与 Anthropic /v1/messages 多协议接入。",
                    actionTab: "gateways",
                  })
                }
              >
                <rect x="18" y="142" width="200" height="56" rx="14" fill="#FFFFFF" stroke="#E5E5EA" strokeWidth="1.2" />
                <circle cx="36" cy="162" r="4" fill="#F59E0B" />
                <text x="48" y="166" fontSize="12" fontWeight="600" fill="#1D1D1F">Claude / IDE / SDK</text>
                <text x="36" y="184" fontSize="10" fill="#86868B">多团队网关分发 · 4D 缓存计费</text>
              </g>

              <g
                className="cursor-pointer"
                onClick={() =>
                  setSelectedInfo({
                    title: copilot.title,
                    body: copilot.desc,
                    actionTab: "copilot_acr",
                  })
                }
              >
                <rect x="18" y="258" width="200" height="52" rx="14" fill="#EEF2FF" stroke="#C7D2FE" strokeWidth="1.2" />
                <circle cx="36" cy="278" r="4" fill="#6366F1" />
                <text x="48" y="281" fontSize="11.5" fontWeight="600" fill="#312E81">GitHub Copilot (EMEU)</text>
                <text x="36" y="298" fontSize="9.8" fill="#4338CA">企业席位直连 GitHub SaaS</text>
              </g>

              {/* CENTER COLUMN NODES: 3 Paths + SaaS Billing */}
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
                      height="52"
                      rx="14"
                      fill={selected ? "#1D1D1F" : "#FFFFFF"}
                      stroke={selected ? "#1D1D1F" : pn.active ? pn.color : "#E5E5EA"}
                      strokeWidth={selected || pn.active ? "1.8" : "1.2"}
                    />
                    <circle cx="360" cy={pn.y + 20} r="4.5" fill={pn.color} />
                    <text
                      x="372"
                      y={pn.y + 24}
                      fontSize="11.8"
                      fontWeight="600"
                      fill={selected ? "#FFFFFF" : "#1D1D1F"}
                    >
                      {pn.title}
                    </text>
                    <text
                      x="372"
                      y={pn.y + 40}
                      fontSize="10"
                      fill={selected ? "#D1D1D6" : "#86868B"}
                    >
                      {pn.tag}
                    </text>
                    <text
                      x="604"
                      y={pn.y + 24}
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
                      y={pn.y + 40}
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

              {/* Center SaaS Billing Node */}
              <g
                className="cursor-pointer"
                onClick={() => onNavigateTab("copilot_acr")}
              >
                <rect x="342" y="258" width="276" height="52" rx="14" fill="#EEF2FF" stroke="#A5B4FC" strokeWidth="1.2" strokeDasharray="4 3" />
                <text x="360" y="280" fontSize="11.5" fontWeight="600" fill="#312E81">
                  GitHub Billing API 席位与 PRU 监控
                </text>
                <text x="360" y="297" fontSize="9.8" fill="#4338CA">
                  {copilot.enabled ? `已纳管 ${copilot.total_seats} 席 · 闲置 ${copilot.zombie_seats_30d} 席` : "可选开启 · 识别 >30d 僵尸席位与超额 PRU"}
                </text>
              </g>

              {/* RIGHT COLUMN NODES: Real Azure Foundry Resources + Azure ACR */}
              {targetSlots.map((ft) => {
                const resActive = (ft.window_calls || 0) > 0;
                return (
                  <g
                    key={ft.id}
                    className="cursor-pointer"
                    onClick={() =>
                      setSelectedInfo({
                        title: `Azure Foundry 云资产：${ft.name} (${ft.region})`,
                        body: `所属订阅：${ft.subscription_name || "当前默认订阅"} · 区间调用 ${ft.window_calls || 0} 次 (${formatUsd(ft.window_cost_usd || 0)}) · 云端部署 ${ft.deployments_count} 个模型 · 鉴权：${ft.security_mode}。`,
                        actionTab: "studio",
                      })
                    }
                  >
                    <rect
                      x="742"
                      y={ft.y}
                      width="220"
                      height="52"
                      rx="14"
                      fill="#FFFFFF"
                      stroke={resActive ? "#10B981" : "#D1E4FF"}
                      strokeWidth={resActive ? "1.8" : "1.3"}
                    />
                    <circle cx="758" cy={ft.y + 20} r="4" fill={resActive ? "#10B981" : "#0071E3"} />
                    <text x="770" y={ft.y + 23} fontSize="11.2" fontWeight="600" fill="#1D1D1F">
                      {ft.name.length > 15 ? `${ft.name.slice(0, 14)}…` : ft.name}
                    </text>
                    {resActive && (
                      <text
                        x="950"
                        y={ft.y + 23}
                        textAnchor="end"
                        fontSize="10"
                        fontWeight="600"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        fill="#059669"
                      >
                        {formatUsd(ft.window_cost_usd || 0)}
                      </text>
                    )}
                    <text x="770" y={ft.y + 40} fontSize="9.6" fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace" fill="#515154">
                      {resActive
                        ? `${ft.region} · ${ft.window_calls} calls · ${ft.deployments_count} 模型`
                        : `${ft.region} · ${ft.deployments_count} 模型`}
                    </text>
                  </g>
                );
              })}

              {/* Right Azure ACR Node */}
              <g
                className="cursor-pointer"
                onClick={() => onNavigateTab("copilot_acr")}
              >
                <rect x="742" y="258" width="220" height="52" rx="14" fill="#EEF2FF" stroke="#C7D2FE" strokeWidth="1.2" />
                <Cpu className="hidden" />
                <text x="758" y="280" fontSize="11.5" fontWeight="600" fill="#312E81">
                  Azure ACR 承诺消费池
                </text>
                <text x="758" y="297" fontSize="10" fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace" fill="#4338CA">
                  {copilot.enabled ? `月度计入 ${formatUsd(copilot.total_azure_acr_impact_usd)}` : "$19/$39 席位 + $0.04/超额"}
                </text>
              </g>
            </svg>
          </div>

          {/* On-Demand Compact Node Inspector Strip (Only appears when user clicks a node!) */}
          {selectedInfo && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[#1D1D1F] px-4 py-2.5 text-[11.5px] text-white">
              <div className="min-w-0 flex-1">
                <span className="font-semibold text-emerald-400 mr-2">{selectedInfo.title}</span>
                <span className="text-white/85">{selectedInfo.body}</span>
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
                  className="rounded-full p-1 text-white/60 hover:text-white"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
