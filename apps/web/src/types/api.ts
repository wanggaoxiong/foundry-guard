export type SecurityMode = "entra_rbac" | "key_vault" | "auto_rotation";
export type WorkspaceMode = "azure_live" | "demo_sandbox";
export type PathFilter = "all" | "direct" | "builtin" | "litellm" | "newapi" | "external";
export type TimeWindowHours = 1 | 6 | 24 | 168 | 720 | 8760;
export type TabId =
  | "pulse"
  | "studio"
  | "benchmark"
  | "local"
  | "gateways"
  | "harnesses"
  | "codex"
  | "access"
  | "ledger"
  | "copilot_acr"
  | "guardrails"
  | "sentinel"
  | "architecture"
  | "settings";

export interface CacheMeta {
  ttl_seconds: number;
  last_synced_at?: string;
  age_seconds: number;
  syncing_in_background: boolean;
}

export interface Watermark {
  id: string;
  resource_id: string;
  resource_name: string;
  region: string;
  deployment_name: string;
  model_name: string;
  model_version: string;
  sku: string;
  capacity_tpm_k: number;
  rpm_limit: number;
  is_voice_brain: number;
  allocated_tpm: number;
  live_tpm: number;
  tpm_utilization_pct: number;
  allocated_rpm: number;
  live_rpm: number;
  rpm_utilization_pct: number;
  throttled_429_count: number;
  avg_ttft_ms: number;
  window_calls?: number;
  window_tokens?: number;
  subscription_id?: string;
  subscription_name?: string;
  endpoint?: string;
}

export interface ThreePathSources {
  all_combined?: { calls: number; empty_probes?: number; tokens: number; cost_usd: number };
  builtin_gateway: { calls: number; empty_probes?: number; tokens: number; cost_usd: number };
  litellm_gateway?: { calls: number; empty_probes?: number; tokens: number; cost_usd: number };
  newapi_gateway?: { calls: number; empty_probes?: number; tokens: number; cost_usd: number };
  external_gateways: { calls: number; empty_probes?: number; tokens: number; cost_usd: number };
  azure_monitor_direct: {
    calls: number;
    empty_probes?: number;
    prompt_tokens: number;
    cache_read_tokens: number;
    output_tokens: number;
    total_tokens: number;
    cost_usd: number;
    by_deployment: Array<{
      resource_name: string;
      region: string;
      deployment_name: string;
      model_name: string;
      calls: number;
      uncached_input_tokens?: number;
      prompt_tokens: number;
      cache_read_tokens: number;
      output_tokens: number;
      total_tokens: number;
      cost_usd: number;
      latest_bucket: string;
    }>;
  };
}

export interface DaemonStatus {
  pid: number;
  os: string;
  arch: string;
  supervisor_mode: string;
  bind_host: string;
  bind_port: number;
  started_at: string;
  uptime_seconds: number;
  background_collector_alive: boolean;
  last_azure_monitor_sync_at?: string | null;
  last_external_gateway_poll_at?: string | null;
  last_collector_note?: string;
  host_health?: {
    mem_total_mb: number;
    mem_avail_mb: number;
    swap_total_mb: number;
    disk_free_gb: number;
    disk_used_pct: number;
    sqlite_size_mb: number;
    imds_docker_isolated: boolean;
  };
  service_commands: Record<string, string>;
}

export interface TimeSeriesBucket {
  bucket_iso?: string;
  hour_key: string;
  label: string;
  direct_calls: number;
  builtin_calls: number;
  litellm_calls?: number;
  newapi_calls?: number;
  external_calls: number;
  direct_tokens: number;
  builtin_tokens: number;
  litellm_tokens?: number;
  newapi_tokens?: number;
  external_tokens: number;
  direct_cost_usd: number;
  builtin_cost_usd: number;
  litellm_cost_usd?: number;
  newapi_cost_usd?: number;
  external_cost_usd: number;
  uncached_input_tokens?: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  cache_write_long_tokens?: number;
  output_tokens?: number;
  input_cost_usd?: number;
  cache_read_cost_usd?: number;
  cache_write_cost_usd?: number;
  cache_write_long_cost_usd?: number;
  output_cost_usd?: number;
  total_calls: number;
  total_tokens: number;
  total_cost_usd: number;
}

export interface TimeSeriesMeta {
  window_hours: number;
  step_minutes: number;
  available_steps?: number[];
  direct_min_step_minutes?: number;
  bucket_count: number;
  peak_tokens: number;
  peak_tokens_iso?: string | null;
  peak_cost_usd: number;
  peak_cost_iso?: string | null;
  peak_calls: number;
  peak_calls_iso?: string | null;
  avg_tokens_per_bucket: number;
  avg_cost_per_bucket: number;
  avg_calls_per_bucket: number;
}

export interface ModelRateMeta {
  input_per_1m: number;
  cache_read_per_1m: number;
  cache_write_per_1m: number;
  output_per_1m: number;
  context_cliff_tokens?: number;
  long_context_multiplier?: number;
  /** LONG-tier cache write rate (Anthropic 1h / Azure OpenAI 12h); 0 = billed at the short write rate */
  cache_write_long_per_1m?: number;
  /** Effective LONG-tier write rate after the short-rate fallback */
  cache_write_long_effective_per_1m?: number;
  /** Output multiplier above the context cliff; 0 = derived from long_context_multiplier */
  long_context_output_multiplier?: number;
  rate_source: "catalog" | "custom" | "family_ref" | "fallback_estimate";
}

export interface ModelBreakdownRow {
  model_name: string;
  deployments?: string[];
  paths?: Array<"direct" | "builtin" | "litellm" | "newapi" | "external">;
  calls: number;
  long_context_calls?: number;
  avg_prompt_per_call?: number;
  pricing_tier_badge?: string;
  zero_token_calls?: number;
  uncached_input_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cache_write_long_tokens?: number;
  output_tokens: number;
  reasoning_tokens?: number;
  total_tokens: number;
  input_cost_usd?: number;
  cache_read_cost_usd?: number;
  cache_write_cost_usd?: number;
  cache_write_long_cost_usd?: number;
  output_cost_usd?: number;
  cost_usd: number;
  baseline_cost_usd?: number;
  cache_savings_usd?: number;
  rates?: ModelRateMeta;
}

export interface DirectLedgerBucket {
  bucket_id: string;
  bucket_timestamp: string;
  region: string;
  resource_name: string;
  deployment_name: string;
  model_name: string;
  requests_count: number;
  uncached_input_tokens: number;
  prompt_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  total_tokens: number;
  input_cost_usd: number;
  cache_read_cost_usd: number;
  output_cost_usd: number;
  cost_usd: number;
  baseline_cost_usd: number;
  cache_savings_usd: number;
  input_rate_per_1m: number;
  cache_read_rate_per_1m: number;
  output_rate_per_1m: number;
  rate_source: string;
}

export interface CloudAccount {
  id: string;
  alias: string;
  cloud_env: "AzureCloud" | "AzureChinaCloud";
  auth_type: "host_az_cli" | "isolated_az_profile" | "managed_identity" | "service_principal" | "bearer_token";
  az_config_dir: string;
  tenant_id: string;
  client_id: string;
  has_client_secret: boolean;
  has_bearer_token: boolean;
  auth_ready?: boolean;
  pkce_login_cli?: string;
  selected_subscriptions: string[];
  subscriptions_configured?: boolean;
  user_principal: string;
  enabled: number;
  created_at: string;
  discovered_subscriptions: Array<{
    subscription_id: string;
    subscription_name: string;
    account_id: string;
    account_alias: string;
    tenant_id: string;
    cloud_env: string;
  }>;
  managed_subscriptions?: Array<{
    subscription_id: string;
    subscription_name: string;
    account_id: string;
    account_alias: string;
    tenant_id: string;
    cloud_env: string;
  }>;
  device_login?: {
    status?: string;
    user_code?: string;
    verification_url?: string;
    message?: string;
  } | null;
}

export interface PulseSummary {
  workspace_mode?: WorkspaceMode;
  path_filter?: PathFilter;
  window_hours?: number;
  monitor_synced_lookback_hours?: number;
  monitor_sync_in_progress?: boolean;
  cache_meta?: CacheMeta;
  daemon?: DaemonStatus;
  three_path_sources?: ThreePathSources;
  security_score: number;
  security_findings: Array<{
    resource_id: string;
    resource_name: string;
    region: string;
    issue: string;
    action: string;
  }>;
  window_24h: {
    total_requests: number;
    empty_probes_excluded?: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    reasoning_tokens: number;
    total_tokens: number;
    cache_hit_rate_pct: number;
    total_cost_usd: number;
    baseline_cost_usd: number;
    cache_savings_usd: number;
    blocked_or_error_count: number;
    alerts_triggered: number;
  };
  top_callers: Array<{
    principal_email: string;
    team: string;
    source_type?: string;
    calls: number;
    cost_usd: number;
    tokens: number;
  }>;
  by_region: Array<{
    region: string;
    calls: number;
    tokens?: number;
    cost_usd: number;
    cache_read_tokens: number;
    direct_calls?: number;
    gateway_calls?: number;
  }>;
  by_model?: ModelBreakdownRow[];
  by_account_sub?: Array<{
    label: string;
    calls: number;
    tokens: number;
    cost_usd: number;
  }>;
  timeseries_24h?: TimeSeriesBucket[];
  timeseries_meta?: TimeSeriesMeta;
  watermarks: Watermark[];
}

export interface FoundryResource {
  id: string;
  name: string;
  subscription_id: string;
  subscription_name?: string;
  tenant_id?: string;
  account_id?: string;
  account_alias?: string;
  resource_group: string;
  region: string;
  endpoint: string;
  kind: string;
  resource_kind_label?: string;
  deployments_count?: number;
  is_classic_empty_openai?: boolean;
  security_mode: SecurityMode;
  disable_local_auth: number;
  diagnostic_logging: number;
  active_client_tools?: string[];
  deployed_probe_models?: string[];
  recommended_probe_model?: string;
  codex_entra_zsh_script?: string;
  key_vault_name: string;
  active_key_slot: string;
  key1_masked: string;
  key2_masked: string;
  token_renewal_minutes: number;
  token_expires_at: string;
  rotation_interval_days: number;
  last_rotated_at: string;
}

export interface ConnectivityProbeResult {
  ok: boolean;
  status_code: number;
  latency_ms: number;
  auth_kind: string;
  credential_masked: string;
  model_tested: string;
  wire_protocol: string;
  detail: string;
  legacy_key_rejected?: boolean;
  legacy_key_status_code?: number;
}

export interface AuthMigrationReceipt {
  id?: string;
  migration_id?: string;
  status: "succeeded" | "rolled_back";
  rolled_back: boolean;
  error_reason?: string;
  execution_mode: string;
  resource_id: string;
  resource_name: string;
  from_mode: string;
  to_mode: SecurityMode;
  probe_model: string;
  available_models?: string[];
  pre_probe: ConnectivityProbeResult;
  post_probe: ConnectivityProbeResult;
  rollback_probe?: ConnectivityProbeResult | null;
  steps: Array<{ step: number; name: string; status: string; detail: string }>;
  remediation_cli: string;
  codex_entra_bundle?: {
    tenant_id: string;
    az_binary_path: string;
    zsh_token_script: string;
    rbac_grant_cli: string;
    key_vault_create_cli: string;
  };
  created_at: string;
}

export interface QuotaCell {
  region: string;
  model_family: string;
  sku: string;
  total_tpm_k: number;
  used_tpm_k: number;
  available_tpm_k: number;
  provider?: string;
  capability?: string;
  is_deployed?: boolean;
  is_deployed_any_region?: boolean;
  provenance?: string;
}

export interface LocalEdgeMetrics {
  hardware: {
    os: string;
    arch: string;
    chip_model: string;
    cpu_cores: number;
    cpu_load_pct: number;
    load_avg_5m: number;
    unified_memory_gb: number;
    disk_free_gb: number;
  };
  runtime: {
    os: string;
    arch: string;
    running_services: Array<{
      engine: string;
      label: string;
      port: number;
      bind_address: string;
      exposed_lan: boolean;
      endpoint: string;
      models: string[];
    }>;
    cached_weights: Array<{
      source: string;
      cache_dir: string;
      models: string[];
      size_mb: number;
    }>;
  };
  security_and_vault: {
    sandbox_posture_score: number;
    open_findings_count: number;
    exposed_lan_services: number;
    vault_snapshots_count: number;
  };
  telemetry: {
    local_requests_24h: number;
    local_tokens_24h: number;
    shadow_cloud_savings_usd: number;
    privacy_locality: string;
  };
}

export interface Principal {
  id: string;
  email: string;
  display_name: string;
  team: string;
  role: string;
  auth_mode: SecurityMode;
  virtual_key?: string;
  virtual_key_masked: string;
  target_channel?: "builtin" | "litellm" | "newapi";
  bound_gateway_node_id?: string;
  gateway_key_masked?: string;
  calls_total?: number;
  has_grace_key?: boolean;
  is_system_bridge?: boolean;
  allowed_regions: string[];
  allowed_models: string[];
  allowed_resources?: string[];
  allowed_ips?: string[];
  rpm_limit: number;
  tpm_limit: number;
  daily_budget_usd: number;
  spent_today_usd: number;
  status: "active" | "frozen";
}

export interface LedgerEntry {
  id: string;
  timestamp: string;
  principal_email: string;
  team: string;
  client_ip: string;
  geo_location: string;
  client_tool: string;
  auth_mode: SecurityMode;
  region: string;
  resource_name: string;
  deployment_name: string;
  model_name: string;
  wire_api: string;
  status_code: number;
  ttft_ms: number;
  latency_ms: number;
  uncached_input_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cache_write_long_tokens?: number;
  output_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  cost_usd: number;
  baseline_cost_usd: number;
  cache_savings_usd: number;
  prompt_preview: string;
}

export interface VoiceCommandResponse {
  risk_tier: "L0_READ" | "L1_MUTATE" | "L2_CRITICAL";
  requires_confirmation: boolean;
  spoken_reply: string;
  navigate_tab?: TabId;
  disambiguation?: {
    raw_model_mention: string;
    selected_model: string;
    was_corrected: boolean;
    confidence: number;
    engine: string;
    reason: string;
    alternatives: string[];
  };
  menu_options?: {
    resources: Array<{ name: string; region: string; resource_group: string; subscription_id: string }>;
    projects: Array<{ project_name: string; resource_name: string; region: string }>;
    regions: string[];
    models: Array<{ model_name: string; versions: string[]; regions: string[]; skus: string[]; format: string }>;
    skus: string[];
    capacity_presets: number[];
    security_modes: Array<{ value: SecurityMode; label: string }>;
    can_execute_live_azure: boolean;
  };
  equivalent_az_cli?: string;
  estimated_pricing?: {
    input_per_1m: number;
    cache_read_per_1m: number;
    output_per_1m: number;
  };
  blueprint?: {
    id: string;
    risk_tier: string;
    intent: string;
    summary: string;
    params: Record<string, unknown>;
    steps: string[];
  };
}

export interface FoundryProject {
  id: string;
  resource_id: string;
  resource_name: string;
  project_name: string;
  region: string;
  subscription_id: string;
  resource_group: string;
  endpoint: string;
}

export interface PricingItem {
  model_name: string;
  input_per_1m: number;
  cache_read_per_1m: number;
  cache_write_per_1m: number;
  output_per_1m: number;
  context_cliff_tokens?: number;
  long_context_multiplier?: number;
  cache_write_long_per_1m?: number;
  long_context_output_multiplier?: number;
}

export interface LiveTopologyData {
  window_hours: number;
  clients: Array<{ id: string; name: string; desc: string }>;
  paths: Array<{
    id: string;
    title: string;
    role_tag: string;
    how_it_works: string;
    calls: number;
    tokens: number;
    cost_usd: number;
    active: boolean;
  }>;
  foundry_targets: Array<{
    id: string;
    name: string;
    kind?: string;
    resource_kind_label?: string;
    is_classic_empty_openai?: boolean;
    region: string;
    subscription_name: string;
    security_mode: SecurityMode;
    disable_local_auth: number;
    active_client_tools?: string[];
    deployments_count: number;
    window_calls?: number;
    window_tokens?: number;
    window_cost_usd?: number;
    active_paths?: string[];
    active_models?: Array<{
      model_name: string;
      calls: number;
      tokens: number;
      cost_usd: number;
    }>;
  }>;
  github_copilot_track: {
    enabled: boolean;
    title: string;
    desc: string;
    total_seats: number;
    zombie_seats_30d: number;
    total_azure_acr_impact_usd: number;
  };
}

export interface GitHubCopilotSeat {
  login: string;
  plan: "business" | "enterprise";
  editor: string;
  last_activity_at: string;
  idle_days: number;
  included_pru: number;
  used_pru: number;
  overage_pru: number;
  overage_acr_usd: number;
  status: string;
}

export interface GitHubCopilotQuotaSnapshot {
  login: string;
  copilot_plan: string;
  raw_copilot_plan?: string;
  access_type_sku?: string;
  organizations: string[];
  seat_price_usd?: number;
  included_pru_standard?: number;
  counts_toward_org_acr?: boolean;
  governance_channel?: string;
  token_based_billing: boolean;
  quota_reset_date: string;
  entitlement: number;
  credits_used: number;
  remaining: number;
  used_pct: number;
  remaining_pct: number;
  unlimited_chat?: boolean;
  overage_count: number;
  overage_permitted: boolean;
  is_internal_mega_pool: boolean;
}

export interface GitHubCopilotLocalUsage {
  available: boolean;
  cycle_label: string;
  attribution_note?: string;
  totals: {
    calls?: number;
    uncached_input_tokens?: number;
    cache_read_tokens?: number;
    cache_write_tokens?: number;
    cache_write_long_tokens?: number;
    output_tokens?: number;
    total_tokens?: number;
    ai_credits?: number;
    classic_pru?: number;
    equivalent_foundry_usd?: number;
  };
  by_model: Array<{
    model: string;
    reasoning_effort: string;
    calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    cache_hit_pct: number;
    ai_credits: number;
    classic_pru: number;
    avg_ttft_ms: number;
    equivalent_foundry_usd: number;
  }>;
}

/** Deprecated since v6.6: invented PRU/credit conversions were removed server-side. */
export interface GitHubCopilotShadowEval {
  available: boolean;
  deprecated?: boolean;
  reason?: string;
}

export interface GitHubCopilotDualPriceRow {
  model: string;
  product: string;
  sku: string;
  tokens: { input: number; output: number; cache_read: number; cache_write: number; total: number };
  github_net_usd: number;
  github_confidence: "actual";
  foundry_equivalent_usd: number | null;
  foundry_confidence: "estimate";
  foundry_status: "ok" | "no_equivalent";
  foundry_rate_source: string;
}

export interface GitHubCopilotDualPriceComparison {
  available: boolean;
  source: "github_billing_api" | "none";
  scope: { type: "org" | "enterprise" | "user" | ""; slug: string };
  period: { year: number; month: number } | null;
  reason: string;
  currency: "USD";
  rows: GitHubCopilotDualPriceRow[];
  totals: { github_net_usd: number; foundry_equivalent_usd: number; models_without_equivalent: number };
  legacy_note: string;
}

export interface GitHubCopilotAccountView {
  quota: GitHubCopilotQuotaSnapshot;
  local_client_usage: GitHubCopilotLocalUsage;
  commercial_shadow_eval: GitHubCopilotShadowEval;
  paid_seat_count?: number;
  base_seat_commitment_usd?: number;
  overage_acr_usd?: number;
}

export interface GitHubCopilotSummary {
  enabled: boolean;
  data_source: string;
  detected_github_user?: string;
  checked_logins?: string[];
  discovered_accounts?: Array<{
    login: string;
    copilot_plan: string;
    organizations: string[];
    seat_price_usd?: number;
    counts_toward_org_acr?: boolean;
    governance_channel?: string;
    entitlement: number;
    credits_used: number;
    used_pct: number;
    selected: boolean;
    checked?: boolean;
  }>;
  account_views?: Record<string, GitHubCopilotAccountView>;
  checked_aggregate?: GitHubCopilotAccountView;
  tier_governance_guide?: Array<{
    tier: string;
    seat_price: string;
    included_quota: string;
    acr_impact: string;
  }>;
  personal_seat_quota?: GitHubCopilotQuotaSnapshot | null;
  local_client_usage?: GitHubCopilotLocalUsage;
  commercial_shadow_eval?: GitHubCopilotShadowEval;
  dual_price_comparison?: GitHubCopilotDualPriceComparison;
  quota_data_label?: string;
  api_status_note?: string;
  boundary_explanation: string;
  plan_tier: "business" | "enterprise";
  org_or_enterprise: string;
  total_seats: number;
  active_seats_30d: number;
  zombie_seats_30d: number;
  reclaimable_monthly_usd: number;
  base_seat_commitment_usd: number;
  total_included_pru: number;
  total_used_pru: number;
  total_overage_pru: number;
  overage_acr_usd: number;
  total_azure_acr_impact_usd: number;
  monthly_overage_cap_usd: number;
  seats: GitHubCopilotSeat[];
  config: {
    enabled?: boolean;
    preferred_gh_user?: string;
    selected_gh_accounts?: string[];
    gh_accounts_configured?: boolean;
    org_or_enterprise?: string;
    scope_type?: "org" | "enterprise";
    auth_mode?: "gh_cli" | "pat_token";
    github_token?: string;
    has_github_token?: boolean;
    plan_tier?: "business" | "enterprise";
    assigned_seats_override?: number;
    azure_acr_subscription_id?: string;
    monthly_overage_cap_usd?: number;
    billing_org?: string;
    billing_enterprise?: string;
  };
  pat_helper_commands?: {
    macos_linux_copy_pat_cmd: string;
    windows_ps1_copy_pat_cmd: string;
  };
}

export interface UnifiedStreamRow {
  id: string;
  timestamp: string;
  channel: "builtin_gateway" | "litellm_gateway" | "newapi_gateway" | "external_gateway" | "azure_monitor_direct";
  actor_label: string;
  team_or_source: string;
  client_ip: string;
  geo_location: string;
  auth_mode: string;
  region: string;
  resource_name: string;
  deployment_name: string;
  model_name: string;
  calls: number;
  status_code: number;
  ttft_ms: number;
  latency_ms: number;
  uncached_input_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cache_write_long_tokens?: number;
  output_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  is_long_context?: boolean;
  long_context_calls?: number;
  max_single_prompt_tokens?: number;
  pricing_tier_label?: string;
  input_rate_per_1m: number;
  cache_read_rate_per_1m: number;
  cache_write_rate_per_1m: number;
  cache_write_long_rate_per_1m?: number;
  output_rate_per_1m: number;
  cost_usd: number;
  cache_savings_usd: number;
  is_simulated: boolean;
  note: string;
  hop_trace?: {
    caller: string;
    key_masked: string;
    entry_gateway: string;
    fg_plane: string;
    foundry_target: string;
  };
}

export interface UnifiedLedgerAnalytics {
  window_hours: number;
  include_simulated: boolean;
  simulated_rows_detected: number;
  totals: {
    calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    total_tokens: number;
    foundry_cost_usd: number;
    foundry_cache_savings_usd: number;
    github_copilot_acr_usd: number;
    combined_enterprise_ai_usd: number;
    work_hours_calls: number;
    work_hours_cost_usd: number;
    off_hours_calls: number;
    off_hours_cost_usd: number;
  };
  by_key_lifecycle: Array<{
    principal_id: string | null;
    key_label: string;
    principal_email: string;
    display_name: string;
    origin_desc: string;
    key_type: string;
    auth_mode: string;
    created_at: string;
    key_age_days: number;
    first_used_at: string;
    last_used_at: string;
    idle_days: number;
    distinct_ips: number;
    health: string;
    health_label: string;
    calls: number;
    off_hours_calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    total_tokens: number;
    cost_usd: number;
    cache_savings_usd: number;
    spent_today_usd: number;
    daily_budget_usd: number;
    spent_month_usd: number;
    monthly_budget_usd: number;
  }>;
  by_model_4d: Array<{
    model_name: string;
    resources: string[];
    calls: number;
    long_context_calls?: number;
    avg_prompt_per_call?: number;
    pricing_tier_badge?: string;
    p50_ttft_ms: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    total_tokens: number;
    cache_hit_pct: number;
    cost_usd: number;
    cache_savings_usd: number;
    rates: ModelRateMeta;
  }>;
  by_time_shift: Array<{
    period_label: string;
    shift_tag: string;
    calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    total_tokens: number;
    cost_usd: number;
    cache_savings_usd: number;
  }>;
  by_org_sub: Array<{
    scope_label: string;
    subscription_name: string;
    resource_name: string;
    region: string;
    direct_calls: number;
    governed_calls: number;
    calls: number;
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cache_write_long_tokens?: number;
    output_tokens: number;
    total_tokens: number;
    cost_usd: number;
    cache_savings_usd: number;
  }>;
  unified_stream: UnifiedStreamRow[];
  github_copilot: GitHubCopilotSummary;
}

export interface FinopsScenarioPreset {
  id: string;
  modality?: "text" | "realtime_voice";
  label: string;
  subtitle: string;
  daily_requests: number;
  avg_input_tokens: number;
  cache_hit_pct?: number;
  cache_hit_ratio?: number;
  avg_output_tokens: number;
  daily_voice_sessions?: number;
  avg_session_minutes?: number;
}

export interface AlertEventItem {
  id: string;
  rule_name?: string;
  severity: string;
  title: string;
  detail: string;
  principal_email?: string | null;
  channels_dispatched: string[];
  auto_action_taken: string;
  created_at: string;
  acted_at?: string;
  archived_at?: string;
  acknowledged_by?: string;
  delivery_state?: "delivered" | "error" | "local_only";
  delivery_label?: string;
}

export interface AlertRetentionPolicy {
  auto_archive_on_ack: boolean;
  auto_archive_stale_days: number;
  purge_archived_after_days: number;
  max_rotation_logs_keep: number;
  max_benchmark_runs_keep: number;
}


export interface FinOpsReconciliationRow {
  date: string;
  resource_name: string;
  subscription_id: string;
  actual: number | null;
  actual_currency: string;
  estimated_usd: number;
  delta_pct: number | null;
  currency_mismatch: boolean;
}

export interface FinOpsReconciliation {
  available: boolean;
  days: number;
  from: string;
  to: string;
  rows: FinOpsReconciliationRow[];
  totals: { actual_by_currency: Record<string, number>; estimated_usd: number; delta_pct: number | null };
  errors: Array<{ subscription_id: string; status: number; message: string }>;
  latency_note: string;
  subscriptions_queried: number;
}

/** Onboarding redeem (v6.6): the raw Virtual Key is never returned; it is delivered via device-bound lease. */
export interface OnboardingRedeemResponse {
  principal_id: string;
  email: string;
  display_name: string;
  virtual_key_masked: string;
  me_portal_session_token: string;
  selected_harnesses: string[];
  bootstrap_command_macos_linux: string;
  bootstrap_command_windows_ps1: string;
  personal_portal_url: string;
  redeem_code_expires_at: string;
  key_delivery?: "device_bound_lease";
}

export interface MeRotateKeyResponse {
  principal_id: string;
  email: string;
  virtual_key_masked: string;
  prev_key_expires_at: string;
  me_portal_session_token: string;
  bootstrap_command_macos_linux: string;
  bootstrap_command_windows_ps1: string;
  expires_at: string;
  key_delivery?: "device_bound_lease";
}
