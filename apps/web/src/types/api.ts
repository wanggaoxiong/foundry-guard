export type SecurityMode = "entra_rbac" | "key_vault" | "auto_rotation";
export type WorkspaceMode = "azure_live" | "demo_sandbox";
export type PathFilter = "all" | "direct" | "builtin" | "external";
export type TimeWindowHours = 1 | 6 | 24 | 168;
export type TabId =
  | "pulse"
  | "studio"
  | "benchmark"
  | "local"
  | "gateways"
  | "access"
  | "ledger"
  | "guardrails"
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
}

export interface ThreePathSources {
  all_combined?: { calls: number; tokens: number; cost_usd: number };
  builtin_gateway: { calls: number; tokens: number; cost_usd: number };
  external_gateways: { calls: number; tokens: number; cost_usd: number };
  azure_monitor_direct: {
    calls: number;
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
  service_commands: Record<string, string>;
}

export interface TimeSeriesBucket {
  bucket_iso?: string;
  hour_key: string;
  label: string;
  direct_calls: number;
  builtin_calls: number;
  external_calls: number;
  direct_tokens: number;
  builtin_tokens: number;
  external_tokens: number;
  direct_cost_usd: number;
  builtin_cost_usd: number;
  external_cost_usd: number;
  total_calls: number;
  total_tokens: number;
  total_cost_usd: number;
}

export interface TimeSeriesMeta {
  window_hours: number;
  step_minutes: number;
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
  rate_source: "catalog" | "custom" | "family_ref" | "fallback_estimate";
}

export interface ModelBreakdownRow {
  model_name: string;
  deployments?: string[];
  paths?: Array<"direct" | "builtin" | "external">;
  calls: number;
  zero_token_calls?: number;
  uncached_input_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  output_tokens: number;
  reasoning_tokens?: number;
  total_tokens: number;
  input_cost_usd?: number;
  cache_read_cost_usd?: number;
  cache_write_cost_usd?: number;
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
  auth_type: "host_az_cli" | "isolated_az_profile" | "service_principal" | "bearer_token";
  az_config_dir: string;
  tenant_id: string;
  client_id: string;
  has_client_secret: boolean;
  has_bearer_token: boolean;
  selected_subscriptions: string[];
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
    uncached_input_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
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
  account_id?: string;
  account_alias?: string;
  resource_group: string;
  region: string;
  endpoint: string;
  kind: string;
  security_mode: SecurityMode;
  disable_local_auth: number;
  diagnostic_logging: number;
  key_vault_name: string;
  active_key_slot: string;
  key1_masked: string;
  key2_masked: string;
  token_renewal_minutes: number;
  token_expires_at: string;
  rotation_interval_days: number;
  last_rotated_at: string;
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
  virtual_key: string;
  virtual_key_masked: string;
  allowed_regions: string[];
  allowed_models: string[];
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
}
