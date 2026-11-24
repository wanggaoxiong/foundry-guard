import React, { useState } from "react";
import { AlertTriangle, Bell, Copy, Check, Play, ShieldBan, Sliders, X } from "lucide-react";
import { apiFetch, formatNumber, formatUsd } from "../lib/api";
import type { DirectLedgerBucket, LedgerEntry, Principal } from "../types/api";
import { ActionButton, HelpTip, ModuleGuideBanner } from "./ActionPrimitives";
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

  const filtered = entries.filter((e) => !filterRegion || e.region === filterRegion);
  const filteredDirect = directBuckets.filter((b) => !filterRegion || b.region === filterRegion);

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

        <div className="flex flex-wrap items-center gap-2">
          <ActionButton
            variant="secondary"
            label="发起受控探测调用 (/v1/responses)"
            busyLabel="调用写入中..."
            doneLabel="已记录至账本"
            actionHint="生成一笔带 80% Prompt 缓存命中的标准调用记录并实时核算费用"
            icon={<Play className="h-3.5 w-3.5 text-[#0071E3]" />}
            onClick={simulateNormalCall}
          />
          <ActionButton
            variant="danger"
            label="模拟跨国多 IP 盗刷（验证秒级熔断）"
            busyLabel="模拟盗刷攻击..."
            doneLabel="已触发自动冻结与告警"
            actionHint="模拟同一密钥 1 分钟内从新加坡、法兰克福、圣保罗三地并发调用，触发自动冻结账号并推送告警"
            icon={<AlertTriangle className="h-3.5 w-3.5" />}
            onClick={simulateTheftAttack}
          />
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
              {filtered.map((item) => (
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
              ))}
            </tbody>
          </table>
        </div>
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
    events: Array<{
      id: string;
      severity: string;
      title: string;
      detail: string;
      channels_dispatched: string[];
      auto_action_taken: string;
      created_at: string;
    }>;
    channels_config: {
      email_to: string;
      smtp_host: string;
      sms_to: string;
      sms_webhook_url: string;
      teams_webhook_url: string;
    };
  };
  availableModels: string[];
  onRefresh: () => Promise<void>;
}> = ({ codexFleet, alertsData, availableModels, onRefresh }) => {
  const [model, setModel] = useState(String(codexFleet.model || "gpt-5.4"));
  const [effort, setEffort] = useState(String(codexFleet.reasoning_effort || "medium"));
  const [baseUrl, setBaseUrl] = useState(String(codexFleet.base_url || "http://127.0.0.1:8787/v1"));
  const [wireApi, setWireApi] = useState(String(codexFleet.wire_api || "responses"));
  const [copied, setCopied] = useState(false);

  const [emailTo, setEmailTo] = useState(alertsData.channels_config.email_to || "secops@contoso.com");
  const [smsTo, setSmsTo] = useState(alertsData.channels_config.sms_to || "+8613800138000");
  const [teamsUrl, setTeamsUrl] = useState(alertsData.channels_config.teams_webhook_url || "");
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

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

  const saveChannelsAndTest = async () => {
    await apiFetch("/api/v1/alerts/channels", {
      method: "PUT",
      body: JSON.stringify({
        email_to: emailTo,
        smtp_host: alertsData.channels_config.smtp_host || "",
        sms_to: smsTo,
        sms_webhook_url: alertsData.channels_config.sms_webhook_url || "",
        teams_webhook_url: teamsUrl,
      }),
    });
    await apiFetch("/api/v1/alerts/test", { method: "POST" });
    setSavedMsg("已保存通知通道并成功触发 Email + 短信 + Teams 连通性测试告警！");
    await onRefresh();
  };

  const syncCommand = `python3 packages/codex-sync/foundry-codex-sync.py --sandbox --server http://127.0.0.1:8787 --email alice@contoso.com`;
  const rollbackCommand = `python3 packages/codex-sync/foundry-codex-sync.py --rollback`;
  const [sandboxStatus, setSandboxStatus] = useState<string | null>(null);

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

  return (
    <div className="space-y-6">
      <ModuleGuideBanner
        storageKey="codex_and_alerts"
        title="Codex 终端参数中心与多通道防盗刷告警"
        summary="左侧集中下发团队 Codex 模型与推理强度（默认沙箱保护不改本机）；右侧管理异常自动熔断与通知渠道"
        steps={[
          { label: "① 零风险沙箱演练", detail: "点击「沙箱试同步」仅写入仓库隔离目录，绝不覆盖你现有的 ~/.codex/config.toml。" },
          { label: "② 正式下发自带快照", detail: "员工运行同步命令前自动生成完整备份，随时一行 --rollback 原样恢复。" },
          { label: "③ 秒级熔断 + 三通道通知", detail: "当检测到多 IP 盗刷或预算超限时，10ms 内自动冻结账号并推送 Teams/短信/邮件。" },
        ]}
      />

      {savedMsg && (
        <div className="apple-card p-3.5 text-[13px] text-emerald-700 bg-emerald-50/70 border-emerald-500/20">
          ✓ {savedMsg}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* 1. Codex Fleet Remote Parameter Management */}
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Sliders className="h-4 w-4 text-[#0071E3]" />
              <div>
                <h3 className="text-[15px] font-semibold text-[#1D1D1F]">
                  Codex 终端参数远程管控中心
                  <HelpTip
                    term="Wire API (responses vs chat)"
                    what="新版 OpenAI Codex CLI 默认通过 /v1/responses 协议支持多工具推理与 Prompt 缓存复用，本网关已原生兼容。"
                  />
                </h3>
                <p className="text-[12px] text-[#86868B]">修改参数即刻递增受管配置版本号并同步网关默认路由</p>
              </div>
            </div>
            <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular">
              Rev #{String(codexFleet.revision || 1)}
            </span>
          </div>

          <div className="grid grid-cols-2 gap-3 text-[13px]">
            <div>
              <label className="block text-[11px] text-[#86868B] mb-1">默认模型部署</label>
              <select
                value={model}
                onChange={(e) => setModel(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2"
              >
                {availableModels.map((m) => (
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

          <pre className="rounded-xl bg-[#1D1D1F] p-3.5 text-[11px] text-white/90 font-mono-tabular overflow-x-auto">
            {tomlPreview}
          </pre>

          <div className="space-y-2 rounded-xl bg-[#F5F5F7] p-3 text-[11px] font-mono-tabular">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate" title={syncCommand}>沙箱测试: {syncCommand}</span>
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(syncCommand);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                }}
                className="shrink-0 inline-flex items-center gap-1 text-[#0071E3]"
              >
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />} 复制沙箱命令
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

        {/* 2. Multi-Channel Alerting & Guardrail Rules */}
        <div className="apple-card p-6 space-y-4">
          <div className="flex items-center gap-2">
            <Bell className="h-4 w-4 text-[#0071E3]" />
            <div>
              <h3 className="text-[15px] font-semibold text-[#1D1D1F]">多通道安全告警与自动熔断策略</h3>
              <p className="text-[12px] text-[#86868B]">支持 Microsoft Teams Adaptive Card · 短信网关 · 邮件实时联动</p>
            </div>
          </div>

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
            <div className="sm:col-span-2">
              <label className="block text-[11px] text-[#86868B] mb-1">Microsoft Teams Incoming Webhook URL (选填)</label>
              <input
                placeholder="https://contoso.webhook.office.com/webhookb2/..."
                value={teamsUrl}
                onChange={(e) => setTeamsUrl(e.target.value)}
                className="w-full rounded-xl border border-black/10 bg-[#F5F5F7]/70 px-3 py-2 font-mono-tabular"
              />
            </div>
          </div>

          <ActionButton
            size="full"
            variant="blue"
            label="保存告警通道并发送全渠道测试通知"
            busyLabel="正在投递测试卡片..."
            doneLabel="测试告警已投递"
            actionHint="保存接收人配置，并立即生成一条 Teams Adaptive Card + 短信 + 邮件测试流水"
            onClick={saveChannelsAndTest}
          />

          <div className="divide-y divide-black/[0.05] pt-1">
            {alertsData.rules.map((r) => (
              <div key={r.id} className="py-2.5 flex items-center justify-between text-[12px]">
                <div>
                  <div className="font-medium text-[#1D1D1F]">{r.name}</div>
                  <div className="text-[11px] text-[#86868B] font-mono-tabular">
                    阈值: {r.threshold} ({r.window_minutes}m 窗口) · 渠道: {r.channels.join("+")} · {r.auto_freeze ? "自动冻结账号" : "仅告警"}
                  </div>
                </div>
                <span className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700">
                  已启用
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Recent Alert Audit Log */}
      <div className="apple-card p-6">
        <h3 className="text-[15px] font-semibold text-[#1D1D1F]">实时告警与自动熔断处置流水</h3>
        <div className="mt-3 space-y-2.5">
          {alertsData.events.length === 0 ? (
            <div className="text-[13px] text-[#86868B]">暂无告警记录。可在「全链路账本」点击模拟多 IP 盗刷或点击上方发送测试通知。</div>
          ) : (
            alertsData.events.map((ev) => (
              <div key={ev.id} className="rounded-xl border border-black/[0.06] bg-[#F5F5F7]/50 p-3.5 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${
                        ev.severity === "critical" ? "bg-red-600 text-white" : "bg-amber-500/20 text-amber-800"
                      }`}
                    >
                      {ev.severity}
                    </span>
                    <span className="text-[13px] font-semibold text-[#1D1D1F]">{ev.title}</span>
                  </div>
                  <div className="mt-1 text-[12px] text-[#515154]">{ev.detail}</div>
                </div>
                <div className="text-right font-mono-tabular text-[11px] text-[#86868B]">
                  <div className="text-[#1D1D1F] font-medium">{ev.auto_action_taken}</div>
                  <div>已投递: {ev.channels_dispatched.join(", ")} · {ev.created_at.slice(11, 19)}</div>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
