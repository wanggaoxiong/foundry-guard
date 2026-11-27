import React, { useEffect, useState } from "react";
import { ArrowRight, ChevronDown, ChevronUp, Cloud, Cpu, GitBranch, KeyRound, Layers, ListOrdered, Server, ShieldCheck } from "lucide-react";
import { apiFetch, formatUsd } from "../lib/api";
import type { LiveTopologyData, PathFilter, TabId } from "../types/api";

export const CapabilityCompassStrip: React.FC<{
  onNavigateTab: (tab: TabId) => void;
}> = ({ onNavigateTab }) => {
  const storageKey = "fg_compass_collapsed_v45";
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(storageKey) === "1";
    } catch {
      return false;
    }
  });

  const toggle = () => {
    const next = !collapsed;
    setCollapsed(next);
    try {
      if (next) window.localStorage.setItem(storageKey, "1");
      else window.localStorage.removeItem(storageKey);
    } catch {
      // ignore
    }
  };

  const pillars: Array<{
    step: string;
    title: string;
    desc: string;
    tab: TabId;
    icon: React.ComponentType<{ className?: string }>;
  }> = [
    {
      step: "板块 1",
      title: "网关代理部署",
      desc: "一键探测/安装 LiteLLM 与 NewAPI 代理，或下发 Codex 配置",
      tab: "gateways",
      icon: Server,
    },
    {
      step: "板块 2",
      title: "模型与配额纳管",
      desc: "跨区查看真实 Foundry 模型配额、TTFT 测速与场景月费比价",
      tab: "studio",
      icon: Cpu,
    },
    {
      step: "板块 3",
      title: "权限与密钥设计",
      desc: "上游 Entra 免密/双 Key 轮换 + 下游按资源 Endpoint 最小授权",
      tab: "access",
      icon: KeyRound,
    },
    {
      step: "板块 4",
      title: "安全与态势防护",
      desc: "三路流量实时监控、本机明文泄露体检与 Stage 1/2/3 防盗刷护栏",
      tab: "pulse",
      icon: ShieldCheck,
    },
    {
      step: "板块 5",
      title: "全链路五维一本账",
      desc: "按密钥使用时间、模型、班次、订阅及 GitHub Copilot ACR 统一对账",
      tab: "ledger",
      icon: ListOrdered,
    },
  ];

  if (collapsed) {
    return (
      <div className="flex items-center justify-between rounded-2xl border border-black/[0.06] bg-white/85 px-4 py-2 text-[12px]">
        <span className="font-medium text-[#1D1D1F]">
          🧭 Foundry Guard 五大核心能力板块导览（网关部署 · 模型配额 · 权限密钥 · 安全态势 · 全链路一本账）
        </span>
        <button
          type="button"
          onClick={toggle}
          className="inline-flex items-center gap-1 rounded-full bg-[#F5F5F7] px-3 py-1 text-[11px] font-medium text-[#515154] hover:text-[#1D1D1F]"
        >
          展开导览 <ChevronDown className="h-3 w-3" />
        </button>
      </div>
    );
  }

  return (
    <div className="apple-card p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Layers className="h-4 w-4 text-[#0071E3]" />
          <span className="text-[13px] font-semibold text-[#1D1D1F]">平台五大能力板块全景指引（点击任意板块直达对应工作台）</span>
        </div>
        <button
          type="button"
          onClick={toggle}
          className="inline-flex items-center gap-1 rounded-full bg-[#F5F5F7] px-2.5 py-1 text-[11px] text-[#515154] hover:text-[#1D1D1F]"
        >
          收起 <ChevronUp className="h-3 w-3" />
        </button>
      </div>

      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
        {pillars.map((p) => {
          const Icon = p.icon;
          return (
            <button
              key={p.step}
              type="button"
              onClick={() => onNavigateTab(p.tab)}
              className="group rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/65 p-3.5 text-left transition hover:bg-white hover:shadow-xs hover:border-[#0071E3]/30 flex flex-col justify-between"
            >
              <div>
                <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[#86868B]">
                  <span>{p.step}</span>
                  <Icon className="h-3.5 w-3.5 text-[#0071E3]" />
                </div>
                <div className="mt-1 text-[13px] font-semibold text-[#1D1D1F] group-hover:text-[#0071E3] flex items-center gap-1">
                  {p.title} <ArrowRight className="h-3 w-3 opacity-0 group-hover:opacity-100 transition" />
                </div>
                <p className="mt-1 text-[11px] leading-relaxed text-[#515154]">{p.desc}</p>
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
};

export const LiveTopologyDiagram: React.FC<{
  windowHours: number;
  activePathFilter: PathFilter;
  onSelectPath: (pf: PathFilter) => void;
  onNavigateTab: (tab: TabId) => void;
}> = ({ windowHours, activePathFilter, onSelectPath, onNavigateTab }) => {
  const [topo, setTopo] = useState<LiveTopologyData | null>(null);
  const [expandedDiagram, setExpandedDiagram] = useState<boolean>(false);
  const [selectedInfo, setSelectedInfo] = useState<{ title: string; body: string } | null>(null);

  useEffect(() => {
    void apiFetch<LiveTopologyData>(`/api/v1/topology/live?window_hours=${windowHours}`)
      .then(setTopo)
      .catch(() => null);
  }, [windowHours]);

  if (!topo) return null;

  return (
    <div className="apple-card p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-[14px] font-semibold text-[#1D1D1F] flex items-center gap-2">
            <GitBranch className="h-4 w-4 text-[#0071E3]" />
            全链路动态调用与采集实景架构图（一眼看清直连旁路 · :8787 受控中转 · 远端网关 · Copilot EMEU 关系）
          </h3>
          <p className="text-[11px] text-[#86868B] mt-0.5">
            实线脉冲代表当前窗口有活跃流量；点击图中任意通道卡片可过滤全页数据并查看白话原理解析
          </p>
        </div>
        <button
          type="button"
          onClick={() => setExpandedDiagram((v) => !v)}
          className="rounded-full bg-[#F5F5F7] px-3 py-1 text-[11px] font-medium text-[#1D1D1F] hover:bg-black/10"
        >
          {expandedDiagram ? "收起实景架构图" : "展开全链路实景架构图"}
        </button>
      </div>

      {expandedDiagram && (
        <div className="space-y-4 pt-1">
          {/* 3-Column Interactive Flow Architecture */}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-stretch">
            {/* Column 1: Client Tools */}
            <div className="lg:col-span-3 flex flex-col justify-center gap-2.5">
              <div className="text-[11px] font-semibold text-[#86868B] px-1">① 研发终端与业务调用源</div>
              {topo.clients.map((cl) => (
                <button
                  key={cl.id}
                  type="button"
                  onClick={() => setSelectedInfo({ title: cl.name, body: cl.desc })}
                  className="rounded-2xl border border-black/[0.07] bg-[#F5F5F7]/70 p-3.5 text-left hover:bg-white transition"
                >
                  <div className="text-[12.5px] font-semibold text-[#1D1D1F]">{cl.name}</div>
                  <div className="mt-1 text-[11px] text-[#515154] leading-relaxed">{cl.desc}</div>
                </button>
              ))}
            </div>

            {/* Column 2: 3 Telemetry & Governance Paths */}
            <div className="lg:col-span-5 flex flex-col justify-center gap-2.5">
              <div className="text-[11px] font-semibold text-[#86868B] px-1">② 三路采集与治理通道（点击切换过滤）</div>
              {topo.paths.map((p) => {
                const isSelected = activePathFilter === p.id;
                const dotColor =
                  p.id === "direct" ? "bg-emerald-500" : p.id === "builtin" ? "bg-[#0071E3]" : "bg-amber-500";
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      onSelectPath(activePathFilter === p.id ? "all" : (p.id as PathFilter));
                      setSelectedInfo({ title: p.title, body: p.how_it_works });
                    }}
                    className={`rounded-2xl border p-3.5 text-left transition ${
                      isSelected
                        ? "border-[#1D1D1F] ring-1 ring-[#1D1D1F] bg-white shadow-xs"
                        : p.active
                        ? "border-emerald-500/30 bg-emerald-50/25 hover:bg-white"
                        : "border-black/[0.06] bg-[#F5F5F7]/50 hover:bg-white"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-[#1D1D1F]">
                        <span className={`h-2 w-2 rounded-full ${dotColor} ${p.active ? "animate-ping" : ""}`} />
                        {p.title}
                      </span>
                      <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-mono-tabular border border-black/[0.06]">
                        {p.calls} calls · {formatUsd(p.cost_usd)}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-[#515154] leading-relaxed">{p.how_it_works}</div>
                  </button>
                );
              })}
            </div>

            {/* Column 3: Customer's Real Cloud Subscriptions & Foundry Resources */}
            <div className="lg:col-span-4 flex flex-col justify-center gap-2.5">
              <div className="text-[11px] font-semibold text-[#86868B] px-1">
                ③ 你的微软云 Azure Foundry 真实资产 ({topo.foundry_targets.length} 个)
              </div>
              <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
                {topo.foundry_targets.map((ft) => (
                  <div
                    key={ft.id}
                    onClick={() =>
                      setSelectedInfo({
                        title: `Azure Foundry 资源：${ft.name} (${ft.region})`,
                        body: `所属订阅：${ft.subscription_name || "默认订阅"} · 已部署 ${ft.deployments_count} 个云端模型 · 上游鉴权：${ft.security_mode}。所有模型推理均在微软云该区域机房执行，并非运行在你本机 Mac 上。`,
                      })
                    }
                    className="cursor-pointer rounded-2xl border border-black/[0.07] bg-white p-3 hover:border-[#0071E3]/40 transition"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-[#1D1D1F]">
                        <Cloud className="h-3.5 w-3.5 text-[#0071E3]" /> {ft.name}
                      </span>
                      <span className="rounded bg-[#F5F5F7] px-2 py-0.5 text-[10px] font-mono-tabular text-[#515154]">
                        {ft.region} · {ft.deployments_count} 模型
                      </span>
                    </div>
                    {ft.subscription_name && (
                      <div className="mt-0.5 text-[10px] text-[#86868B] truncate">订阅：{ft.subscription_name}</div>
                    )}
                    {ft.active_client_tools && ft.active_client_tools.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {ft.active_client_tools.map((tl) => (
                          <span key={tl} className="rounded-full bg-[#0071E3]/10 px-2 py-0.5 text-[10px] font-medium text-[#0071E3]">
                            {tl}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Separate SaaS Track for GitHub Copilot EMEU -> Azure ACR */}
          <div className="rounded-2xl border border-dashed border-indigo-500/30 bg-indigo-50/35 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-[12px]">
            <div className="space-y-0.5 max-w-4xl">
              <div className="font-semibold text-indigo-950">{topo.github_copilot_track.title}</div>
              <div className="text-[11px] text-indigo-900/80">{topo.github_copilot_track.desc}</div>
            </div>
            <button
              type="button"
              onClick={() => onNavigateTab("ledger")}
              className="shrink-0 rounded-full bg-white border border-indigo-500/25 px-3.5 py-1.5 text-[11px] font-semibold text-indigo-900 hover:bg-indigo-50"
            >
              {topo.github_copilot_track.enabled
                ? `${topo.github_copilot_track.total_seats} 席位 · ACR ${formatUsd(topo.github_copilot_track.total_azure_acr_impact_usd)} →`
                : "前往一本账开启 Copilot ACR 对账 →"}
            </button>
          </div>

          {selectedInfo && (
            <div className="rounded-2xl bg-[#1D1D1F] px-4 py-3 text-[12px] text-white flex items-start justify-between gap-3">
              <div>
                <div className="font-semibold text-emerald-400">{selectedInfo.title}</div>
                <div className="mt-0.5 text-white/85 leading-relaxed">{selectedInfo.body}</div>
              </div>
              <button type="button" onClick={() => setSelectedInfo(null)} className="text-white/60 hover:text-white text-[11px]">
                关闭
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
