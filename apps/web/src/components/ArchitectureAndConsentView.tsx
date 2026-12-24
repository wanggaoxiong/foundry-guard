import React, { useEffect, useState } from "react";
import { AlertTriangle, Check, Copy, DollarSign, Layers, Lock, ShieldCheck } from "lucide-react";
import { apiFetch, formatUsd } from "../lib/api";
import { ActionButton, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";

interface ComponentNode {
  id: string;
  layer: string;
  name: string;
  tech_stack: string;
  status: "enabled" | "optional" | "consent_required" | "disabled";
  data_locality: string;
  azure_extra_cost: string;
  monthly_est_usd: number;
  required_rbac: string;
}

interface ConsentState {
  l1_read_only_inventory: boolean;
  l1_azure_monitor_metrics: boolean;
  l2_log_analytics_ingestion: boolean;
  l2_app_insights_prompt_trace: boolean;
  l2_live_benchmark_probes: boolean;
  l2_sms_paid_channel: boolean;
  l3_allow_resource_mutations: boolean;
  estimated_daily_log_gb: number;
  confirmed_by: string;
  updated_at?: string;
}

export const ArchitectureAndConsentView: React.FC = () => {
  const [components, setComponents] = useState<ComponentNode[]>([]);
  const [consent, setConsent] = useState<ConsentState | null>(null);
  const [localDailyGb, setLocalDailyGb] = useState(0.5);
  const [metaCostUsd, setMetaCostUsd] = useState(0);
  const [fourLayer, setFourLayer] = useState<{
    layer1_business_funnel?: Array<{ event_name: string; count: number }>;
    layer2_ops_reach?: { total_dispatched: number; acknowledged_or_acted: number; action_rate_pct: number; saved_minutes_est: number };
    layer3_system_routing?: Array<{ engine_tier: string; calls: number; avg_latency_ms: number }>;
    layer4_self_meta_cost?: { observed_30d_meta_cost_usd: number; by_feature: Array<{ feature_key: string; events: number; cost_usd: number }> };
  } | null>(null);
  const [cliScript, setCliScript] = useState("");
  const [selectedNode, setSelectedNode] = useState<ComponentNode | null>(null);
  const [copiedCli, setCopiedCli] = useState(false);
  const [pendingConsentConfirm, setPendingConsentConfirm] = useState<{
    field: keyof ConsentState;
    title: string;
    costNote: string;
  } | null>(null);

  const loadBlueprint = async () => {
    const res = await apiFetch<{
      consent: ConsentState;
      four_layer_telemetry?: typeof fourLayer;
      estimated_monthly_meta_cost_usd: number;
      components: ComponentNode[];
      least_privilege_cli_script: string;
    }>("/api/v1/architecture");
    setConsent(res.consent);
    setLocalDailyGb(res.consent.estimated_daily_log_gb);
    setFourLayer(res.four_layer_telemetry || null);
    setMetaCostUsd(res.estimated_monthly_meta_cost_usd);
    setComponents(res.components);
    setCliScript(res.least_privilege_cli_script);
    if (!selectedNode && res.components.length > 0) {
      setSelectedNode(res.components[0]);
    }
  };

  useEffect(() => {
    void loadBlueprint();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const saveConsent = async (nextConsent: ConsentState) => {
    const res = await apiFetch<{
      consent: ConsentState;
      estimated_monthly_meta_cost_usd: number;
      components: ComponentNode[];
    }>("/api/v1/architecture/consent", {
      method: "PUT",
      body: JSON.stringify(nextConsent),
    });
    setConsent(res.consent);
    setMetaCostUsd(res.estimated_monthly_meta_cost_usd);
    setComponents(res.components);
  };

  const toggleMeteredGate = (field: keyof ConsentState, title: string, costNote: string) => {
    if (!consent) return;
    const currentVal = Boolean(consent[field]);
    if (!currentVal) {
      // Turning ON a billable / privacy-sensitive capability requires explicit user confirmation modal!
      setPendingConsentConfirm({ field, title, costNote });
    } else {
      void saveConsent({ ...consent, [field]: false });
    }
  };

  const statusBadge = (st: ComponentNode["status"]) => {
    if (st === "enabled") return <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-800">● 已启用</span>;
    if (st === "consent_required") return <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">🔒 待授权</span>;
    if (st === "optional") return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] text-slate-600">按需选配</span>;
    return <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] text-slate-500">已静默关闭</span>;
  };

  return (
    <div className="space-y-6">
      <ModuleGuideBanner
        storageKey="arch_consent"
        title="技术栈全景架构、平台附加成本清单与分级授权中心"
        summary="向企业安全与财务团队 100% 透明披露底层集成技术、数据存储边界、可能产生的微软云附加费与最小 RBAC 授权开关"
        steps={[
          { label: "① 活体技术栈拓扑", detail: "点击下方任意组件卡片即可查看其使用的具体技术栈、数据是否出本机及所需最小权限。" },
          { label: "② 隐性云账单全透明", detail: "区分 $0 免费能力与按量计费能力（如 Log Analytics ~$2.50/GB），实时估算平台自身月开销。" },
          { label: "③ 显式授权闸门 (Consent)", detail: "涉及云端计费或敏感正文采集的功能默认关闭，必须经管理员弹窗确认后才会开启。" },
        ]}
      />

      {/* Top Meta-Cost Summary Strip */}
      <div className="apple-card p-5 flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-emerald-500/12 text-emerald-700">
            <DollarSign className="h-5 w-5" />
          </div>
          <div>
            <div className="text-[14px] font-semibold text-[#1D1D1F]">
              治理平台自身运行预估云端附加成本（Meta-Cost）：
              <span className="ml-2 font-mono-tabular text-[18px] text-emerald-700">{formatUsd(metaCostUsd)} / 月</span>
            </div>
            <div className="text-[12px] text-[#86868B]">
              内置网关、SQLite 账本、ARM 资产盘点与本机安全体检均为 <strong>$0.00 附加费</strong>；仅按量云日志组件会产生云账单
            </div>
          </div>
        </div>

        {consent && (
          <div className="flex items-center gap-3 text-[12px]">
            <span className="text-[#515154]">预估日均诊断日志体积:</span>
            <input
              type="range"
              min={0.1}
              max={20}
              step={0.1}
              value={localDailyGb}
              onChange={(e) => setLocalDailyGb(Number(e.target.value))}
              onMouseUp={() => void saveConsent({ ...consent, estimated_daily_log_gb: localDailyGb })}
              onTouchEnd={() => void saveConsent({ ...consent, estimated_daily_log_gb: localDailyGb })}
              className="w-28 accent-[#1D1D1F]"
            />
            <span className="font-mono-tabular font-semibold">{localDailyGb.toFixed(1)} GB/天</span>
          </div>
        )}
      </div>

      {/* 4-Layer Production Telemetry & Observed Meta-Cost Summary */}
      {fourLayer && (
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-4">
          <div className="apple-card p-4">
            <div className="text-[11px] font-medium text-[#86868B]">Layer 1 · 业务纳管转化事件</div>
            <div className="mt-1 font-mono-tabular text-[18px] font-semibold text-[#1D1D1F]">
              {(fourLayer.layer1_business_funnel || []).reduce((a, b) => a + b.count, 0)}
            </div>
            <div className="mt-0.5 text-[11px] text-[#515154] truncate">
              {(fourLayer.layer1_business_funnel || [])
                .slice(0, 2)
                .map((f) => `${f.event_name}(${f.count})`)
                .join(" · ") || "等待首次治理动作"}
            </div>
          </div>

          <div className="apple-card p-4">
            <div className="text-[11px] font-medium text-[#86868B]">Layer 2 · 告警行动率 & 提效账单</div>
            <div className="mt-1 font-mono-tabular text-[18px] font-semibold text-emerald-700">
              省 {fourLayer.layer2_ops_reach?.saved_minutes_est ?? 0} 分钟
            </div>
            <div className="mt-0.5 text-[11px] text-[#515154] font-mono-tabular">
              触达行动率 {fourLayer.layer2_ops_reach?.action_rate_pct ?? 100}% ({fourLayer.layer2_ops_reach?.acknowledged_or_acted ?? 0}/{fourLayer.layer2_ops_reach?.total_dispatched ?? 0})
            </div>
          </div>

          <div className="apple-card p-4">
            <div className="text-[11px] font-medium text-[#86868B]">Layer 3 · L2/L1 零成本前置路由</div>
            <div className="mt-1 font-mono-tabular text-[18px] font-semibold text-[#1D1D1F]">
              {(fourLayer.layer3_system_routing || []).find((x) => x.engine_tier === "L2_rule")?.calls ?? 0} 次 $0 拦截
            </div>
            <div className="mt-0.5 text-[11px] text-[#515154] font-mono-tabular">
              L1 大模型穿透 {(fourLayer.layer3_system_routing || []).find((x) => x.engine_tier === "L1_llm")?.calls ?? 0} 次
            </div>
          </div>

          <div className="apple-card p-4">
            <div className="text-[11px] font-medium text-[#86868B]">Layer 4 · 30d 实测平台自身元成本</div>
            <div className="mt-1 font-mono-tabular text-[18px] font-semibold text-[#1D1D1F]">
              {formatUsd(fourLayer.layer4_self_meta_cost?.observed_30d_meta_cost_usd ?? 0)}
            </div>
            <div className="mt-0.5 text-[11px] text-[#515154]">
              含语音纠偏 / 主动拨测 / Monitor 查询实测总计
            </div>
          </div>
        </div>
      )}

      {/* Interactive Live Architecture Blueprint + Inspector */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="apple-card p-6 lg:col-span-2 space-y-4">
          <div className="flex items-center gap-2">
            <Layers className="h-4 w-4 text-[#0071E3]" />
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">集成技术栈与三平面架构矩阵（点击节点透视细节）</h3>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {components.map((c) => {
              const active = selectedNode?.id === c.id;
              return (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => setSelectedNode(c)}
                  className={`rounded-2xl border p-4 text-left transition space-y-2 ${
                    active
                      ? "border-[#0071E3] bg-[#0071E3]/[0.04] ring-1 ring-[#0071E3]"
                      : "border-black/[0.06] bg-[#F5F5F7]/55 hover:bg-white"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11px] font-mono-tabular uppercase tracking-wider text-[#86868B]">{c.layer}</span>
                    {statusBadge(c.status)}
                  </div>
                  <div className="text-[13px] font-semibold text-[#1D1D1F]">{c.name}</div>
                  <div className="text-[11px] font-mono-tabular text-[#515154] truncate">{c.tech_stack}</div>
                  <div className="text-[11px] font-medium text-emerald-700">{c.azure_extra_cost}</div>
                </button>
              );
            })}
          </div>
        </div>

        {/* Right: Component Deep-Dive & Least-Privilege CLI */}
        <div className="apple-card p-6 flex flex-col justify-between space-y-5">
          {selectedNode ? (
            <div className="space-y-3">
              <div className="text-[11px] font-mono-tabular uppercase text-[#0071E3]">{selectedNode.layer}</div>
              <h4 className="text-[16px] font-semibold text-[#1D1D1F]">{selectedNode.name}</h4>

              <div className="space-y-2.5 pt-1 text-[12px]">
                <div className="rounded-xl bg-[#F5F5F7] p-3">
                  <div className="text-[11px] text-[#86868B]">采用技术栈</div>
                  <div className="mt-0.5 font-mono-tabular text-[#1D1D1F]">{selectedNode.tech_stack}</div>
                </div>
                <div className="rounded-xl bg-[#F5F5F7] p-3">
                  <div className="text-[11px] text-[#86868B]">数据驻留与隐私边界</div>
                  <div className="mt-0.5 text-[#1D1D1F]">{selectedNode.data_locality}</div>
                </div>
                <div className="rounded-xl bg-[#F5F5F7] p-3">
                  <div className="text-[11px] text-[#86868B]">微软云附加费用依据</div>
                  <div className="mt-0.5 font-semibold text-emerald-700">{selectedNode.azure_extra_cost}</div>
                </div>
                <div className="rounded-xl bg-[#F5F5F7] p-3">
                  <div className="text-[11px] text-[#86868B]">所需最小 Azure RBAC 角色</div>
                  <div className="mt-0.5 font-mono-tabular text-[#1D1D1F]">{selectedNode.required_rbac}</div>
                </div>
              </div>
            </div>
          ) : null}

          <div className="border-t border-black/[0.06] pt-4 space-y-2">
            <div className="flex items-center justify-between text-[12px]">
              <span className="font-semibold text-[#1D1D1F]">最小权限 RBAC 授权脚本</span>
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(cliScript);
                  setCopiedCli(true);
                  setTimeout(() => setCopiedCli(false), 1500);
                }}
                className="inline-flex items-center gap-1 text-[11px] text-[#0071E3]"
              >
                {copiedCli ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />} 复制脚本
              </button>
            </div>
            <pre className="rounded-xl bg-[#1D1D1F] p-3 text-[11px] text-white/90 font-mono-tabular overflow-x-auto max-h-36">
              {cliScript}
            </pre>
          </div>
        </div>
      </div>

      {/* 3-Tier Explicit Customer Authorization & Consent Switches */}
      {consent && (
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-[#0071E3]" />
              <div>
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                  客户显式授权确认中心 (Explicit Consent & Billing Guard)
                  <HelpTip
                    term="为什么设置显式授权闸门？"
                    what="防止运维人员误开高成本云端日志摄入或敏感 Prompt 文本录制。未授权的能力在后端 API 层会被严格拦截。"
                  />
                </h3>
                <p className="text-[12px] text-[#86868B]">开启任何会产生额外云账单或涉及写操作的权限前，均需在此确认授权</p>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 text-[12px]">
            <label className="flex items-start justify-between gap-3 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4 cursor-pointer">
              <div>
                <div className="font-semibold text-[#1D1D1F]">L1 · 只读云资产与配额发现 ($0 免费)</div>
                <div className="text-[11px] text-[#515154] mt-0.5">允许调用 ARM 只读接口拉取订阅、Foundry 项目与区域配额。</div>
              </div>
              <input
                type="checkbox"
                checked={consent.l1_read_only_inventory}
                onChange={(e) => void saveConsent({ ...consent, l1_read_only_inventory: e.target.checked })}
                className="mt-1 h-4 w-4 accent-[#1D1D1F]"
              />
            </label>

            <label className="flex items-start justify-between gap-3 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4 cursor-pointer">
              <div>
                <div className="font-semibold text-[#1D1D1F]">L1 · Azure Monitor 旁路指标轮询 (&lt;$0.15/资源/月)</div>
                <div className="text-[11px] text-[#515154] mt-0.5">免改客户端配置同步直连云端模型的请求次数与 Token 总量（不含正文）。</div>
              </div>
              <input
                type="checkbox"
                checked={consent.l1_azure_monitor_metrics}
                onChange={(e) => void saveConsent({ ...consent, l1_azure_monitor_metrics: e.target.checked })}
                className="mt-1 h-4 w-4 accent-[#1D1D1F]"
              />
            </label>

            <div className="flex items-start justify-between gap-3 rounded-2xl border border-amber-500/20 bg-amber-50/40 p-4">
              <div>
                <div className="font-semibold text-[#1D1D1F]">L2 · Log Analytics 诊断日志归档（按 GB 计费）</div>
                <div className="text-[11px] text-[#515154] mt-0.5">
                  允许配置 Diagnostic Settings 写入 Log Analytics（约 $2.50/GB 摄入费）。
                </div>
              </div>
              <button
                type="button"
                onClick={() =>
                  toggleMeteredGate(
                    "l2_log_analytics_ingestion",
                    "开启 Log Analytics 诊断日志摄入授权",
                    `Azure Log Analytics 按日志摄入量计费（约 $2.30~$2.76/GB）。按当前设定的 ${consent.estimated_daily_log_gb} GB/天估算，预计产生约 $${(
                      consent.estimated_daily_log_gb *
                      30 *
                      2.5
                    ).toFixed(2)}/月 的微软云存储账单。`
                  )
                }
                className={`shrink-0 rounded-full px-3 py-1 text-[11px] font-medium ${
                  consent.l2_log_analytics_ingestion ? "bg-emerald-600 text-white" : "bg-white border border-black/15 text-[#1D1D1F]"
                }`}
              >
                {consent.l2_log_analytics_ingestion ? "✓ 已授权开启" : "点击授权开启"}
              </button>
            </div>

            <div className="flex items-start justify-between gap-3 rounded-2xl border border-amber-500/20 bg-amber-50/40 p-4">
              <div>
                <div className="font-semibold text-[#1D1D1F]">L2 · Application Insights 对话正文录制（隐私敏感 + 计费）</div>
                <div className="text-[11px] text-[#515154] mt-0.5">
                  允许 OpenTelemetry 采集完整 Prompt 与模型输出正文用于调试审计。
                </div>
              </div>
              <button
                type="button"
                onClick={() =>
                  toggleMeteredGate(
                    "l2_app_insights_prompt_trace",
                    "开启对话正文追踪 (Prompt & Completion Recording) 合规确认",
                    "开启后完整提示词与模型回复将写入你的 Application Insights 实例，可能包含业务代码或敏感信息，并按流量产生 Azure Monitor 存储费用。"
                  )
                }
                className={`shrink-0 rounded-full px-3 py-1 text-[11px] font-medium ${
                  consent.l2_app_insights_prompt_trace ? "bg-emerald-600 text-white" : "bg-white border border-black/15 text-[#1D1D1F]"
                }`}
              >
                {consent.l2_app_insights_prompt_trace ? "✓ 已授权开启" : "点击授权开启"}
              </button>
            </div>

            <div className="flex items-start justify-between gap-3 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4">
              <div>
                <div className="font-semibold text-[#1D1D1F]">L2 · 真实流式拨测授权（上限 $0.50/天自动熔断）</div>
                <div className="text-[11px] text-[#515154] mt-0.5">
                  允许「测速与比价」向真实云端模型发送短流探测；关闭时仅运行 $0 架构基线测算。
                </div>
              </div>
              <button
                type="button"
                onClick={() =>
                  toggleMeteredGate(
                    "l2_live_benchmark_probes",
                    "开启真实云端流式拨测授权",
                    "开启后允许主动发送短文本流式推理以实测真实网络 TTFT（内置 $0.50/天 硬熔断保护）。"
                  )
                }
                className={`shrink-0 rounded-full px-3 py-1 text-[11px] font-medium ${
                  consent.l2_live_benchmark_probes ? "bg-emerald-600 text-white" : "bg-white border border-black/15 text-[#1D1D1F]"
                }`}
              >
                {consent.l2_live_benchmark_probes ? "✓ 已授权开启" : "点击授权开启"}
              </button>
            </div>

            <div className="flex items-start justify-between gap-3 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4">
              <div>
                <div className="font-semibold text-[#1D1D1F]">L2 · 外部付费短信告警通道授权</div>
                <div className="text-[11px] text-[#515154] mt-0.5">
                  开启后允许高危盗刷告警触发付费短信 Webhook（Teams 与邮件通知始终免费可用）。
                </div>
              </div>
              <button
                type="button"
                onClick={() =>
                  toggleMeteredGate(
                    "l2_sms_paid_channel",
                    "开启付费短信告警通道授权",
                    "外部短信网关通常按条计费（约 $0.01/条，系统内置 5 分钟防刷冷却）。确认授权开启？"
                  )
                }
                className={`shrink-0 rounded-full px-3 py-1 text-[11px] font-medium ${
                  consent.l2_sms_paid_channel ? "bg-emerald-600 text-white" : "bg-white border border-black/15 text-[#1D1D1F]"
                }`}
              >
                {consent.l2_sms_paid_channel ? "✓ 已授权开启" : "点击授权开启"}
              </button>
            </div>

            <div className="flex items-start justify-between gap-3 rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/55 p-4 md:col-span-2">
              <div className="flex items-start gap-2">
                <Lock className="h-4 w-4 text-[#0071E3] mt-0.5 shrink-0" />
                <div>
                  <div className="font-semibold text-[#1D1D1F]">L3 · 云端资源写操作管控授权（创建部署 / 扩缩容 / 轮换真实云端密钥）</div>
                  <div className="text-[11px] text-[#515154] mt-0.5">
                    开启后允许管理员在二次确认单中对真实 Azure Foundry 执行变更；关闭时所有写操作自动锁定为本地沙箱预演。
                  </div>
                </div>
              </div>
              <ActionButton
                size="sm"
                variant={consent.l3_allow_resource_mutations ? "primary" : "secondary"}
                label={consent.l3_allow_resource_mutations ? "✓ 已允许受控变更" : "当前锁定只读预演"}
                busyLabel="更新中..."
                doneLabel="授权已更新"
                onClick={() => saveConsent({ ...consent, l3_allow_resource_mutations: !consent.l3_allow_resource_mutations })}
              />
            </div>
          </div>
        </div>
      )}

      {/* Explicit Consent Confirmation Modal */}
      {pendingConsentConfirm && consent && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 backdrop-blur-xs p-4">
          <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-2xl space-y-4">
            <div className="flex items-center gap-2 text-amber-700">
              <AlertTriangle className="h-5 w-5" />
              <h4 className="text-[15px] font-semibold text-[#1D1D1F]">{pendingConsentConfirm.title}</h4>
            </div>
            <p className="text-[13px] leading-relaxed text-[#515154]">{pendingConsentConfirm.costNote}</p>
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setPendingConsentConfirm(null)}
                className="rounded-full px-4 py-1.5 text-[12px] font-medium text-[#515154] hover:bg-[#F5F5F7]"
              >
                暂不开启
              </button>
              <button
                type="button"
                onClick={() => {
                  const next = { ...consent, [pendingConsentConfirm.field]: true };
                  setPendingConsentConfirm(null);
                  void saveConsent(next);
                }}
                className="rounded-full bg-[#1D1D1F] px-5 py-1.5 text-[12px] font-medium text-white hover:bg-black"
              >
                知悉费用与影响，确认授权
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
