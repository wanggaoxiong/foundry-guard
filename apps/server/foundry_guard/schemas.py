from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


SecurityMode = Literal["entra_rbac", "key_vault", "auto_rotation"]
GatewayEngine = Literal["litellm", "newapi"]
RiskTier = Literal["L0_READ", "L1_MUTATE", "L2_CRITICAL"]


class SecurityModeUpdateRequest(BaseModel):
    security_mode: SecurityMode
    disable_local_auth: bool | None = None
    key_vault_name: str | None = None
    token_renewal_minutes: int = Field(default=45, ge=5, le=59)
    rotation_interval_days: int = Field(default=14, ge=1, le=90)


class DeploymentCreateRequest(BaseModel):
    resource_id: str | None = None
    resource_name: str = "foundry-core-prod"
    region: str = "swedencentral"
    deployment_name: str
    model_name: str
    model_version: str = "2026-05-01"
    sku: str = "GlobalStandard"
    capacity_tpm_k: int = Field(default=150, ge=1, le=5000, description="Allocated TPM in thousands (e.g. 150 = 150K TPM)")
    security_mode: SecurityMode = "entra_rbac"
    enable_diagnostics: bool = True
    sync_gateway: bool = True
    sync_codex: bool = False
    set_as_voice_brain: bool = False


class DeploymentScaleRequest(BaseModel):
    capacity_tpm_k: int = Field(ge=1, le=5000)


class PrincipalCreateRequest(BaseModel):
    email: str
    display_name: str
    team: str = "Engineering"
    role: str = "developer"
    auth_mode: SecurityMode = "entra_rbac"
    allowed_regions: list[str] = Field(default_factory=lambda: ["eastus2", "swedencentral"])
    allowed_models: list[str] = Field(default_factory=lambda: ["gpt-5.4", "gpt-4.1-mini"])
    rpm_limit: int = Field(default=60, ge=1, le=10000)
    tpm_limit: int = Field(default=120000, ge=1000, le=50000000)
    daily_budget_usd: float = Field(default=25.0, ge=0.5, le=100000.0)
    allowed_ips: list[str] = Field(default_factory=list)


class PrincipalPatchRequest(BaseModel):
    allowed_regions: list[str] | None = None
    allowed_models: list[str] | None = None
    rpm_limit: int | None = Field(default=None, ge=1, le=10000)
    tpm_limit: int | None = Field(default=None, ge=1000, le=50000000)
    daily_budget_usd: float | None = Field(default=None, ge=0.5, le=100000.0)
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
    usage: dict[str, Any] = Field(default_factory=dict)
    prompt_preview: str = "[Redacted metadata-only governance summary]"


class GatewayBootstrapRequest(BaseModel):
    target_type: Literal["local", "ssh"] = "local"
    ssh_host: str | None = None
    ssh_port: int = 22
    ssh_key_path: str | None = None
    engine: GatewayEngine = "litellm"
    mode: Literal["auto", "check-only", "adopt-only", "provision"] = "auto"
    port: int | None = None
    dry_run: bool = True
    wire_foundry_channels: bool = True


class CodexFleetConfigUpdate(BaseModel):
    provider_id: str = "foundry-guard"
    provider_name: str = "Azure Foundry (Guard Managed)"
    model: str = "gpt-5.4"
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
