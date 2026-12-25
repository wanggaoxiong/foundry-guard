from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


SecurityMode = Literal["entra_rbac", "key_vault", "auto_rotation"]
GatewayEngine = Literal["litellm", "newapi"]
RiskTier = Literal["L0_READ", "L1_MUTATE", "L2_CRITICAL"]
WorkspaceMode = Literal["azure_live", "demo_sandbox"]
AzureAuthMethod = Literal["az_cli", "managed_identity", "service_principal", "bearer_token"]


class AuthLoginRequest(BaseModel):
    email: str = "admin@contoso.com"
    passcode: str = ""
    # Deprecated / ignored: the server decides the role from which passcode matched
    # (FG_ADMIN_PASSCODE -> admin, FG_MEMBER_PASSCODE -> member). Kept optional for backward compatibility.
    role: str | None = None


class ConnectionSettingsUpdate(BaseModel):
    workspace_mode: WorkspaceMode = "azure_live"
    auth_method: AzureAuthMethod = "az_cli"
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    bearer_token: str = ""
    clear_client_secret: bool = False
    clear_bearer_token: bool = False
    selected_subscriptions: list[str] = Field(default_factory=list)
    subscriptions_explicitly_configured: bool = False
    prefer_az_cli_mutations: bool = True
    brain_resource_name: str = ""
    brain_deployment: str = ""
    realtime_resource_name: str = ""
    realtime_deployment: str = ""
    voice_recognition_mode: Literal["local_first", "cloud_hybrid"] = "local_first"


class AzCliInstallRequest(BaseModel):
    method: Literal["auto", "brew", "venv", "apt", "dnf", "winget"] = "auto"
    dry_run: bool = False


class PricingUpsertRequest(BaseModel):
    model_name: str
    input_per_1m: float = Field(ge=0.0)
    cache_read_per_1m: float = Field(ge=0.0)
    cache_write_per_1m: float = Field(ge=0.0)
    output_per_1m: float = Field(ge=0.0)
    context_cliff_tokens: int | None = Field(default=None, ge=0, le=5000000)
    long_context_multiplier: float | None = Field(default=None, ge=1.0, le=10.0)
    # LONG-tier cache write rate (Anthropic 1h / Azure OpenAI 12h); None = keep stored value, 0 = bill at the short write rate
    cache_write_long_per_1m: float | None = Field(default=None, ge=0.0)
    # Output multiplier above the context cliff; None = keep stored value, 0 = derive from long_context_multiplier
    long_context_output_multiplier: float | None = Field(default=None, ge=0.0, le=10.0)


class SecurityModeUpdateRequest(BaseModel):
    security_mode: SecurityMode
    disable_local_auth: bool | None = None
    key_vault_name: str | None = None
    token_renewal_minutes: int = Field(default=45, ge=5, le=59)
    rotation_interval_days: int = Field(default=14, ge=1, le=90)
    execute_live_azure: bool = False


class ResourceConnectivityProbeRequest(BaseModel):
    deployment_name: str = ""
    auth_override: Literal["auto", "entra_bearer", "api_key"] = "auto"
    execute_live_azure: bool = True


class ResourceAuthMigrationRequest(BaseModel):
    target_mode: SecurityMode
    probe_deployment: str = ""
    key_vault_name: str = ""
    secret_name: str = ""
    disable_local_auth_on_entra: bool = True
    execution_mode: Literal["dry_run", "live_azure", "drill_rollback"] = "live_azure"
    simulate_failure_stage: Literal["", "candidate_auth", "cloud_apply", "post_probe"] = ""


class DeploymentCreateRequest(BaseModel):
    subscription_id: str | None = None
    resource_group: str | None = None
    resource_id: str | None = None
    resource_name: str = "foundry-core-prod"
    project_name: str | None = None
    region: str = "eastus"
    deployment_name: str
    model_name: str
    model_version: str = ""
    model_format: str = "OpenAI"
    sku: str = "GlobalStandard"
    capacity_tpm_k: int = Field(default=150, ge=1, le=10000, description="Allocated TPM in thousands")
    security_mode: SecurityMode = "entra_rbac"
    enable_diagnostics: bool = True
    sync_gateway: bool = True
    sync_codex: bool = False
    set_as_voice_brain: bool = False
    execute_live_azure: bool = False


class DeploymentScaleRequest(BaseModel):
    capacity_tpm_k: int = Field(ge=1, le=10000)
    execute_live_azure: bool = False


class PrincipalCreateRequest(BaseModel):
    email: str
    display_name: str
    team: str = "Engineering"
    role: str = "developer"
    auth_mode: SecurityMode = "entra_rbac"
    target_channel: Literal["builtin", "litellm", "newapi"] = "builtin"
    bound_gateway_node_id: str = ""
    allowed_regions: list[str] = Field(default_factory=lambda: ["eastus", "eastus2", "swedencentral"])
    allowed_models: list[str] = Field(default_factory=lambda: ["gpt-5.4", "gpt-6.2-sol", "gpt-4.1-mini"])
    allowed_resources: list[str] = Field(default_factory=lambda: ["*"])
    rpm_limit: int = Field(default=60, ge=1, le=50000)
    tpm_limit: int = Field(default=120000, ge=1000, le=100000000)
    daily_budget_usd: float = Field(default=25.0, ge=0.5, le=100000.0)
    monthly_budget_usd: float = Field(default=500.0, ge=1.0, le=1000000.0)
    allowed_ips: list[str] = Field(default_factory=list)


class PrincipalRotateKeyRequest(BaseModel):
    grace_hours: int = Field(default=24, ge=0, le=72)


class PrincipalPatchRequest(BaseModel):
    team: str | None = None
    display_name: str | None = None
    policy_template_id: str | None = None
    expires_at: str | None = None
    max_context_tokens: int | None = Field(default=None, ge=0, le=2000000)
    economy_fallback_model: str | None = None
    allowed_regions: list[str] | None = None
    allowed_models: list[str] | None = None
    allowed_resources: list[str] | None = None
    allowed_ips: list[str] | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=50000)
    tpm_limit: int | None = Field(default=None, ge=1000, le=100000000)
    daily_budget_usd: int | float | None = Field(default=None, ge=0.5, le=100000.0)
    monthly_budget_usd: int | float | None = Field(default=None, ge=1.0, le=10000000.0)
    status: Literal["active", "frozen"] | None = None
    auth_mode: SecurityMode | None = None


class TelemetryIngestRequest(BaseModel):
    principal_email: str = "alice@contoso.com"
    client_ip: str = "203.0.113.42"
    geo_location: str | None = None
    user_agent: str = "codex-cli/1.0.24"
    auth_mode: SecurityMode = "entra_rbac"
    region: str = "eastus2"
    resource_name: str = "foundry-eastus2-prod"
    deployment_name: str = "gpt-5.4"
    model_name: str = "gpt-5.4"
    wire_api: str = "responses"
    status_code: int = 200
    ttft_ms: int = 310
    latency_ms: int = 1280
    service_tier: str = "default"
    usage: dict[str, Any] = Field(default_factory=dict)
    prompt_preview: str = "[Redacted metadata-only governance summary]"


class GatewayBootstrapRequest(BaseModel):
    target_type: Literal["local", "ssh", "external_url"] = "local"
    ssh_host: str | None = None
    ssh_port: int = 22
    ssh_key_path: str | None = None
    external_endpoint: str | None = None
    admin_key: str = Field(default="", pattern=r"^[^\r\n#]*$")
    callback_base_url: str = ""
    engine: GatewayEngine = "litellm"
    mode: Literal["auto", "check-only", "adopt-only", "provision"] = "auto"
    port: int | None = None
    bind_host: Literal["127.0.0.1", "0.0.0.0"] = "127.0.0.1"
    dry_run: bool = True
    wire_foundry_channels: bool = True
    upstream_mode: Literal["fg_bridge", "azure_direct"] = "fg_bridge"
    upstream_resource_name: str = ""
    upstream_resource_names: list[str] = Field(default_factory=list)
    fg_bridge_url: str = "http://127.0.0.1:8787/v1"
    image_registry: str = Field(default="", pattern=r"^[A-Za-z0-9._:/-]*$")
    async_provision: bool = False


class GatewayUpstreamResourcesUpdateRequest(BaseModel):
    upstream_resource_names: list[str] = Field(default_factory=list)
    upstream_mode: Literal["fg_bridge", "azure_direct"] | None = None


class GatewayTestInferenceRequest(BaseModel):
    model: str = ""
    prompt: str = "Reply with OK in one short sentence."


class GatewayRotateKeysRequest(BaseModel):
    rotate_bridge_key: bool = True
    rotate_client_key: bool = True
    rotate_admin_key: bool = False
    grace_hours: int = Field(default=24, ge=0, le=72)


class KeyHygieneApproveRequest(BaseModel):
    sweep_zero_call_test_keys: bool = True
    sweep_orphan_bridge_keys: bool = True
    archive_dry_run_gateways: bool = True


class CodexFleetConfigUpdate(BaseModel):
    provider_id: str = "foundry-guard"
    provider_name: str = "Azure Foundry (Guard Managed)"
    model: str = "gpt-6.2-terra"
    reasoning_effort: Literal["low", "medium", "high"] = "medium"
    base_url: str = "http://127.0.0.1:8787/v1"
    wire_api: Literal["responses", "chat"] = "responses"
    multi_agent: bool = True
    sync_to_gateway: bool = True


class AlertRuleUpdateRequest(BaseModel):
    rule_id: str | None = None
    name: str
    metric_type: Literal["multi_ip_anomaly", "daily_budget_pct", "tpm_saturation_pct", "auth_failure_burst"]
    threshold: float
    window_minutes: int = 5
    channels: list[Literal["email", "sms", "teams"]] = Field(default_factory=lambda: ["teams", "email"])
    auto_freeze: bool = True
    auto_rotate_keys: bool = False
    enabled: bool = True


class NotificationChannelConfig(BaseModel):
    email_to: str = "secops@contoso.com"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True
    sms_to: str = "+8613800138000"
    sms_webhook_url: str = ""
    teams_webhook_url: str = ""


class VoiceCommandRequest(BaseModel):
    transcript: str
    locale: str = "zh-CN"
    actor_email: str = "admin@contoso.com"


class BlueprintExecuteRequest(BaseModel):
    blueprint_id: str
    confirmed_by: str = "admin@contoso.com"
    override_params: dict[str, Any] | None = None


class LocalScanRequest(BaseModel):
    scan_scope: Literal["sandbox", "user_home", "custom"] = "user_home"
    custom_path: str | None = None


class LocalHardenRequest(BaseModel):
    scan_scope: Literal["sandbox", "user_home", "custom"] = "sandbox"
    custom_path: str | None = None
    finding_ids: list[str] = Field(default_factory=list)
    preview_only: bool = True
    commit_label: str = "Security Hardening & Secret Convergence"


class VaultRollbackRequest(BaseModel):
    version_id: str
    file_path: str | None = None


class BenchmarkRunRequest(BaseModel):
    target_models: list[str] = Field(default_factory=lambda: ["gpt-6.2-terra", "gpt-6.2-sol", "gpt-6.1-luna", "DeepSeek-V4-Pro"])
    prompt_preset: Literal["coding_refactor", "rag_synthesis", "agent_tool_call", "custom"] = "coding_refactor"
    custom_prompt: str = ""
    expected_output_tokens: int = Field(default=320, ge=32, le=4096)
    live_probe: bool = False


class CostSimulationRequest(BaseModel):
    modality: Literal["text", "realtime_voice"] = "text"
    daily_requests: int = Field(default=5000, ge=1, le=10000000)
    avg_input_tokens: int = Field(default=12000, ge=10, le=1000000)
    cache_hit_ratio: float = Field(default=0.70, ge=0.0, le=0.99)
    cache_write_ratio: float = Field(default=0.05, ge=0.0, le=0.50)
    avg_output_tokens: int = Field(default=1200, ge=1, le=200000)
    daily_voice_sessions: int = Field(default=800, ge=1, le=1000000)
    avg_session_minutes: float = Field(default=3.5, ge=0.2, le=240.0)


CloudEnvironment = Literal["AzureCloud", "AzureChinaCloud"]
AccountAuthType = Literal["host_az_cli", "isolated_az_profile", "managed_identity", "service_principal", "bearer_token"]
PathFilterType = Literal["all", "direct", "builtin", "litellm", "newapi", "external"]


class CloudAccountCreateRequest(BaseModel):
    alias: str = Field(min_length=1, max_length=80)
    cloud_env: CloudEnvironment = "AzureCloud"
    auth_type: AccountAuthType = "isolated_az_profile"
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    bearer_token: str = ""
    selected_subscriptions: list[str] = Field(default_factory=list)
    enabled: bool = True


class CloudAccountPatchRequest(BaseModel):
    alias: str | None = None
    selected_subscriptions: list[str] | None = None
    tenant_id: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    bearer_token: str | None = None
    enabled: bool | None = None


class ConsentPolicyUpdateRequest(BaseModel):
    l1_read_only_inventory: bool = True
    l1_azure_monitor_metrics: bool = True
    l2_log_analytics_ingestion: bool = False
    l2_app_insights_prompt_trace: bool = False
    l2_live_benchmark_probes: bool = False
    l2_sms_paid_channel: bool = False
    l3_allow_resource_mutations: bool = False
    estimated_daily_log_gb: float = Field(default=0.5, ge=0.0, le=500.0)
    confirmed_by: str = "admin@local.foundry"


RolloutStage = Literal["stage_1_observe", "stage_2_guardrail", "stage_3_enforce"]


class GovernanceStageUpdateRequest(BaseModel):
    rollout_stage: RolloutStage = "stage_2_guardrail"
    display_currency: Literal["USD", "CNY"] = "USD"
    usd_to_cny_rate: float = Field(default=7.25, ge=1.0, le=20.0)
    ptu_hourly_rate_usd: float = Field(default=2.00, ge=0.05, le=100.0)


class TelemetryBusinessEventRequest(BaseModel):
    event_name: str = Field(min_length=1, max_length=80)
    actor_role: str = "admin"
    entity_id: str = ""
    detail: str = ""


class GitHubCopilotConfigUpdate(BaseModel):
    enabled: bool = False
    preferred_gh_user: str = ""
    selected_gh_accounts: list[str] = Field(default_factory=list)
    gh_accounts_configured: bool = False
    org_or_enterprise: str = ""
    scope_type: Literal["org", "enterprise"] = "org"
    auth_mode: Literal["gh_cli", "pat_token"] = "gh_cli"
    github_token: str = ""
    plan_tier: Literal["business", "enterprise"] = "enterprise"
    assigned_seats_override: int = Field(default=0, ge=0, le=100000)
    azure_acr_subscription_id: str = ""
    monthly_overage_cap_usd: float = Field(default=500.0, ge=0.0, le=1000000.0)
    # GitHub AI Credits billing usage source (`/organizations/{org}/settings/billing/ai_credit/usage` or the
    # `/enterprises/{ent}/...` variant). Empty -> falls back to `org_or_enterprise` + `scope_type`.
    billing_org: str = Field(default="", max_length=100)
    billing_enterprise: str = Field(default="", max_length=100)


class AlertRetentionPolicyUpdate(BaseModel):
    auto_archive_on_ack: bool = True
    auto_archive_stale_days: int = Field(default=7, ge=1, le=365)
    purge_archived_after_days: int = Field(default=90, ge=7, le=3650)
    max_rotation_logs_keep: int = Field(default=50, ge=10, le=1000)
    max_benchmark_runs_keep: int = Field(default=30, ge=5, le=500)


class HarnessSyncConfigRequest(BaseModel):
    harness_ids: list[str] = Field(default_factory=lambda: ["codex-cli", "claude-code", "opencode"])
    principal_email: str = "admin@local.foundry"
    auth_strategy: Literal["fg_bridge_subkey", "entra_dynamic_helper", "key_vault_rotated"] = "fg_bridge_subkey"
    gateway_base_url: str = ""
    sandbox_only: bool = True


class HarnessInstallPlanRequest(BaseModel):
    harness_ids: list[str] = Field(default_factory=list)
    os_family: Literal["auto", "macos", "linux", "windows"] = "auto"
    execute_approved_local: bool = False


class OnboardingLinkCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=120)
    display_name: str = Field(default="研发成员", min_length=1, max_length=80)
    team: str = Field(default="Engineering", min_length=1, max_length=80)
    policy_template_id: str = "tpl-senior-eng"
    allowed_models: list[str] | None = None
    allowed_resources: list[str] = Field(default_factory=lambda: ["*"])
    daily_budget_usd: float | None = Field(default=None, ge=0.5, le=10000.0)
    expires_days: int | None = Field(default=None, ge=0, le=3650)
    recommended_harnesses: list[str] = Field(default_factory=lambda: ["codex-cli", "claude-code", "opencode"])
    ttl_hours: int = Field(default=72, ge=1, le=720)
    max_uses: int = Field(default=1, ge=1, le=20)
    public_base_url: str = ""


class OnboardingRedeemRequest(BaseModel):
    token: str = Field(min_length=8, max_length=256)
    selected_harnesses: list[str] = Field(default_factory=lambda: ["codex-cli", "claude-code", "opencode"])
    consent_confirmed: bool = True
    public_base_url: str = ""


class OnboardingLeaseRequest(BaseModel):
    code: str = Field(min_length=8, max_length=256)
    device_fp: str = Field(min_length=6, max_length=160)
    hostname: str = Field(default="", max_length=120)
    os_family: str = Field(default="linux", max_length=40)


class OnboardingAckRequest(BaseModel):
    code: str = Field(min_length=8, max_length=256)
    device_fp: str = Field(min_length=6, max_length=160)
    hostname: str = Field(default="", max_length=120)
    os_family: str = Field(default="linux", max_length=40)
    installed_harnesses: list[str] = Field(default_factory=list)
    config_revision: int = Field(default=1, ge=1, le=100000)


class GatewayRootPasswordReconcileRequest(BaseModel):
    force: bool = False


class MeLoginRequest(BaseModel):
    virtual_key: str = Field(min_length=8, max_length=256)


class MeBootstrapRegenRequest(BaseModel):
    selected_harnesses: list[str] = Field(default_factory=lambda: ["codex-cli", "claude-code", "opencode"])
    public_base_url: str = ""


class MeClientPostureUploadRequest(BaseModel):
    device_fp: str = Field(min_length=6, max_length=160)
    hostname: str = Field(default="developer-host", max_length=120)
    os_family: str = Field(default="linux", max_length=40)
    posture_score: int = Field(default=100, ge=0, le=100)
    redacted_findings: list[dict[str, Any]] = Field(default_factory=list)
    lan_exposed_ports: list[dict[str, Any]] = Field(default_factory=list)


class MeSecurityCheckupRequest(BaseModel):
    use_llm: bool = False
    authorized_model: str = "gpt-5.4"
    scan_scope: Literal["sandbox", "home_summary"] = "sandbox"


class BurstGrantCreateRequest(BaseModel):
    requested_usd: float = Field(default=20.0, ge=1.0, le=5000.0)
    duration_hours: int = Field(default=24, ge=1, le=168)
    reason: str = Field(default="版本发布临时压测提额", min_length=2, max_length=200)


class BurstGrantDecisionRequest(BaseModel):
    approved: bool | None = None
    approve: bool | None = None
    reviewer: str = "admin"

    def is_approved(self) -> bool:
        if self.approved is not None:
            return bool(self.approved)
        if self.approve is not None:
            return bool(self.approve)
        return True


class TeamQuotaUpsertRequest(BaseModel):
    team: str = Field(min_length=1, max_length=80)
    monthly_budget_usd: float = Field(default=2000.0, ge=5.0, le=10000000.0)


class PrincipalOffboardRequest(BaseModel):
    reason: str = Field(default="员工离职 / 权限清退", max_length=200)


class SentinelAnalyzeRequest(BaseModel):
    authorized_model: str = "gpt-5.4"
    auto_engage_tarpit_on_high: bool = False


class SentinelCountermeasureRequest(BaseModel):
    target_type: Literal["ip", "principal"] = "ip"
    target_value: str = Field(min_length=2, max_length=160)
    mode: Literal["tarpit_deception", "block_403", "release"] = "tarpit_deception"
    reason: str = "Manual security governance action"
    ttl_hours: int = Field(default=24, ge=1, le=720)


class SentinelPolicyUpdateRequest(BaseModel):
    daily_ai_budget_usd: float = Field(default=0.50, ge=0.05, le=100.0)
    auto_tarpit_on_canary: bool = False
    tarpit_chunk_delay_ms: int = Field(default=180, ge=10, le=2000)


class SentinelSimulateAttackRequest(BaseModel):
    scenario: Literal["canary_recon_chain", "prompt_injection_matrix", "distillation_scraping"] = "canary_recon_chain"


class GatewayDomainConfigRequest(BaseModel):
    canonical_public_url: str = Field(default="", max_length=240)
    fallback_origins: list[str] = Field(default_factory=list)
    prefer_canonical_domain: bool = True
    cloudflare_tunnel_enabled: bool = False


class DeviceCommandCreateRequest(BaseModel):
    action: Literal["rollback_original", "rollback_baseline", "rollback_snapshot", "activate_fg", "sync_models"] = "rollback_original"
    target_snapshot_id: str = Field(default="", max_length=120)


class DeviceHeartbeatRequest(BaseModel):
    device_fp: str = Field(min_length=4, max_length=120)
    hostname: str = Field(default="workstation", max_length=120)
    os_family: str = Field(default="macos", max_length=32)
    active_codex_mode: Literal["original_direct", "foundry_guard", "unconfigured", "unknown"] = "unknown"
    active_codex_provider: str = Field(default="", max_length=120)
    snapshots: list[dict[str, Any]] = Field(default_factory=list)


class DeviceCommandAckRequest(BaseModel):
    ok: bool = True
    result_message: str = Field(default="", max_length=300)
    active_codex_mode: Literal["original_direct", "foundry_guard", "unconfigured", "unknown"] = "unknown"
    active_codex_provider: str = Field(default="", max_length=120)
    snapshots: list[dict[str, Any]] = Field(default_factory=list)


class DeploymentActionRequest(BaseModel):
    action: Literal[
        "check_now",
        "rollback_previous",
        "clear_quarantine",
        "refresh_status",
        "set_policy_auto",
        "set_policy_pinned",
    ] = "check_now"


class ApplianceKitLeaseRequest(BaseModel):
    channel: Literal["pinned", "auto"] = "pinned"
    public_origin: str = Field(default="", max_length=240)
    ttl_minutes: int = Field(default=30, ge=5, le=120)


class CopilotRemoteSyncRequest(BaseModel):
    ticket: str = Field(min_length=12, max_length=200)
    github_token: str = Field(min_length=8, max_length=300)
    local_usage_rows: list[dict[str, Any]] = Field(default_factory=list)
    cycle_label: str = Field(default="", max_length=80)






