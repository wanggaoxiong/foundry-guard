import { describe, expect, it } from "vitest";
import { formatBucketClock, formatStepPillLabel } from "./components/AnalyticsCharts";
import { formatNumber, formatUsd } from "./lib/api";

const RAW_TSX_MODULES = import.meta.glob("./**/*.tsx", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

describe("Foundry Guard formatting & security red-line iron gates", () => {
  it("formats token counts cleanly in tabular shorthand", () => {
    expect(formatNumber(850)).toBe("850");
    expect(formatNumber(150000)).toBe("150.0K");
    expect(formatNumber(2400000)).toBe("2.40M");
  });

  it("formats micro-dollar invocation costs and larger totals accurately", () => {
    expect(formatUsd(0.0155)).toBe("$0.0155");
    expect(formatUsd(42.5)).toBe("$42.50");
  });

  it("enforces zero raw password-type inputs across all frontend TSX components (prevents browser autofill pollution)", () => {
    const entries = Object.entries(RAW_TSX_MODULES).filter(([filePath]) => !filePath.endsWith(".test.tsx"));
    expect(entries.length).toBeGreaterThanOrEqual(8);
    for (const [, content] of entries) {
      expect(content).not.toMatch(/type\s*=\s*["']password["']/);
    }

    const primitives = RAW_TSX_MODULES["./components/ActionPrimitives.tsx"] || "";
    expect(primitives).toContain('data-1p-ignore="true"');
    expect(primitives).toContain('autoComplete="off"');
  });

  it("preserves Live/Demo workspace badge visibility on mobile/iPad viewports (<1024px) and includes non-overlapping header dev viewport switcher", () => {
    const appSource = RAW_TSX_MODULES["./App.tsx"] || "";
    expect(appSource).toContain("Azure Live");
    expect(appSource).toContain("devViewport");
    expect(appSource).not.toContain("hidden items-center gap-2 lg:flex");
    expect(appSource).not.toContain("fixed bottom-4 right-4");
  });

  it("wires 4-domain collapsible tree nav, animated SVG flowchart, alert auto-archive inbox, and ?dev=1-gated viewport switcher", () => {
    const appSource = RAW_TSX_MODULES["./App.tsx"] || "";
    expect(appSource).toContain("DOMAIN_TREE");
    expect(appSource).toContain('label: "总览"');
    expect(appSource).toContain('label: "接入"');
    expect(appSource).toContain('label: "模型与安全"');
    expect(appSource).toContain('label: "账本"');
    expect(appSource).toContain('window.location.search.includes("dev=1")');
    expect(appSource).not.toContain('window.location.hostname === "127.0.0.1"');

    const topoSource = RAW_TSX_MODULES["./components/LiveTopologyDiagram.tsx"] || "";
    expect(topoSource).toContain("<svg");
    expect(topoSource).toContain("<animateMotion");
    expect(topoSource).toContain("liveRefreshSig");
    expect(topoSource).toContain("sLive.azure_monitor_direct");
    expect(topoSource).toContain("active_paths");
    expect(topoSource).toContain("active_models");
    expect(topoSource).toContain("LiteLLM 代理网关");
    expect(topoSource).toContain("NewAPI 渠道网关");
    expect(topoSource).not.toContain("GitHub Billing API 席位");

    const pulseSource = RAW_TSX_MODULES["./components/PulseAndStudioView.tsx"] || "";
    expect(pulseSource).toContain("pulse={pulse}");
    expect(pulseSource).toContain("whitespace-nowrap");

    const guardrailsSource = RAW_TSX_MODULES["./components/LedgerAndGuardrailsView.tsx"] || "";
    expect(guardrailsSource).toContain("确认并归档");
    expect(guardrailsSource).toContain("archived_events");
    expect(guardrailsSource).toContain("/api/v1/alerts/archive-all");

    const ledgerHub = RAW_TSX_MODULES["./components/UnifiedLedgerHubView.tsx"] || "";
    expect(ledgerHub).toContain("by_key_lifecycle");
    expect(ledgerHub).toContain("cache_write_tokens");
    expect(ledgerHub).toContain("GitHub Copilot");
    expect(ledgerHub).toContain("whitespace-nowrap");
    expect(ledgerHub).toContain("commercial_shadow_eval");
    expect(ledgerHub).toContain("personal_seat_quota");
    expect(ledgerHub).toContain("onlyLongContext");
    expect(ledgerHub).toContain("litellm_gateway");
    expect(ledgerHub).toContain("newapi_gateway");
    expect(ledgerHub).not.toContain("选配点击开启");

    const chartsSource = RAW_TSX_MODULES["./components/AnalyticsCharts.tsx"] || "";
    expect(chartsSource).toContain("context_cliff_tokens");
    expect(chartsSource).toContain("long_context_multiplier");
    expect(chartsSource).toContain("四维拆解 (4D)");
    expect(chartsSource).toContain("toggleSeriesKey");
    expect(chartsSource).toContain("hiddenSeries");
    expect(chartsSource).toContain("uncached_input_tokens");
    expect(chartsSource).toContain("cache_read_tokens");
    expect(chartsSource).toContain("cache_write_tokens");

    const primitivesSource = RAW_TSX_MODULES["./components/ActionPrimitives.tsx"] || "";
    expect(primitivesSource).toContain("w-[min(100cqw,calc(100vw-2rem),42rem)]");
    expect(primitivesSource).not.toContain("mt-2 w-full max-w-2xl");

    const settingsView = RAW_TSX_MODULES["./components/LocalAndSettingsView.tsx"] || "";
    expect(settingsView).toContain("唤起本机浏览器登录");
    expect(settingsView).toContain("managed_identity");
    expect(settingsView).toContain("pkce_login_cli");
    expect(settingsView).toContain("subscriptions_explicitly_configured: true");
    expect(settingsView).not.toContain("selectedSubs.length === 0 && s.is_default");

    const benchSource = RAW_TSX_MODULES["./components/BenchmarkArenaView.tsx"] || "";
    expect(benchSource).toContain("resolvePresetCachePct");
    expect(benchSource).toContain("realtime_voice");
    expect(benchSource).not.toContain("Math.round(sp.cache_hit_ratio * 100)");

    const accessSource = RAW_TSX_MODULES["./components/GatewaysAndAccessView.tsx"] || "";
    expect(accessSource).toContain("overflow-hidden");
    expect(accessSource).toContain("● Entra 免密");
    expect(accessSource).toContain("● 静态 API Key");
    expect(accessSource).not.toContain("● 当前生效：Entra 免密 (推荐)");
    expect(accessSource).toContain("/migrate-auth");
    expect(accessSource).toContain("/probe-connectivity");
    expect(accessSource).toContain("drill_rollback");
    expect(accessSource).toContain("经典 Azure OpenAI");
    expect(accessSource).toContain("Microsoft Foundry");
    expect(accessSource).toContain("is_classic_empty_openai");
    expect(accessSource).toContain("host.docker.internal:8787/v1");
    expect(accessSource).toContain("togglePrincipalResourceIsolation");
    expect(accessSource).toContain("generated_admin_key");
    expect(accessSource).toContain("/api/v1/gateways/archive-unreachable");
    expect(accessSource).toContain("收起回执");
    expect(accessSource).toContain("useState(false)");
    expect(accessSource).toContain("/test-inference");
    expect(accessSource).toContain("复制调用 curl");
    expect(accessSource).toContain("立即拉起容器");
    expect(accessSource).toContain("./packages/bootstrap/bootstrap-gateway.sh");
    expect(accessSource).toContain("generated_admin_key_masked");
    expect(accessSource).toContain("oneTimeKeyBanner.masked");
    expect(accessSource).not.toContain("{oneTimeKeyBanner.key}");
    expect(accessSource).not.toContain("{lastReport.generated_admin_key}");
    expect(accessSource).toContain("max-sm:fixed");
    expect(accessSource).toContain("/api/v1/security/key-hygiene");
    expect(accessSource).toContain("/rotate-keys");

    expect(ledgerHub).toContain("/api/v1/ledger/export.csv");
    expect(ledgerHub).toContain("getConsoleSessionToken");
    expect(ledgerHub).not.toContain('sessionStorage.getItem("fg_console_session")');
    expect(ledgerHub).toContain("hop_trace");
    expect(ledgerHub).toContain("utc_offset_minutes");

    const jmlSource = RAW_TSX_MODULES["./components/EcosystemAndPersonalView.tsx"] || "";
    expect(jmlSource).toContain("fg_me_session_v1");
    expect(jmlSource).toContain("allowed_chat_models");
    expect(jmlSource).toContain("/api/v1/admin/me-preview/");
    expect(jmlSource).toContain("/api/v1/jml/roster");
    expect(jmlSource).toContain("/offboard");
    expect(jmlSource).not.toContain("{oneTimeBackupKey}");
    expect(jmlSource).not.toContain("{body.me_session_token_once}");
    expect(jmlSource).toContain("rollback_original");
    expect(jmlSource).toContain("/api/v1/jml/devices/");
    expect(jmlSource).toContain("/api/v1/me/devices/");
    expect(jmlSource).toContain("一键回滚原配置");

    expect(chartsSource).toContain("empty_probes_excluded");
    expect(chartsSource).toContain("为什么 GPT 系列 Cache Write (CW) 为 0？");
    expect(chartsSource).toContain("available_steps");
    expect(pulseSource).toContain("[8760, \"1y\"]");

    const deployPill = RAW_TSX_MODULES["./components/DeploymentStatusPill.tsx"] || "";
    expect(appSource).toContain("<DeploymentStatusPill />");
    expect(deployPill).toContain("/api/v1/system/deployment-status");
    expect(deployPill).toContain("/api/v1/system/deployment-action");
    expect(deployPill).toContain("/api/v1/system/appliance-kit.tar.gz");
    expect(deployPill).toContain("/api/v1/system/appliance-kit-lease");
    expect(deployPill).toContain("/api/v1/system/support-bundle.json");
    expect(deployPill).toContain("客户交付包与指引");
    expect(deployPill).not.toContain("{lease.install_command_once}");
    expect(deployPill).toContain("本机落地四项硬核验");
    expect(ledgerHub).toContain("/api/v1/github-copilot/mint-sync-command");
    expect(ledgerHub).toContain("复制提取 Token 到剪贴板命令");
    expect(ledgerHub).not.toContain("{ticketRes.sync_command_macos_linux_once}");
    expect(ledgerHub).not.toContain("{ticketRes.sync_command_windows_ps1_once}");
    expect(accessSource).toContain("if (!tr.ok)");
    expect(accessSource).toContain("copyGatewayWebLoginPassword");
    expect(accessSource).not.toContain("盲复制管理台 Master Key");
    expect(accessSource).not.toContain("盲复制 root 密码 / Admin Key");
  });

  it("formats multi-granularity step pills and bucket clocks from 1m through 1y (1mo)", () => {
    expect(formatStepPillLabel(1)).toBe("1m");
    expect(formatStepPillLabel(5)).toBe("5m");
    expect(formatStepPillLabel(15)).toBe("15m");
    expect(formatStepPillLabel(30)).toBe("30m");
    expect(formatStepPillLabel(60)).toBe("1h");
    expect(formatStepPillLabel(1440)).toBe("1d");
    expect(formatStepPillLabel(10080)).toBe("1w");
    expect(formatStepPillLabel(43200)).toBe("1mo");
    expect(formatBucketClock("2026-11-23T08:15:00Z", "", false, false, 5)).toBe("08:15");
    expect(formatBucketClock("2026-11-23T00:00:00Z", "", false, true, 1440)).toBe("11-23");
    expect(formatBucketClock("2026-11-01T00:00:00Z", "", false, true, 43200)).toBe("2026-11");
  });
});
