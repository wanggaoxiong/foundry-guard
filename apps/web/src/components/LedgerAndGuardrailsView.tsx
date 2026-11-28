import React, { useState } from "react";
import { AlertTriangle, Archive, Bell, Copy, Check, Eye, Play, ShieldBan, Sliders, Trash2, Wrench, X } from "lucide-react";
import { apiFetch, copyTextSafely, formatNumber, formatUsd } from "../lib/api";
import type { AlertEventItem, AlertRetentionPolicy, DirectLedgerBucket, LedgerEntry, Principal } from "../types/api";
import { ActionButton, HelpTip, MaskedSecretInput, ModuleGuideBanner, UndoToastBar } from "./ActionPrimitives";
import { formatBucketClock } from "./AnalyticsCharts";

export const LiveLedgerView: React.FC<{
  entries: LedgerEntry[];
  directBuckets?: DirectLedgerBucket[];
  pricing: Record<string, { input_per_1m: number; cache_read_per_1m: number; cache_write_per_1m: number; output_per_1m: number }>;
  principals: Principal[];
  onRefreshLedger: () => Promise<void>;
}> = ({ entries, directBuckets = [], pricing, principals, onRefreshLedger }) => {
  const [selected, setSelected] = useState<LedgerEntry | null>(null);
  const [ledgerSource, setLedgerSource] = useState<"gateway" | "direct">(() =>
    directBuckets.length > 0 && entries.length === 0 ? "direct" : "gateway"
  );
  const [filterRegion, setFilterRegion] = useState("");
  const [showDrills, setShowDrills] = useState(false);
  const [page, setPage] = useState(1);
  const pageSize = 15;

  const filtered = entries.filter((e) => !filterRegion || e.region === filterRegion);
  const filteredDirect = directBuckets.filter((b) => !filterRegion || b.region === filterRegion);
  const totalPages = Math.max(1, Math.ceil((ledgerSource === "gateway" ? filtered.length : filteredDirect.length) / pageSize));
  const pagedGateway = filtered.slice((page - 1) * pageSize, page * pageSize);

  const simulateNormalCall = async () => {
    await apiFetch("/api/v1/ledger/simulate?scenario=normal", { method: "POST" });
    await onRefreshLedger();
  };

  const simulateTheftAttack = async () => {
    await apiFetch("/api/v1/ledger/simulate?scenario=theft", { method: "POST" });
    await onRefreshLedger();
  };

  const freezePrincipalByEmail = async (email: string) => {
    const target = principals.find((p) => p.email === email);
    if (!target) return;
    await apiFetch(`/api/v1/principals/${target.id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: "frozen" }),
    });
    await onRefreshLedger();
  };

  return (
    <div className="space-y-5">
      <ModuleGuideBanner
        storageKey="live_ledger"
        title="5W1H 全链路实时调用账本"
        summary="毫秒级追踪每一笔请求：谁、从哪个国家 IP、用什么终端、调了哪个 Region 的什么模型、花了多少钱"
        steps={[
          { label: "① 实时零延迟写入", detail: "不同于延迟 10 分钟以上的云端日志，网关账本在响应结束瞬间立即落库。" },
          { label: "② 点击任意行看算式", detail: "点击表格任意记录可滑出右侧抽屉，查看四维缓存计费公式并支持一键封禁。" },
          { label: "③ 内置攻防演练按钮", detail: "右上角可一键模拟正常缓存调用或跨国多 IP 盗刷，直观验证秒级自动熔断。" },
        ]}
      />

      {/* Top Filter & Live Verification Bar */}
      <div className="apple-card p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="inline-flex rounded-xl bg-[#F5F5F7] p-1 text-[12px]">
            <button
              type="button"
              onClick={() => setLedgerSource("gateway")}
              className={`rounded-lg px-3 py-1 font-medium transition ${
                ledgerSource === "gateway" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
              }`}
            >
              受控网关逐笔 5W1H ({entries.length})
            </button>
            <button
              type="button"
              onClick={() => setLedgerSource("direct")}
              className={`rounded-lg px-3 py-1 font-medium transition ${
                ledgerSource === "direct" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
              }`}
            >
              云端直连 15m 聚合桶 ({directBuckets.length})
            </button>
          </div>

          <select
            value={filterRegion}
            onChange={(e) => setFilterRegion(e.target.value)}
            className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1 text-[12px]"
          >
            <option value="">全部 Foundry Regions</option>
            <option value="eastus">eastus</option>
            <option value="eastus2">eastus2</option>
            <option value="swedencentral">swedencentral</option>
            <option value="westus3">westus3</option>
          </select>
        </div>

        <div className="relative flex items-center gap-2">
          <button
            type="button"
            onClick={() => setShowDrills((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-full border border-black/12 bg-white px-3.5 py-1.5 text-[12px] font-medium text-[#1D1D1F] hover:bg-[#F5F5F7]"
          >
            <Wrench className="h-3.5 w-3.5 text-[#0071E3]" /> 攻防与探测演练
          </button>

          {showDrills && (
            <div className="absolute right-0 top-full z-30 mt-2 w-72 rounded-2xl border border-black/10 bg-white p-3 shadow-xl space-y-2">
              <div className="text-[11px] text-[#86868B]">
                使用隔离虚拟身份 `canary-sim@sandbox.local` 演练，绝不污染或冻结真实员工账号
              </div>
              <ActionButton
                size="full"
                variant="secondary"
                label="发起标准缓存探测 (/v1/responses)"
                busyLabel="调用写入中..."
                doneLabel="已记录至账本"
                icon={<Play className="h-3.5 w-3.5 text-[#0071E3]" />}
                onClick={simulateNormalCall}
              />
              <ActionButton
                size="full"
                variant="amber"
                label="模拟跨国多 IP 盗刷告警"
                busyLabel="演练触发中..."
                doneLabel="已写入演练告警"
                icon={<AlertTriangle className="h-3.5 w-3.5" />}
                onClick={simulateTheftAttack}
              />
            </div>
          )}
        </div>
      </div>

      {/* Minimalist High-Density Ledger Table (Gateway 5W1H vs Direct Cloud 15m Buckets) */}
      {ledgerSource === "direct" ? (
        <div className="apple-card overflow-hidden">
          <div className="border-b border-black/[0.05] bg-emerald-50/50 px-4 py-2.5 text-[11px] text-emerald-900">
            以下为通过 <strong>Azure Monitor</strong> 零侵入捕获的真实云端直连 15 分钟聚合流水（如未走网关的原生 Codex / SDK）。因未经过网关代理，仅记录资源与模型级四维用量；接入内置网关（`:8787/v1`）即可解锁具体调用人与客户端 IP 级 5W1H 审计。
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead>
                <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/70 text-[11px] uppercase tracking-wider text-[#86868B]">
                  <th className="px-4 py-3">时段 (本地时间)</th>
                  <th className="px-4 py-3">Foundry 资源 & Region</th>
                  <th className="px-4 py-3">部署 / 模型</th>
                  <th className="px-4 py-3 text-right">调用次数</th>
                  <th className="px-4 py-3 text-right">Input (未命中)</th>
                  <th className="px-4 py-3 text-right">Cache Read</th>
                  <th className="px-4 py-3 text-right">Output 输出</th>
                  <th className="px-4 py-3 text-right">实付总额 & 参考单价</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.05]">
                {filteredDirect.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-4 py-8 text-center text-[#86868B]">
                      当前暂无 Azure Monitor 云端直连聚合流水记录。
                    </td>
                  </tr>
                ) : (
                  filteredDirect.map((b) => (
                    <tr key={b.bucket_id} className="hover:bg-[#F5F5F7]/60">
                      <td className="px-4 py-3 font-mono-tabular text-[#515154]">
                        {formatBucketClock(b.bucket_timestamp, b.bucket_timestamp.slice(11, 16), true, true)}
                      </td>
                      <td className="px-4 py-3 font-mono-tabular">
                        <span className="font-medium text-[#1D1D1F]">{b.resource_name}</span>
                        <span className="ml-1.5 rounded bg-[#F5F5F7] px-1.5 py-0.5 text-[10px] text-[#515154]">{b.region}</span>
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-semibold text-[#1D1D1F]">{b.deployment_name}</div>
                        <div className="text-[10px] text-[#86868B] font-mono-tabular">{b.model_name}</div>
                      </td>
                      <td className="px-4 py-3 text-right font-mono-tabular font-semibold">{b.requests_count}</td>
                      <td className="px-4 py-3 text-right font-mono-tabular">
                        <div>{formatNumber(b.uncached_input_tokens)}</div>
                        <div className="text-[10px] text-[#86868B]">{formatUsd(b.input_cost_usd)} @ ${b.input_rate_per_1m}/M</div>
                      </td>
                      <td className="px-4 py-3 text-right font-mono-tabular">
                        <div className="text-indigo-600">{formatNumber(b.cache_read_tokens)}</div>
                        <div className="text-[10px] text-[#86868B]">{formatUsd(b.cache_read_cost_usd)} @ ${b.cache_read_rate_per_1m}/M</div>
                      </td>
                      <td className="px-4 py-3 text-right font-mono-tabular">
                        <div className="text-[#0071E3]">{formatNumber(b.output_tokens)}</div>
                        <div className="text-[10px] text-[#86868B]">{formatUsd(b.output_cost_usd)} @ ${b.output_rate_per_1m}/M</div>
                      </td>
                      <td className="px-4 py-3 text-right font-mono-tabular font-semibold text-[#1D1D1F]">
                        {formatUsd(b.cost_usd)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
      <div className="apple-card overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead>
              <tr className="border-b border-black/[0.06] bg-[#F5F5F7]/70 text-[11px] uppercase tracking-wider text-[#86868B]">
                <th className="px-4 py-3">时间 (UTC)</th>
                <th className="px-4 py-3">谁调用 (Who)</th>
                <th className="px-4 py-3">来源与终端 (Where)</th>
                <th className="px-4 py-3">鉴权模式</th>
                <th className="px-4 py-3">Region / 模型</th>
                <th className="px-4 py-3">四维 Tokens (In / C-Read / C-Write / Out)</th>
                <th className="px-4 py-3">费用 / 缓存省</th>
                <th className="px-4 py-3 text-right">状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.05]">
              {pagedGateway.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-[#86868B]">
                    当前筛选范围内暂无受控网关逐笔流水。可将客户端 `base_url` 指向 `http://127.0.0.1:8787/v1`，或切换上方「云端直连 15m 聚合桶」查看旁路流量。
                  </td>
                </tr>
              ) : (
              pagedGateway.map((item) => (
                <tr
                  key={item.id}
                  onClick={() => setSelected(item)}
                  className="cursor-pointer transition hover:bg-[#F5F5F7]/70"
                >
                  <td className="px-4 py-3 font-mono-tabular text-[#86868B]">
                    {item.timestamp.slice(11, 19)}
                  </td>
                  <td className="px-4 py-3">
                    <div className="font-medium text-[#1D1D1F]">{item.principal_email}</div>
                    <div className="text-[11px] text-[#86868B]">{item.team}</div>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular">
                    <div className="text-[#1D1D1F]">{item.geo_location}</div>
                    <div className="text-[11px] text-[#86868B]">{item.client_ip} · {item.client_tool}</div>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular text-[11px] text-[#515154]">
                    {item.auth_mode}
                  </td>
                  <td className="px-4 py-3 font-mono-tabular">
                    <span className="rounded bg-[#F5F5F7] px-1.5 py-0.5 text-[11px] mr-1">{item.region}</span>
                    <span className="font-medium text-[#1D1D1F]">{item.deployment_name}</span>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular text-[11px]">
                    <span>{formatNumber(item.uncached_input_tokens)}</span>
                    <span className="mx-1 text-[#86868B]">/</span>
                    <span className="text-indigo-600 font-semibold">{formatNumber(item.cache_read_tokens)}</span>
                    <span className="mx-1 text-[#86868B]">/</span>
                    <span className="text-amber-600">{formatNumber(item.cache_write_tokens)}</span>
                    <span className="mx-1 text-[#86868B]">/</span>
                    <span>{formatNumber(item.output_tokens)}</span>
                  </td>
                  <td className="px-4 py-3 font-mono-tabular">
                    <div className="font-semibold text-[#1D1D1F]">{formatUsd(item.cost_usd)}</div>
                    {item.cache_savings_usd > 0 && (
                      <div className="text-[10px] text-emerald-600">省 {formatUsd(item.cache_savings_usd)}</div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right font-mono-tabular">
                    <span
                      className={`inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        item.status_code < 400
                          ? "bg-emerald-500/10 text-emerald-700"
                          : "bg-red-500/10 text-red-700"
                      }`}
                    >
                      {item.status_code} · {item.latency_ms}ms
                    </span>
                  </td>
                </tr>
              )))}
            </tbody>
          </table>
        </div>
        {totalPages > 1 && (
          <div className="flex items-center justify-between border-t border-black/[0.06] px-4 py-2.5 text-[11px] text-[#515154]">
            <span>共 {filtered.length} 条记录 · 第 {page}/{totalPages} 页</span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="rounded-lg border border-black/10 px-2.5 py-1 disabled:opacity-40"
              >
                上一页
              </button>
              <button
                type="button"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                className="rounded-lg border border-black/10 px-2.5 py-1 disabled:opacity-40"
              >
                下一页
              </button>
            </div>
          </div>
        )}
      </div>
      )}

      {/* Apple Slide-Over Request Inspector Drawer */}
      {selected && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/20 backdrop-blur-xs" onClick={() => setSelected(null)}>
          <div
            className="h-full w-full max-w-lg bg-white p-6 shadow-2xl overflow-y-auto space-y-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between border-b border-black/[0.06] pb-4">
              <div>
                <div className="text-[11px] font-mono-tabular uppercase tracking-wider text-[#86868B]">{selected.id}</div>
                <h3 className="text-[17px] font-semibold text-[#1D1D1F] mt-0.5">请求全链路审计与四维算费单</h3>
              </div>
              <button type="button" onClick={() => setSelected(null)} className="rounded-full p-1 hover:bg-[#F5F5F7]">
                <X className="h-5 w-5 text-[#86868B]" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-3 text-[12px]">
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">调用身份 (Who)</div>
                <div className="font-semibold text-[#1D1D1F] mt-0.5">{selected.principal_email}</div>
                <div className="text-[11px] text-[#515154]">{selected.team} · {selected.auth_mode}</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">地理位置与客户端 (Where)</div>
                <div className="font-semibold text-[#1D1D1F] mt-0.5">{selected.geo_location}</div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">{selected.client_ip} · {selected.client_tool}</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">Foundry 目标资源</div>
                <div className="font-semibold text-[#1D1D1F] mt-0.5">{selected.region} / {selected.deployment_name}</div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">{selected.resource_name} ({selected.wire_api})</div>
              </div>
              <div className="rounded-xl bg-[#F5F5F7] p-3">
                <div className="text-[#86868B]">响应时延拆解</div>
                <div className="font-semibold font-mono-tabular text-[#1D1D1F] mt-0.5">TTFT {selected.ttft_ms}ms / 总 {selected.latency_ms}ms</div>
                <div className="font-mono-tabular text-[11px] text-[#515154]">HTTP {selected.status_code}</div>
              </div>
            </div>

            {(() => {
              const rate = pricing[selected.model_name] || {
                input_per_1m: 2.5,
                cache_read_per_1m: 0.25,
                cache_write_per_1m: 2.5,
                output_per_1m: 10.0,
              };
              return (
                <div className="rounded-2xl border border-black/[0.07] p-4 space-y-2.5 text-[12px] font-mono-tabular">
                  <div className="font-sans font-semibold text-[#1D1D1F]">4D Token 计费公式明细</div>
                  <div className="flex justify-between">
                    <span>Uncached Input ({selected.uncached_input_tokens.toLocaleString()} × ${rate.input_per_1m}/1M)</span>
                    <span>${((selected.uncached_input_tokens * rate.input_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="flex justify-between text-indigo-600">
                    <span>Cache Read ({selected.cache_read_tokens.toLocaleString()} × ${rate.cache_read_per_1m}/1M)</span>
                    <span>${((selected.cache_read_tokens * rate.cache_read_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="flex justify-between text-amber-600">
                    <span>Cache Write ({selected.cache_write_tokens.toLocaleString()} × ${rate.cache_write_per_1m}/1M)</span>
                    <span>${((selected.cache_write_tokens * rate.cache_write_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span>Output ({selected.output_tokens.toLocaleString()} [含推理 {selected.reasoning_tokens}] × ${rate.output_per_1m}/1M)</span>
                    <span>${((selected.output_tokens * rate.output_per_1m) / 1e6).toFixed(6)}</span>
                  </div>
                  <div className="border-t border-black/10 pt-2 flex justify-between font-semibold text-[13px] text-[#1D1D1F]">
                    <span>本次实付 / 缓存净省</span>
                    <span>{formatUsd(selected.cost_usd)} (省 {formatUsd(selected.cache_savings_usd)})</span>
                  </div>
                </div>
              );
            })()}

            <div className="flex items-center justify-between pt-2">
              <button
                type="button"
                onClick={() => {
                  void freezePrincipalByEmail(selected.principal_email);
                  setSelected(null);
                }}
                className="inline-flex items-center gap-1.5 rounded-full bg-red-600 px-4 py-2 text-[12px] font-medium text-white hover:bg-red-700"
              >
                <ShieldBan className="h-4 w-4" /> 一键冻结该调用方 ({selected.principal_email})
              </button>
              <button
                type="button"
                onClick={() => setSelected(null)}
                className="rounded-full bg-[#F5F5F7] px-4 py-2 text-[12px] font-medium text-[#1D1D1F]"
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export const FleetAndGuardrailsView: React.FC<{
  codexFleet: Record<string, unknown>;
  alertsData: {
    rules: Array<{
      id: string;
      name: string;
      metric_type: string;
      threshold: number;
      window_minutes: number;
      channels: string[];
      auto_freeze: number;
      auto_rotate_keys: number;
      enabled: number;
    }>;
    events: AlertEventItem[];
    archived_events?: AlertEventItem[];
    counts?: { active: number; archived: number };
    retention_policy?: Partial<AlertRetentionPolicy>;
    channels_config: {
      email_to: string;
      smtp_host: string;
      smtp_port?: number;
      smtp_user?: string;
      smtp_password?: string;
      smtp_from?: string;
      smtp_use_tls?: boolean;
      sms_to: string;
      sms_webhook_url: string;
      teams_webhook_url: string;
    };
  };
  availableModels: string[];
  sectionMode?: "all" | "codex" | "alerts";
  onRefresh: () => Promise<void>;
}> = ({ codexFleet, alertsData, availableModels, sectionMode = "all", onRefresh }) => {
  const codexCandidateModels = Array.from(
    new Set([
      "gpt-6.2-terra",
      "gpt-6.2-sol",
      "gpt-6.2-astra",
      "gpt-6.1-luna",
      ...availableModels,
    ])
  );
  const [model, setModel] = useState(
    String(codexFleet.model && codexFleet.model !== "gpt-5.4" ? codexFleet.model : "gpt-6.2-terra")
  );
  const [effort, setEffort] = useState(String(codexFleet.reasoning_effort || "medium"));
  const [baseUrl, setBaseUrl] = useState(String(codexFleet.base_url || "http://127.0.0.1:8787/v1"));
  const [wireApi, setWireApi] = useState(String(codexFleet.wire_api || "responses"));
  const [copied, setCopied] = useState(false);

  const [emailTo, setEmailTo] = useState(alertsData.channels_config.email_to || "secops@contoso.com");
  const [smtpHost, setSmtpHost] = useState(alertsData.channels_config.smtp_host || "");
  const [smtpPort, setSmtpPort] = useState(Number(alertsData.channels_config.smtp_port || 587));
  const [smtpUser, setSmtpUser] = useState(alertsData.channels_config.smtp_user || "");
  const [smtpPassword, setSmtpPassword] = useState(alertsData.channels_config.smtp_password || "");
  const [smtpFrom, setSmtpFrom] = useState(alertsData.channels_config.smtp_from || "");
  const [smtpUseTls, setSmtpUseTls] = useState(alertsData.channels_config.smtp_use_tls !== false);
  const [smsTo, setSmsTo] = useState(alertsData.channels_config.sms_to || "+8613800138000");
  const [teamsUrl, setTeamsUrl] = useState(alertsData.channels_config.teams_webhook_url || "");
  const [showSmtpPanel, setShowSmtpPanel] = useState(Boolean(alertsData.channels_config.smtp_host));
  const [showChannelsDrawer, setShowChannelsDrawer] = useState(false);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  // Alert Inbox & Auto-Archive State
  const [alertTab, setAlertTab] = useState<"active" | "archived" | "policy">("active");
  const [alertPage, setAlertPage] = useState(1);
  const [optimisticArchivedIds, setOptimisticArchivedIds] = useState<Set<string>>(new Set());
  const [undoAlert, setUndoAlert] = useState<{ id: string; title: string } | null>(null);
  const [autoArchiveOnAck, setAutoArchiveOnAck] = useState<boolean>(
    alertsData.retention_policy?.auto_archive_on_ack !== false
  );
  const [staleDays, setStaleDays] = useState<number>(
    Number(alertsData.retention_policy?.auto_archive_stale_days || 7)
  );
  const [purgeDays, setPurgeDays] = useState<number>(
    Number(alertsData.retention_policy?.purge_archived_after_days || 90)
  );

  const handleAckAndArchive = async (ev: AlertEventItem) => {
    setOptimisticArchivedIds((prev) => new Set(prev).add(ev.id));
    setUndoAlert({ id: ev.id, title: ev.title });
    await apiFetch(`/api/v1/alerts/${ev.id}/ack?archive=true`, { method: "POST" });
    await onRefresh();
  };

  const handleUndoArchive = async (alertId: string) => {
    setOptimisticArchivedIds((prev) => {
      const next = new Set(prev);
      next.delete(alertId);
      return next;
    });
    await apiFetch(`/api/v1/alerts/${alertId}/unarchive`, { method: "POST" });
    await onRefresh();
  };

  const handleArchiveAllActive = async () => {
    await apiFetch("/api/v1/alerts/archive-all", { method: "POST" });
    setAlertPage(1);
    await onRefresh();
  };

  const handlePurgeArchived = async () => {
    await apiFetch("/api/v1/alerts/archived?older_than_days=0", { method: "DELETE" });
    setAlertPage(1);
    await onRefresh();
  };

  const handleSaveRetentionPolicy = async () => {
    await apiFetch("/api/v1/alerts/retention", {
      method: "PUT",
      body: JSON.stringify({
        auto_archive_on_ack: autoArchiveOnAck,
        auto_archive_stale_days: staleDays,
        purge_archived_after_days: purgeDays,
        max_rotation_logs_keep: 50,
        max_benchmark_runs_keep: 30,
      }),
    });
    setSavedMsg("自动归档与保留期策略已保存并立即完成历史收敛！");
    await onRefresh();
  };

  const saveCodexFleet = async () => {
    await apiFetch("/api/v1/codex/fleet", {
      method: "PUT",
      body: JSON.stringify({
        provider_id: "foundry-guard",
        provider_name: "Azure Foundry (Guard Managed)",
        model,
        reasoning_effort: effort,
        base_url: baseUrl,
        wire_api: wireApi,
        multi_agent: true,
        sync_to_gateway: true,
      }),
    });
    setSavedMsg("Codex 全局参数已保存并递增版本号，终端同步即刻生效！");
    await onRefresh();
  };

  const persistAlertChannels = async () => {
    await apiFetch("/api/v1/alerts/channels", {
      method: "PUT",
      body: JSON.stringify({
        email_to: emailTo,
        smtp_host: smtpHost,
        smtp_port: smtpPort,
        smtp_user: smtpUser,
        smtp_password: smtpPassword,
        smtp_from: smtpFrom || smtpUser || "foundry-guard@contoso.com",
        smtp_use_tls: smtpUseTls,
        sms_to: smsTo,
        sms_webhook_url: alertsData.channels_config.sms_webhook_url || "",
        teams_webhook_url: teamsUrl,
      }),
    });
  };

  const saveChannelsOnly = async () => {
    await persistAlertChannels();
    setSavedMsg("告警通知通道（Teams Webhook / SMTP 加密凭据 / 短信）已加密保存至信封保险库！");
    await onRefresh();
  };

  const testChannelDelivery = async (channel: "all" | "teams" | "email") => {
    await persistAlertChannels();
    await apiFetch(`/api/v1/alerts/test?channel=${channel}`, { method: "POST" });
    setSavedMsg(
      channel === "teams"
        ? "已保存并向 Microsoft Teams Webhook 投递 Adaptive Card 测试卡片！"
        : channel === "email"
        ? "已保存并通过 SMTP 通道发送测试告警邮件（未填 SMTP Host 时记入本地审计流水）！"
        : "已保存并触发 Teams + 邮件 + 短信全通道连通性测试告警！"
    );
    await onRefresh();
  };

  const syncCommand = `python3 packages/codex-sync/foundry-codex-sync.py --sandbox --server http://127.0.0.1:8787 --email alice@contoso.com`;
  const rollbackCommand = `python3 packages/codex-sync/foundry-codex-sync.py --rollback`;
  const [sandboxStatus, setSandboxStatus] = useState<string | null>(null);
  const [simDiffPreview, setSimDiffPreview] = useState<string | null>(null);
  const [rolloutStage, setRolloutStage] = useState<string>(
    String((alertsData as { governance_stage?: { rollout_stage?: string } }).governance_stage?.rollout_stage || "stage_2_guardrail")
  );

  const previewCodexLosslessDiff = async () => {
    const res = await apiFetch<{ rendered_toml: string; unified_diff: string; shell_export_preview: string }>(
      "/api/v1/codex/profile?preview_only=true"
    );
    setSimDiffPreview(
      `${res.rendered_toml}\n# --- Shell Export Block ---\n${res.shell_export_preview}`
    );
  };

  const changeRolloutStage = async (nextStage: string) => {
    setRolloutStage(nextStage);
    await apiFetch("/api/v1/governance/stage", {
      method: "PUT",
      body: JSON.stringify({ rollout_stage: nextStage, display_currency: "USD", usd_to_cny_rate: 7.25, ptu_hourly_rate_usd: 2.0 }),
    });
    setSavedMsg(`已切换安全治理阶段为 ${nextStage === "stage_1_observe" ? "Stage 1 观察免封模式（VPN 切网零误杀）" : nextStage === "stage_3_enforce" ? "Stage 3 严格硬熔断模式" : "Stage 2 智能护栏模式"}`);
    await onRefresh();
  };

  const runSandboxSync = async () => {
    const res = await apiFetch<{ snapshot_id: string; config_file: string }>("/api/v1/codex/sandbox-sync", { method: "POST" });
    setSandboxStatus(`沙箱同步完成（快照 ${res.snapshot_id}），隔离写入 ${res.config_file}，本机 ~/.codex 未受任何改动。`);
  };

  const runSandboxRollback = async () => {
    try {
      const res = await apiFetch<{ snapshot_id: string }>("/api/v1/codex/sandbox-rollback", { method: "POST" });
      setSandboxStatus(`已一键回滚至快照 ${res.snapshot_id}，配置文件与环境块已精确还原！`);
    } catch (err) {
      setSandboxStatus(`提示：${(err as Error).message}`);
    }
  };

  const tomlPreview = `# Managed by Foundry Guard (revision ${String(codexFleet.revision || 1)})
model = "${model}"
model_provider = "foundry-guard"
model_reasoning_effort = "${effort}"

[model_providers.foundry-guard]
name = "Azure Foundry (Guard Managed)"
base_url = "${baseUrl}"
env_key = "AZURE_API_KEY"
wire_api = "${wireApi}"`;

  const showCodex = sectionMode === "all" || sectionMode === "codex";
  const showAlerts = sectionMode === "all" || sectionMode === "alerts";

  const activeEvents = alertsData.events.filter((ev) => !optimisticArchivedIds.has(ev.id));
  const archivedEvents = alertsData.archived_events || [];
  const currentAlertList = alertTab === "active" ? activeEvents : archivedEvents;
  const alertPageSize = 6;
  const totalAlertPages = Math.max(1, Math.ceil(currentAlertList.length / alertPageSize));
  const safeAlertPage = Math.min(alertPage, totalAlertPages);
  const pagedAlerts = currentAlertList.slice((safeAlertPage - 1) * alertPageSize, safeAlertPage * alertPageSize);

  return (
    <div className="space-y-5">
      <ModuleGuideBanner
        storageKey={sectionMode === "codex" ? "codex_only" : "alerts_only"}
        title={
          sectionMode === "codex"
            ? "Codex 终端参数中心"
            : sectionMode === "alerts"
            ? "防盗刷熔断与告警归档中心"
            : "Codex 参数与防盗刷熔断中心"
        }
        summary="点击右侧 ? 查看沙箱无损同步与告警自动归档机制"
        steps={[
          { label: "① 零风险沙箱演练", detail: "点击「沙箱试同步」仅写入隔离目录，绝不修改本机 ~/.codex/config.toml。" },
          { label: "② 确认即自动归档", detail: "点击「确认并归档」立即移出待处置收件箱，避免历史告警无限堆积。" },
          { label: "③ 真实投递可溯源", detail: "严格区分真实外发（Teams/邮件已送达）与仅本地审计落库。" },
        ]}
      />

      {savedMsg && (
        <div className="apple-card px-4 py-2.5 text-[12.5px] text-emerald-800 bg-emerald-50/70 border-emerald-500/20 flex items-center justify-between">
          <span>✓ {savedMsg}</span>
          <button type="button" onClick={() => setSavedMsg(null)} className="text-[11px] text-emerald-900 hover:underline">
            关闭
          </button>
        </div>
      )}

      <div className={sectionMode === "all" ? "grid grid-cols-1 gap-6 lg:grid-cols-2" : "space-y-5"}>
        {/* 1. Codex Fleet Remote Parameter Management */}
        {showCodex && (
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sliders className="h-4 w-4 text-[#0071E3]" />
              <div>
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                  Codex 终端远程参数模板
                  <HelpTip
                    term="何时需要改 Codex 配置？:8787/v1 是什么？"
                    what="个人单兵开发直连微软云无需改配置（走路径 1 Monitor 自动统计）；团队多成员分发时可将 base_url 指向 :8787/v1（本平台受控反向代理入口，底层免密转发至东美/东美2 云端模型），实现员工零真 Key 与异常 IP 10ms 断流。"
                    tip="同步时自动保留开发者原有的 [mcp_servers] 配置块，随时可一行 --rollback 回滚。"
                  />
                </h3>
              </div>
            </div>
            <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular">
              Rev #{String(codexFleet.revision || 1)}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-[13px]">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">默认模型部署（优先新一代 6.2 系列）</label>
              <select
                value={model}
                onChange={(e) => setModel(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2"
              >
                {codexCandidateModels.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">Reasoning Effort</label>
              <select
                value={effort}
                onChange={(e) => setEffort(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2"
              >
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">受控网关 Base URL</label>
              <input
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              />
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">Wire API 协议</label>
              <select
                value={wireApi}
                onChange={(e) => setWireApi(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular text-[12px]"
              >
                <option value="responses">responses (/v1/responses)</option>
                <option value="chat">chat (/v1/chat/completions)</option>
              </select>
            </div>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between text-[11px]">
              <span className="text-[#86868B]">无损段落合并预览（自动保留开发者私有 `[mcp_servers]`）</span>
              <button
                type="button"
                onClick={() => void previewCodexLosslessDiff()}
                className="inline-flex items-center gap-1 text-[#0071E3] font-medium hover:underline"
              >
                <Eye className="h-3 w-3" /> 预览完整无损合并结果
              </button>
            </div>
            <pre className="rounded-xl bg-[#1D1D1F] p-3.5 text-[11px] text-white/90 font-mono-tabular overflow-x-auto max-h-48">
              {simDiffPreview || tomlPreview}
            </pre>
          </div>

          <div className="space-y-2 rounded-xl bg-[#F5F5F7] p-3 text-[11px] font-mono-tabular">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate" title={syncCommand}>沙箱测试: {syncCommand}</span>
              <button
                type="button"
                onClick={async () => {
                  const ok = await copyTextSafely(syncCommand);
                  if (ok) {
                    setCopied(true);
                    setTimeout(() => setCopied(false), 1500);
                  }
                }}
                className="shrink-0 inline-flex items-center gap-1 text-[#0071E3]"
              >
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />} 复制命令
              </button>
            </div>
            <div className="text-[#515154]">正式环境一键回滚: {rollbackCommand}</div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <ActionButton
              variant="secondary"
              label="沙箱试同步 (不碰真实 ~/.codex)"
              busyLabel="写入沙箱中..."
              doneLabel="沙箱已同步"
              actionHint="仅在 .foundry-guard-data/codex-sandbox 内生成测试配置，你的本机 ~/.codex 100% 不受影响"
              onClick={runSandboxSync}
            />
            <ActionButton
              variant="amber"
              label="一键回滚快照验证"
              busyLabel="还原快照中..."
              doneLabel="快照已还原"
              actionHint="从上一次自动快照精确还原沙箱内的 config.toml 与环境变量"
              onClick={runSandboxRollback}
            />
          </div>

          {sandboxStatus && (
            <div className="rounded-xl bg-[#F5F5F7] px-3 py-2 text-[12px] text-[#1D1D1F]">
              {sandboxStatus}
            </div>
          )}

          <ActionButton
            size="full"
            label="保存并发布 Codex 全局配置版本"
            busyLabel="正在递增版本并发布..."
            doneLabel="新版本已生效"
            actionHint="保存至控制面数据库并递增 Revision 版本号（毫秒级生效，不阻塞网络）"
            onClick={saveCodexFleet}
          />
        </div>
        )}

        {/* 2. Multi-Channel Alerting & Guardrail Rules (Compact Foldable Channel Config) */}
        {showAlerts && (
        <div className="apple-card p-6 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Bell className="h-4 w-4 text-[#0071E3]" />
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                熔断规则与外发通知配置
                <HelpTip
                  term="分阶段护栏 (Stage 1 / 2 / 3)"
                  what="Stage 1 仅记录告警不封号（防止员工切 VPN 误封）；Stage 2 结合企业 NAT 白名单智能熔断；Stage 3 严格多 IP 秒级冻结。"
                />
              </h3>
            </div>
            <div className="flex items-center gap-2">
              <select
                value={rolloutStage}
                onChange={(e) => void changeRolloutStage(e.target.value)}
                className="rounded-full border border-black/10 bg-[#F5F5F7] px-3 py-1 text-[11px] font-medium text-[#1D1D1F]"
              >
                <option value="stage_1_observe">Stage 1 · 观察免封号</option>
                <option value="stage_2_guardrail">Stage 2 · 智能护栏</option>
                <option value="stage_3_enforce">Stage 3 · 严格硬熔断</option>
              </select>
              <button
                type="button"
                onClick={() => setShowChannelsDrawer((v) => !v)}
                className="rounded-full border border-black/10 bg-white px-3 py-1 text-[11px] font-medium text-[#0071E3] hover:bg-[#F5F5F7]"
              >
                {showChannelsDrawer ? "收起渠道参数" : "配置 Teams / SMTP 通道"}
              </button>
            </div>
          </div>

          {showChannelsDrawer && (
          <div className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/45 p-4 space-y-3">
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 text-[12px]">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">安全告警接收邮箱</label>
              <input
                value={emailTo}
                onChange={(e) => setEmailTo(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">紧急短信通知号码 (ACS / Webhook)</label>
              <input
                value={smsTo}
                onChange={(e) => setSmsTo(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>
            <div className="sm:col-span-2 space-y-1.5">
              <div className="flex items-center justify-between">
                <label className="block text-[11px] text-[#86868B]">
                  Microsoft Teams Incoming Webhook URL（填入后即刻真实推送 Adaptive Card）
                </label>
                <HelpTip
                  term="如何获取 Teams Webhook？"
                  what="在 Microsoft Teams 目标频道右上角点击「... → Workflows / 连接器 → 当收到 Webhook 请求时发布到频道」，复制生成的 HTTPS URL 粘贴至此处即可，无需额外装插件。"
                />
              </div>
              <input
                placeholder="https://contoso.webhook.office.com/webhookb2/... 或 Power Automate Webhook URL"
                value={teamsUrl}
                onChange={(e) => setTeamsUrl(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>

            {/* Expandable Full Enterprise SMTP Server Config */}
            <div className="sm:col-span-2 rounded-2xl border border-black/[0.07] bg-[#F5F5F7]/55 p-3.5 space-y-3">
              <div className="flex items-center justify-between">
                <div>
                  <div className="text-[12px] font-semibold text-[#1D1D1F]">
                    企业邮件发信服务器配置 (SMTP / Office 365 / SendGrid)
                  </div>
                  <div className="text-[10.5px] text-[#86868B]">
                    密码使用 AES-GCM 派生的 EnvelopeCipher 信封加密落盘，未配置时邮件告警仅写入下方本地审计流水
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setShowSmtpPanel((v) => !v)}
                  className="rounded-full bg-white border border-black/10 px-3 py-1 text-[11px] font-medium text-[#0071E3]"
                >
                  {showSmtpPanel ? "收起 SMTP 参数" : "展开配置 SMTP"}
                </button>
              </div>

              {showSmtpPanel && (
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 pt-1 text-[12px]">
                  <div>
                    <label className="block text-[10.5px] text-[#86868B] mb-1">SMTP 服务器主机 (Host)</label>
                    <input
                      placeholder="smtp.office365.com"
                      value={smtpHost}
                      onChange={(e) => setSmtpHost(e.target.value)}
                      className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 font-mono-tabular"
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="block text-[10.5px] text-[#86868B] mb-1">端口 (Port)</label>
                      <input
                        type="number"
                        value={smtpPort}
                        onChange={(e) => setSmtpPort(Number(e.target.value) || 587)}
                        className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 font-mono-tabular"
                      />
                    </div>
                    <div className="flex items-end pb-1.5">
                      <label className="flex items-center gap-1.5 text-[11px] text-[#515154] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={smtpUseTls}
                          onChange={(e) => setSmtpUseTls(e.target.checked)}
                        />
                        <span>启用 STARTTLS</span>
                      </label>
                    </div>
                  </div>
                  <div>
                    <label className="block text-[10.5px] text-[#86868B] mb-1">SMTP 登录账号 (Username)</label>
                    <input
                      placeholder="secops-bot@contoso.com"
                      value={smtpUser}
                      onChange={(e) => setSmtpUser(e.target.value)}
                      className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 font-mono-tabular"
                    />
                  </div>
                  <div>
                    <label className="block text-[10.5px] text-[#86868B] mb-1">发件人显示邮箱 (From)</label>
                    <input
                      placeholder="foundry-guard@contoso.com"
                      value={smtpFrom}
                      onChange={(e) => setSmtpFrom(e.target.value)}
                      className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 font-mono-tabular"
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label className="block text-[10.5px] text-[#86868B] mb-1">SMTP 应用专用密码 / API Key（信封加密保存）</label>
                    <MaskedSecretInput
                      value={smtpPassword}
                      onChange={setSmtpPassword}
                      placeholder="输入 SMTP 授权码或留空保持已存密文"
                    />
                  </div>
                </div>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <ActionButton
              size="full"
              variant="secondary"
              label="保存通道配置"
              busyLabel="加密保存中..."
              doneLabel="配置已保存"
              onClick={saveChannelsOnly}
            />
            <ActionButton
              size="full"
              variant="blue"
              label="试投 Teams 卡片"
              busyLabel="推送 Teams..."
              doneLabel="Teams 已投递"
              onClick={() => testChannelDelivery("teams")}
            />
            <ActionButton
              size="full"
              variant="primary"
              label="试投邮件 / 全渠道"
              busyLabel="投递告警中..."
              doneLabel="测试告警已发"
              onClick={() => testChannelDelivery("email")}
            />
          </div>
          </div>
          )}

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 pt-0.5">
            {alertsData.rules.map((r) => (
              <div key={r.id} className="rounded-xl border border-black/[0.05] bg-[#F5F5F7]/50 px-3.5 py-2.5 flex items-center justify-between text-[12px]">
                <div className="min-w-0 pr-2">
                  <div className="font-medium text-[#1D1D1F] truncate">{r.name}</div>
                  <div className="text-[10.5px] text-[#86868B] font-mono-tabular">
                    阈值 {r.threshold} / {r.window_minutes}m · {r.auto_freeze ? "自动冻结" : "仅告警"}
                  </div>
                </div>
                <span className="shrink-0 rounded-full bg-emerald-500/10 px-2 py-0.5 text-[10.5px] font-medium text-emerald-700">
                  启用中
                </span>
              </div>
            ))}
          </div>
        </div>
        )}
      </div>

      {/* Inbox-Zero Alert Stream with Auto-Archive, Honest Delivery Badges & Pagination */}
      {showAlerts && (
      <div className="apple-card p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
              实时告警处置收件箱
              <HelpTip
                term="告警收件箱清零与归档生命周期"
                what="点击「确认并归档」后，该条告警立即从待处置列表移入「已归档历史」（支持 3.5 秒撤回）；同时后台按保留期自动归档超时告警并定期清理陈旧归档，彻底杜绝列表无限拉长。"
              />
            </h3>

            <div className="inline-flex rounded-xl bg-[#F5F5F7] p-0.5 text-[11.5px]">
              <button
                type="button"
                onClick={() => {
                  setAlertTab("active");
                  setAlertPage(1);
                }}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  alertTab === "active" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                待处置 ({activeEvents.length})
              </button>
              <button
                type="button"
                onClick={() => {
                  setAlertTab("archived");
                  setAlertPage(1);
                }}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  alertTab === "archived" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                已归档 ({archivedEvents.length})
              </button>
              <button
                type="button"
                onClick={() => setAlertTab("policy")}
                className={`rounded-lg px-3 py-1 font-medium transition ${
                  alertTab === "policy" ? "bg-white text-[#1D1D1F] shadow-2xs" : "text-[#515154]"
                }`}
              >
                自动归档策略
              </button>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {alertTab === "active" && activeEvents.length > 0 && (
              <ActionButton
                size="sm"
                variant="secondary"
                icon={<Archive className="h-3.5 w-3.5" />}
                label="一键全部确认归档"
                busyLabel="归档中..."
                doneLabel="已全部归档"
                onClick={handleArchiveAllActive}
              />
            )}
            {alertTab === "archived" && archivedEvents.length > 0 && (
              <ActionButton
                size="sm"
                variant="danger"
                icon={<Trash2 className="h-3.5 w-3.5" />}
                label="清空已归档记录"
                busyLabel="清理中..."
                doneLabel="已清空"
                onClick={handlePurgeArchived}
              />
            )}
          </div>
        </div>

        {alertTab === "policy" ? (
          <div className="rounded-2xl border border-black/[0.06] bg-[#F5F5F7]/60 p-4 space-y-3 text-[12px]">
            <label className="flex items-center gap-2 font-medium text-[#1D1D1F] cursor-pointer">
              <input
                type="checkbox"
                checked={autoArchiveOnAck}
                onChange={(e) => setAutoArchiveOnAck(e.target.checked)}
              />
              点击「确认处置」后立即自动移入归档库（保持待处置收件箱清爽）
            </label>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">未处理陈旧告警自动归档天数</label>
                <input
                  type="number"
                  min={1}
                  max={365}
                  value={staleDays}
                  onChange={(e) => setStaleDays(Number(e.target.value) || 7)}
                  className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 font-mono-tabular"
                />
              </div>
              <div>
                <label className="block text-[11px] text-[#86868B] mb-1">归档库历史保留天数（到期自动清理）</label>
                <input
                  type="number"
                  min={7}
                  max={3650}
                  value={purgeDays}
                  onChange={(e) => setPurgeDays(Number(e.target.value) || 90)}
                  className="w-full rounded-xl border border-black/10 bg-white px-3 py-1.5 font-mono-tabular"
                />
              </div>
            </div>
            <div className="flex justify-end">
              <ActionButton
                size="sm"
                variant="primary"
                label="保存并立即执行归档收敛"
                busyLabel="执行中..."
                doneLabel="策略已生效"
                onClick={handleSaveRetentionPolicy}
              />
            </div>
          </div>
        ) : pagedAlerts.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-black/10 bg-[#F5F5F7]/50 py-8 text-center text-[12.5px] text-[#86868B]">
            {alertTab === "active"
              ? "✓ 当前待处置告警已清零（Inbox Zero）。历史已处理记录可在「已归档」页签随时查阅。"
              : "暂无已归档的历史告警记录。"}
          </div>
        ) : (
          <div className="space-y-2">
            {pagedAlerts.map((ev) => {
              const delivState = ev.delivery_state || (ev.channels_dispatched.length > 0 ? "delivered" : "local_only");
              const delivText =
                ev.delivery_label ||
                (ev.channels_dispatched.length > 0 ? `已外发: ${ev.channels_dispatched.join(", ")}` : "仅本地审计");
              return (
                <div
                  key={ev.id}
                  className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/50 px-4 py-3 flex flex-wrap items-center justify-between gap-3"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                          ev.severity === "critical" ? "bg-red-600 text-white" : "bg-amber-500/20 text-amber-800"
                        }`}
                      >
                        {ev.severity}
                      </span>
                      <span className="text-[13px] font-semibold text-[#1D1D1F]">{ev.title}</span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                          delivState === "delivered"
                            ? "bg-emerald-500/12 text-emerald-700"
                            : delivState === "error"
                            ? "bg-red-500/12 text-red-700"
                            : "bg-black/[0.05] text-[#515154]"
                        }`}
                        title="仅当实际配置并成功送达 Teams/SMTP/SMS 时显示绿色已外发"
                      >
                        {delivState === "delivered" ? `✓ ${delivText}` : delivText}
                      </span>
                    </div>
                    <div className="mt-1 text-[11.5px] text-[#515154]">{ev.detail}</div>
                  </div>

                  <div className="flex items-center gap-3 font-mono-tabular text-[11px] text-[#86868B] shrink-0">
                    <div className="text-right">
                      <div className="text-[#1D1D1F] font-medium">{ev.auto_action_taken}</div>
                      <div>{ev.created_at.slice(5, 19).replace("T", " ")}</div>
                    </div>
                    {alertTab === "active" ? (
                      <button
                        type="button"
                        onClick={() => void handleAckAndArchive(ev)}
                        className="rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-sans font-medium text-white hover:bg-black"
                      >
                        确认并归档
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => void handleUndoArchive(ev.id)}
                        className="rounded-full border border-black/12 bg-white px-2.5 py-1 text-[10.5px] font-sans font-medium text-[#515154] hover:text-[#1D1D1F]"
                      >
                        移回待处置
                      </button>
                    )}
                  </div>
                </div>
              );
            })}

            {totalAlertPages > 1 && (
              <div className="flex items-center justify-between pt-2 text-[11px] text-[#515154]">
                <span>
                  共 {currentAlertList.length} 条 · 第 {safeAlertPage}/{totalAlertPages} 页
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    disabled={safeAlertPage <= 1}
                    onClick={() => setAlertPage((p) => Math.max(1, p - 1))}
                    className="rounded-lg border border-black/10 bg-white px-2.5 py-1 disabled:opacity-40"
                  >
                    上一页
                  </button>
                  <button
                    type="button"
                    disabled={safeAlertPage >= totalAlertPages}
                    onClick={() => setAlertPage((p) => Math.min(totalAlertPages, p + 1))}
                    className="rounded-lg border border-black/10 bg-white px-2.5 py-1 disabled:opacity-40"
                  >
                    下一页
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
      )}

      <UndoToastBar
        message={undoAlert ? `已确认并归档告警「${undoAlert.title.slice(0, 22)}…」` : null}
        onUndo={async () => {
          if (undoAlert) await handleUndoArchive(undoAlert.id);
        }}
        onDismiss={() => setUndoAlert(null)}
      />
    </div>
  );
};
