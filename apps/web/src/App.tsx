import React, { useCallback, useEffect, useState } from "react";
import { Activity, BellRing, Cpu, KeyRound, Laptop, ListOrdered, RefreshCw, Server, Settings, Shield } from "lucide-react";
import { apiFetch } from "./lib/api";
import { OmniVoiceCapsule } from "./components/OmniVoiceCapsule";
import { FoundryStudioView, PulseView } from "./components/PulseAndStudioView";
import { AccessAndKeysView, GatewaysBootstrapView } from "./components/GatewaysAndAccessView";
import { FleetAndGuardrailsView, LiveLedgerView } from "./components/LedgerAndGuardrailsView";
import { LocalRadarAndVaultView, SettingsAndOnboardingView } from "./components/LocalAndSettingsView";
import type { FoundryProject, FoundryResource, LedgerEntry, Principal, PulseSummary, QuotaCell, TabId, WorkspaceMode } from "./types/api";

const NAV_ITEMS: Array<{ id: TabId; label: string; sub: string; icon: React.ComponentType<{ className?: string }> }> = [
  { id: "pulse", label: "态势脉冲", sub: "Pulse & 4D Spend", icon: Activity },
  { id: "studio", label: "模型与配额", sub: "Foundry Studio", icon: Cpu },
  { id: "local", label: "本机体检与回滚", sub: "Local Radar & Vault", icon: Laptop },
  { id: "gateways", label: "网关部署舱", sub: "LiteLLM / NewAPI", icon: Server },
  { id: "access", label: "权限与密钥", sub: "RBAC & SHA-256", icon: KeyRound },
  { id: "ledger", label: "全链路账本", sub: "5W1H Live Ledger", icon: ListOrdered },
  { id: "guardrails", label: "终端与告警", sub: "Codex & Alerts", icon: BellRing },
  { id: "settings", label: "连接与设置", sub: "Azure & AI Brain", icon: Settings },
];

export const App: React.FC = () => {
  const [activeTab, setActiveTab] = useState<TabId>("pulse");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [pulse, setPulse] = useState<PulseSummary | null>(null);
  const [inventory, setInventory] = useState<{
    workspace_mode?: WorkspaceMode;
    environment: { active_mode: string; user?: string; subscription_name?: string };
    resources: FoundryResource[];
    projects?: FoundryProject[];
    quotas: QuotaCell[];
    recent_rotations: Array<{
      id: string;
      resource_name: string;
      previous_slot: string;
      new_slot: string;
      created_at: string;
      steps: Array<{ step: number; name: string; detail: string }>;
    }>;
  } | null>(null);
  const [principals, setPrincipals] = useState<Principal[]>([]);
  const [ledger, setLedger] = useState<{
    items: LedgerEntry[];
    pricing: Record<string, { input_per_1m: number; cache_read_per_1m: number; cache_write_per_1m: number; output_per_1m: number }>;
  }>({ items: [], pricing: {} });
  const [gateways, setGateways] = useState<never[]>([]);
  const [codexFleet, setCodexFleet] = useState<Record<string, unknown>>({});
  const [alertsData, setAlertsData] = useState<{
    rules: never[];
    events: never[];
    channels_config: { email_to: string; smtp_host: string; sms_to: string; sms_webhook_url: string; teams_webhook_url: string };
  }>({
    rules: [],
    events: [],
    channels_config: { email_to: "", smtp_host: "", sms_to: "", sms_webhook_url: "", teams_webhook_url: "" },
  });

  const refreshAll = useCallback(async () => {
    try {
      setError(null);
      const [p, inv, pr, lg, gw, cf, al] = await Promise.all([
        apiFetch<PulseSummary>("/api/v1/pulse"),
        apiFetch<typeof inventory>("/api/v1/foundry/inventory"),
        apiFetch<{ items: Principal[] }>("/api/v1/principals"),
        apiFetch<typeof ledger>("/api/v1/ledger?limit=60"),
        apiFetch<{ items: never[] }>("/api/v1/gateways"),
        apiFetch<Record<string, unknown>>("/api/v1/codex/fleet"),
        apiFetch<typeof alertsData>("/api/v1/alerts"),
      ]);
      setPulse(p);
      setInventory(inv);
      setPrincipals(pr.items);
      setLedger(lg);
      setGateways(gw.items);
      setCodexFleet(cf);
      setAlertsData(al);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  const availableModels = Array.from(
    new Set([
      "gpt-6.2-sol",
      "gpt-6.2-astra",
      "gpt-5.4",
      "gpt-4.1-mini",
      "claude-sonnet-4.5",
      "DeepSeek-V4-Pro",
      "gpt-realtime-2.1",
      ...(pulse?.watermarks.map((w) => w.deployment_name) || []),
    ])
  );

  return (
    <div className="min-h-screen flex flex-col">
      {/* Apple Frosted Glass Header + Centered Omni-Command Voice Capsule */}
      <header className="sticky top-0 z-40 apple-glass border-b border-black/[0.06]">
        <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-4 px-5 py-3">
          <div className="flex items-center gap-2.5 shrink-0">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#1D1D1F] text-white shadow-xs">
              <Shield className="h-4 w-4" />
            </div>
            <div>
              <div className="text-[14px] font-semibold tracking-tight text-[#1D1D1F]">Foundry Guard</div>
              <div className="text-[10px] text-[#86868B]">Azure Foundry Security & AI Ops</div>
            </div>
          </div>

          <OmniVoiceCapsule onNavigateTab={setActiveTab} onRefreshAll={refreshAll} />

          <div className="hidden items-center gap-2.5 md:flex shrink-0">
            <button
              type="button"
              onClick={() => setActiveTab("settings")}
              className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-medium font-mono-tabular transition ${
                inventory?.workspace_mode === "demo_sandbox"
                  ? "bg-amber-500/15 text-amber-800 hover:bg-amber-500/25"
                  : "bg-emerald-500/10 text-emerald-700 hover:bg-emerald-500/20"
              }`}
              title="点击进入连接与订阅设置"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  inventory?.workspace_mode === "demo_sandbox" ? "bg-amber-500" : "bg-emerald-500"
                }`}
              />
              {inventory?.workspace_mode === "demo_sandbox"
                ? "Demo Sandbox"
                : inventory?.environment.active_mode === "azure_cli_hybrid_live"
                ? "Azure CLI Live"
                : "Azure Live"}
            </button>
            <button
              type="button"
              onClick={() => void refreshAll()}
              className="rounded-full p-2 text-[#515154] hover:bg-black/5"
              title="刷新实时状态"
            >
              <RefreshCw className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* Main Layout: Minimalist Left Sidebar + Fluid Content Canvas */}
      <div className="mx-auto flex w-full max-w-[1440px] flex-1 flex-col gap-6 px-5 py-6 lg:flex-row">
        <aside className="w-full shrink-0 lg:w-56">
          <nav className="flex gap-1.5 overflow-x-auto lg:flex-col">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const selected = activeTab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setActiveTab(item.id)}
                  className={`flex items-center gap-3 rounded-2xl px-3.5 py-2.5 text-left transition shrink-0 ${
                    selected
                      ? "bg-white text-[#1D1D1F] shadow-xs border border-black/[0.06]"
                      : "text-[#515154] hover:bg-white/60"
                  }`}
                >
                  <Icon className={`h-4 w-4 shrink-0 ${selected ? "text-[#0071E3]" : "text-[#86868B]"}`} />
                  <div>
                    <div className="text-[13px] font-medium leading-tight">{item.label}</div>
                    <div className="text-[10px] text-[#86868B]">{item.sub}</div>
                  </div>
                </button>
              );
            })}
          </nav>
        </aside>

        <main className="min-w-0 flex-1">
          {error && (
            <div className="mb-4 rounded-2xl border border-red-500/20 bg-red-50 p-4 text-[13px] text-red-700">
              连接控制面异常：{error}
            </div>
          )}

          {loading || !pulse || !inventory ? (
            <div className="apple-card p-12 text-center text-[13px] text-[#86868B]">
              正在同步 Azure Foundry 多区域资产与实时遥测流...
            </div>
          ) : (
            <>
              {activeTab === "pulse" && <PulseView pulse={pulse} onRefresh={refreshAll} />}
              {activeTab === "studio" && (
                <FoundryStudioView
                  quotas={inventory.quotas}
                  deployments={pulse.watermarks}
                  onRefresh={refreshAll}
                />
              )}
              {activeTab === "local" && <LocalRadarAndVaultView />}
              {activeTab === "gateways" && (
                <GatewaysBootstrapView gateways={gateways} onRefresh={refreshAll} />
              )}
              {activeTab === "access" && (
                <AccessAndKeysView
                  resources={inventory.resources}
                  principals={principals}
                  rotations={inventory.recent_rotations}
                  availableModels={availableModels}
                  onRefresh={refreshAll}
                />
              )}
              {activeTab === "ledger" && (
                <LiveLedgerView
                  entries={ledger.items}
                  pricing={ledger.pricing}
                  principals={principals}
                  onRefresh={refreshAll}
                />
              )}
              {activeTab === "guardrails" && (
                <FleetAndGuardrailsView
                  codexFleet={codexFleet}
                  alertsData={alertsData}
                  availableModels={availableModels}
                  onRefresh={refreshAll}
                />
              )}
              {activeTab === "settings" && (
                <SettingsAndOnboardingView
                  resources={inventory.resources}
                  projects={inventory.projects || []}
                  deployments={pulse.watermarks}
                  onRefreshAll={refreshAll}
                />
              )}
            </>
          )}
        </main>
      </div>
    </div>
  );
};
export default App;
