from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def hash_virtual_key(raw_vk: str) -> str:
    return hashlib.sha256(raw_vk.encode("utf-8")).hexdigest()


DEFAULT_MODEL_PRICING = [
    ("gpt-6.2-sol", 3.00, 0.30, 3.00, 12.00),
    ("gpt-6.2-astra", 2.80, 0.28, 2.80, 11.20),
    ("gpt-6.1-sol", 2.60, 0.26, 2.60, 10.40),
    ("gpt-6-astra", 2.50, 0.25, 2.50, 10.00),
    ("gpt-5.6-sol", 2.50, 0.25, 2.50, 10.00),
    ("gpt-5.4-pro", 5.00, 0.50, 5.00, 20.00),
    ("gpt-5.4", 2.50, 0.25, 2.50, 10.00),
    ("gpt-5.4-mini", 0.35, 0.035, 0.35, 1.40),
    ("gpt-5.3-codex", 2.00, 0.20, 2.00, 8.00),
    ("gpt-5.3-chat", 1.80, 0.18, 1.80, 7.20),
    ("gpt-realtime-2.1", 4.00, 0.40, 4.00, 16.00),
    ("gpt-realtime", 4.00, 0.40, 4.00, 16.00),
    ("gpt-4.1-mini", 0.40, 0.04, 0.40, 1.60),
    ("claude-sonnet-4.5", 3.00, 0.30, 3.75, 15.00),
    ("DeepSeek-V4-Pro", 0.65, 0.14, 0.65, 2.40),
    ("deepseek-r1", 0.55, 0.14, 0.55, 2.19),
    ("text-embedding-3-small", 0.02, 0.02, 0.02, 0.00),
    ("gpt-image-2.5-flare", 5.00, 0.50, 5.00, 15.00),
    ("gpt-image-2.5-sunburst", 5.00, 0.50, 5.00, 15.00),
    ("gpt-image-2", 4.00, 0.40, 4.00, 12.00),
    ("gpt-image-1.5", 3.50, 0.35, 3.50, 10.00),
]


class Database:
    """Thread-safe SQLite WAL persistence engine with Physical Live vs Demo Isolation and SHA-256 Key Hashing."""

    def __init__(self, db_path: str | None = None, seed_demo: bool | None = None) -> None:
        resolved = db_path or os.environ.get("FG_DB_PATH", str(Path.cwd() / ".foundry-guard-data" / "foundry_guard.db"))
        self.db_path = resolved
        if seed_demo is None:
            self.seed_demo = os.environ.get("FG_AZURE_MODE", "auto") == "twin" or resolved.endswith("_demo.db")
        else:
            self.seed_demo = seed_demo
        if resolved != ":memory:":
            Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_if_empty()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS foundry_resources (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    subscription_id TEXT NOT NULL,
                    resource_group TEXT NOT NULL,
                    region TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'AIServices',
                    security_mode TEXT NOT NULL DEFAULT 'entra_rbac',
                    disable_local_auth INTEGER NOT NULL DEFAULT 1,
                    diagnostic_logging INTEGER NOT NULL DEFAULT 1,
                    key_vault_name TEXT NOT NULL DEFAULT 'kv-foundry-guard-prod',
                    active_key_slot TEXT NOT NULL DEFAULT 'key1',
                    key1_masked TEXT NOT NULL,
                    key2_masked TEXT NOT NULL,
                    token_renewal_minutes INTEGER NOT NULL DEFAULT 45,
                    token_expires_at TEXT NOT NULL,
                    rotation_interval_days INTEGER NOT NULL DEFAULT 14,
                    last_rotated_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS foundry_deployments (
                    id TEXT PRIMARY KEY,
                    resource_id TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    region TEXT NOT NULL,
                    deployment_name TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    sku TEXT NOT NULL DEFAULT 'GlobalStandard',
                    capacity_tpm_k INTEGER NOT NULL,
                    rpm_limit INTEGER NOT NULL,
                    is_voice_brain INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'Succeeded',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS regional_quotas (
                    region TEXT NOT NULL,
                    model_family TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    total_tpm_k INTEGER NOT NULL,
                    used_tpm_k INTEGER NOT NULL,
                    PRIMARY KEY (region, model_family, sku)
                );

                CREATE TABLE IF NOT EXISTS model_pricing (
                    model_name TEXT PRIMARY KEY,
                    input_per_1m REAL NOT NULL,
                    cache_read_per_1m REAL NOT NULL,
                    cache_write_per_1m REAL NOT NULL,
                    output_per_1m REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS foundry_projects (
                    id TEXT PRIMARY KEY,
                    resource_id TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    project_name TEXT NOT NULL,
                    region TEXT NOT NULL,
                    subscription_id TEXT NOT NULL,
                    resource_group TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS foundry_catalog (
                    region TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    model_format TEXT NOT NULL DEFAULT 'OpenAI',
                    skus_json TEXT NOT NULL DEFAULT '["GlobalStandard","DataZoneStandard"]',
                    max_capacity INTEGER NOT NULL DEFAULT 1000,
                    PRIMARY KEY (region, model_name, model_version)
                );

                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    email TEXT NOT NULL,
                    role TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS principals (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    team TEXT NOT NULL,
                    role TEXT NOT NULL,
                    auth_mode TEXT NOT NULL,
                    virtual_key TEXT NOT NULL,
                    virtual_key_masked TEXT NOT NULL,
                    allowed_regions_json TEXT NOT NULL,
                    allowed_models_json TEXT NOT NULL,
                    rpm_limit INTEGER NOT NULL,
                    tpm_limit INTEGER NOT NULL,
                    daily_budget_usd REAL NOT NULL,
                    allowed_ips_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    virtual_key_hash TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS request_ledger (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    principal_email TEXT NOT NULL,
                    team TEXT NOT NULL,
                    client_ip TEXT NOT NULL,
                    geo_location TEXT NOT NULL,
                    client_tool TEXT NOT NULL,
                    auth_mode TEXT NOT NULL,
                    region TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    deployment_name TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    wire_api TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    ttft_ms INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    uncached_input_tokens INTEGER NOT NULL,
                    cache_read_tokens INTEGER NOT NULL,
                    cache_write_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    reasoning_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    cost_usd REAL NOT NULL,
                    baseline_cost_usd REAL NOT NULL,
                    cache_savings_usd REAL NOT NULL,
                    prompt_preview TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rotation_events (
                    id TEXT PRIMARY KEY,
                    resource_id TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    trigger_source TEXT NOT NULL,
                    previous_slot TEXT NOT NULL,
                    new_slot TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gateway_nodes (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    host TEXT NOT NULL,
                    os_family TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    endpoint TEXT NOT NULL,
                    action TEXT NOT NULL,
                    skipped_install INTEGER NOT NULL,
                    responses_api_ready INTEGER NOT NULL DEFAULT 1,
                    detected_version TEXT NOT NULL,
                    synced_models_count INTEGER NOT NULL DEFAULT 0,
                    last_checked_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS alert_rules (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    metric_type TEXT NOT NULL,
                    threshold REAL NOT NULL,
                    window_minutes INTEGER NOT NULL,
                    channels_json TEXT NOT NULL,
                    auto_freeze INTEGER NOT NULL,
                    auto_rotate_keys INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS alert_events (
                    id TEXT PRIMARY KEY,
                    rule_name TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    principal_email TEXT,
                    channels_dispatched_json TEXT NOT NULL,
                    auto_action_taken TEXT NOT NULL,
                    payload_preview_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS platform_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS execution_blueprints (
                    id TEXT PRIMARY KEY,
                    risk_tier TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    transcript TEXT NOT NULL,
                    actor_email TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending_confirmation',
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    executed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS cloud_direct_metrics (
                    bucket_id TEXT PRIMARY KEY,
                    bucket_timestamp TEXT NOT NULL,
                    region TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    deployment_name TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    requests_count INTEGER NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    cache_read_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    estimated_cost_usd REAL NOT NULL,
                    synced_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS gateway_node_credentials (
                    node_id TEXT PRIMARY KEY,
                    admin_key TEXT NOT NULL DEFAULT '',
                    callback_url TEXT NOT NULL DEFAULT '',
                    last_polled_at TEXT,
                    ingested_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS ingested_external_logs (
                    external_uid TEXT PRIMARY KEY,
                    node_id TEXT NOT NULL,
                    ledger_id TEXT NOT NULL,
                    ingested_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cloud_accounts (
                    id TEXT PRIMARY KEY,
                    alias TEXT NOT NULL,
                    cloud_env TEXT NOT NULL DEFAULT 'AzureCloud',
                    auth_type TEXT NOT NULL DEFAULT 'host_az_cli',
                    az_config_dir TEXT NOT NULL DEFAULT '',
                    tenant_id TEXT NOT NULL DEFAULT '',
                    client_id TEXT NOT NULL DEFAULT '',
                    client_secret TEXT NOT NULL DEFAULT '',
                    bearer_token TEXT NOT NULL DEFAULT '',
                    selected_subscriptions_json TEXT NOT NULL DEFAULT '[]',
                    user_principal TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS subscription_registry (
                    subscription_id TEXT PRIMARY KEY,
                    subscription_name TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    account_alias TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT '',
                    cloud_env TEXT NOT NULL DEFAULT 'AzureCloud',
                    synced_at TEXT NOT NULL
                );
                """
            )
            # Seamless schema upgrade for pre-existing local SQLite databases
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(principals)").fetchall()}
            if "virtual_key_hash" not in cols:
                conn.execute("ALTER TABLE principals ADD COLUMN virtual_key_hash TEXT NOT NULL DEFAULT ''")
            # Backfill hashes if any legacy row has an empty hash
            for row in conn.execute("SELECT id, virtual_key, virtual_key_hash FROM principals").fetchall():
                if not row["virtual_key_hash"] and row["virtual_key"] and not row["virtual_key"].startswith("["):
                    conn.execute(
                        "UPDATE principals SET virtual_key_hash = ? WHERE id = ?",
                        (hash_virtual_key(row["virtual_key"]), row["id"]),
                    )

    def _seed_if_empty(self) -> None:
        with self.connect() as conn:
            now = datetime.now(timezone.utc)
            now_iso = now.replace(microsecond=0).isoformat()
            exp_iso = (now + timedelta(minutes=42)).replace(microsecond=0).isoformat()

            # Always ensure complete 4D Token Pricing Matrix is up to date
            conn.executemany(
                "INSERT OR IGNORE INTO model_pricing VALUES (?,?,?,?,?)",
                DEFAULT_MODEL_PRICING,
            )

            # Always ensure Baseline Guardrail Rules exist
            rules_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM alert_rules").fetchone()["cnt"]
            if rules_cnt == 0:
                rules = [
                    ("rule-geo-theft", "跨地域/多 IP 并发盗刷熔断", "multi_ip_anomaly", 3.0, 5, json.dumps(["teams", "sms", "email"]), 1, 0, 1),
                    ("rule-budget-80", "单用户日预算超阈值保护 (80%)", "daily_budget_pct", 80.0, 60, json.dumps(["teams", "email"]), 1, 0, 1),
                    ("rule-tpm-85", "Region 模型 TPM 配额水位预警 (85%)", "tpm_saturation_pct", 85.0, 5, json.dumps(["teams", "email"]), 0, 0, 1),
                    ("rule-401-burst", "连续越权 / 401 暴力探测告警", "auth_failure_burst", 5.0, 5, json.dumps(["teams", "sms"]), 1, 1, 1),
                ]
                conn.executemany("INSERT INTO alert_rules VALUES (?,?,?,?,?,?,?,?,?)", rules)

            # Always ensure default Host Azure CLI connector exists in cloud_accounts
            conn.execute(
                """
                INSERT OR IGNORE INTO cloud_accounts
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    "acct-host-default",
                    "本机默认 Azure CLI 账号 (~/.azure)",
                    "AzureCloud",
                    "host_az_cli",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "[]",
                    "",
                    1,
                    now_iso,
                ),
            )

            # Always ensure default platform settings exist
            default_ws_mode = "demo_sandbox" if self.seed_demo else "azure_live"
            default_settings = [
                (
                    "consent_policy",
                    json.dumps(
                        {
                            "l1_read_only_inventory": True,
                            "l1_azure_monitor_metrics": True,
                            "l2_log_analytics_ingestion": False,
                            "l2_app_insights_prompt_trace": False,
                            "l2_live_benchmark_probes": False,
                            "l2_sms_paid_channel": False,
                            "l3_allow_resource_mutations": False,
                            "estimated_daily_log_gb": 0.5,
                            "confirmed_by": "system_default_safe",
                            "updated_at": now_iso,
                        }
                    ),
                    now_iso,
                ),
                (
                    "connection_settings",
                    json.dumps(
                        {
                            "workspace_mode": default_ws_mode,
                            "auth_method": "az_cli",
                            "tenant_id": "",
                            "client_id": "",
                            "selected_subscriptions": [],
                            "prefer_az_cli_mutations": True,
                            "brain_resource_name": "",
                            "brain_deployment": "gpt-6.2-sol",
                            "realtime_resource_name": "",
                            "realtime_deployment": "gpt-realtime-2.1",
                        }
                    ),
                    now_iso,
                ),
                (
                    "codex_fleet",
                    json.dumps(
                        {
                            "provider_id": "foundry-guard",
                            "provider_name": "Azure Foundry (Guard Managed)",
                            "model": "gpt-5.4",
                            "reasoning_effort": "medium",
                            "base_url": "http://127.0.0.1:8787/v1",
                            "env_key": "AZURE_API_KEY",
                            "wire_api": "responses",
                            "multi_agent": True,
                            "revision": 3,
                        }
                    ),
                    now_iso,
                ),
                (
                    "notification_channels",
                    json.dumps(
                        {
                            "email_to": "secops@contoso.com",
                            "smtp_host": "",
                            "sms_to": "+8613800138000",
                            "sms_webhook_url": "",
                            "teams_webhook_url": "",
                        }
                    ),
                    now_iso,
                ),
                (
                    "voice_copilot",
                    json.dumps(
                        {
                            "brain_deployment": "gpt-6.2-sol",
                            "realtime_deployment": "gpt-realtime-2.1",
                            "transcribe_deployment": "gpt-4o-transcribe",
                            "region": "eastus",
                            "mode": "adaptive_webrtc_and_responses",
                        }
                    ),
                    now_iso,
                ),
            ]
            conn.executemany("INSERT OR IGNORE INTO platform_settings VALUES (?,?,?)", default_settings)

            # Baseline Model Catalog for intelligent disambiguation even before first cloud sync
            catalog_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM foundry_catalog").fetchone()["cnt"]
            if catalog_cnt == 0:
                base_catalog = [
                    ("eastus", "gpt-6.2-sol", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                    ("eastus", "gpt-6.2-astra", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                    ("eastus", "gpt-6-astra", "2026-09-03", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 1000),
                    ("eastus", "gpt-5.6-sol", "2026-07-09", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                    ("eastus", "gpt-5.4", "2026-03-05", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                    ("eastus", "gpt-5.4-mini", "2026-03-17", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                    ("eastus2", "gpt-6.2-sol", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                    ("eastus2", "gpt-6.1-sol", "2026-09-29", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                    ("eastus2", "gpt-5.4-pro", "2026-03-05", "OpenAI", json.dumps(["GlobalStandard"]), 500),
                    ("eastus2", "gpt-5.4", "2026-06-01", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                    ("eastus2", "gpt-5.3-codex", "2026-02-24", "OpenAI", json.dumps(["GlobalStandard"]), 500),
                    ("eastus2", "gpt-realtime-2.1", "2026-07-07", "OpenAI", json.dumps(["GlobalStandard"]), 250),
                    ("eastus2", "DeepSeek-V4-Pro", "2026-04-23", "DeepSeek", json.dumps(["GlobalStandard"]), 1000),
                    ("swedencentral", "gpt-6.2-sol", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard"]), 2000),
                    ("swedencentral", "gpt-5.4", "2026-06-01", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                    ("swedencentral", "gpt-4.1-mini", "2025-11-15", "OpenAI", json.dumps(["GlobalStandard"]), 1200),
                    ("swedencentral", "claude-sonnet-4.5", "2026-02-01", "Anthropic", json.dumps(["GlobalStandard"]), 500),
                    ("westus3", "gpt-5.4", "2026-06-01", "OpenAI", json.dumps(["GlobalStandard"]), 800),
                    ("westus3", "deepseek-r1", "2025-09-01", "DeepSeek", json.dumps(["GlobalStandard"]), 600),
                ]
                conn.executemany("INSERT OR IGNORE INTO foundry_catalog VALUES (?,?,?,?,?,?)", base_catalog)

            # In Azure Live mode (seed_demo=False), NEVER inject fake demo resources or fake ledger rows!
            if not self.seed_demo:
                p_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM principals").fetchone()["cnt"]
                if p_cnt == 0:
                    raw_vk = f"fg-vk-admin-{secrets.token_hex(8)}"
                    masked = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
                    conn.execute(
                        "INSERT INTO principals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            "usr-admin-live",
                            "admin@local.foundry",
                            "Foundry Administrator",
                            "Platform Security",
                            "admin",
                            "entra_rbac",
                            "[sha256-hashed-only]",
                            masked,
                            json.dumps(["eastus", "eastus2", "swedencentral", "westus3"]),
                            json.dumps(["*"]),
                            300,
                            1000000,
                            200.0,
                            json.dumps([]),
                            "active",
                            now_iso,
                            hash_virtual_key(raw_vk),
                        ),
                    )
                return

            existing = conn.execute("SELECT COUNT(*) AS cnt FROM foundry_resources").fetchone()["cnt"]
            if existing > 0:
                return

            sub_id = "7b8f91a2-4c11-4e92-9f0a-8d2e1140a901"

            # 1. Seed Demo Sandbox Azure Foundry Multi-Region Resources
            resources = [
                (
                    "res-eastus2-01",
                    "foundry-eastus2-prod",
                    sub_id,
                    "rg-ai-prod-eastus2",
                    "eastus2",
                    "https://foundry-eastus2-prod.cognitiveservices.azure.com",
                    "AIServices",
                    "entra_rbac",
                    1,
                    1,
                    "kv-foundry-guard-prod",
                    "key1",
                    "9f4a••••••••••••••••••••7c12",
                    "3b8e••••••••••••••••••••0a91",
                    45,
                    exp_iso,
                    14,
                    (now - timedelta(days=3)).replace(microsecond=0).isoformat(),
                    now_iso,
                ),
                (
                    "res-sweden-01",
                    "foundry-sweden-hub",
                    sub_id,
                    "rg-ai-eu-sweden",
                    "swedencentral",
                    "https://foundry-sweden-hub.cognitiveservices.azure.com",
                    "AIServices",
                    "auto_rotation",
                    0,
                    1,
                    "kv-foundry-eu-vault",
                    "key2",
                    "1d7c••••••••••••••••••••88f0",
                    "6e2b••••••••••••••••••••44d9",
                    45,
                    exp_iso,
                    7,
                    (now - timedelta(days=1)).replace(microsecond=0).isoformat(),
                    now_iso,
                ),
                (
                    "res-westus3-01",
                    "foundry-westus3-research",
                    sub_id,
                    "rg-ai-lab-westus3",
                    "westus3",
                    "https://foundry-westus3-research.cognitiveservices.azure.com",
                    "AIServices",
                    "key_vault",
                    0,
                    0,
                    "kv-foundry-lab",
                    "key1",
                    "7a31••••••••••••••••••••2e19",
                    "5c90••••••••••••••••••••1b77",
                    45,
                    exp_iso,
                    30,
                    (now - timedelta(days=12)).replace(microsecond=0).isoformat(),
                    now_iso,
                ),
            ]
            conn.executemany("INSERT INTO foundry_resources VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", resources)

            # 2. Seed Demo Deployments
            deployments = [
                ("dep-01", "res-eastus2-01", "foundry-eastus2-prod", "eastus2", "gpt-5.4", "gpt-5.4", "2026-06-01", "GlobalStandard", 300, 1800, 1, "Succeeded", now_iso),
                ("dep-02", "res-eastus2-01", "foundry-eastus2-prod", "eastus2", "gpt-realtime", "gpt-realtime", "2026-04-01", "GlobalStandard", 100, 600, 0, "Succeeded", now_iso),
                ("dep-03", "res-sweden-01", "foundry-sweden-hub", "swedencentral", "gpt-4.1-mini", "gpt-4.1-mini", "2025-11-15", "GlobalStandard", 400, 2400, 0, "Succeeded", now_iso),
                ("dep-04", "res-sweden-01", "foundry-sweden-hub", "swedencentral", "claude-sonnet-4.5", "claude-sonnet-4.5", "2026-02-01", "GlobalStandard", 200, 1200, 0, "Succeeded", now_iso),
                ("dep-05", "res-westus3-01", "foundry-westus3-research", "westus3", "deepseek-r1", "deepseek-r1", "2025-09-01", "GlobalStandard", 150, 900, 0, "Succeeded", now_iso),
            ]
            conn.executemany("INSERT INTO foundry_deployments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", deployments)

            # 3. Seed Regional Quota Radar
            quotas = [
                ("eastus", "gpt-6.2-sol", "GlobalStandard", 2000, 400),
                ("eastus", "gpt-6.2-astra", "GlobalStandard", 2000, 300),
                ("eastus2", "gpt-6.2-sol", "GlobalStandard", 1500, 200),
                ("eastus2", "gpt-5.4", "GlobalStandard", 400, 300),
                ("eastus2", "gpt-4.1-mini", "GlobalStandard", 1000, 200),
                ("eastus2", "gpt-realtime", "GlobalStandard", 250, 100),
                ("eastus2", "claude-sonnet-4.5", "GlobalStandard", 300, 50),
                ("swedencentral", "gpt-5.4", "GlobalStandard", 800, 150),
                ("swedencentral", "gpt-4.1-mini", "GlobalStandard", 1200, 400),
                ("swedencentral", "gpt-realtime", "GlobalStandard", 300, 0),
                ("swedencentral", "claude-sonnet-4.5", "GlobalStandard", 500, 200),
                ("westus3", "gpt-5.4", "GlobalStandard", 500, 50),
                ("westus3", "deepseek-r1", "GlobalStandard", 450, 150),
                ("japaneast", "gpt-5.4", "GlobalStandard", 600, 0),
                ("japaneast", "gpt-4.1-mini", "GlobalStandard", 1000, 100),
                ("japaneast", "gpt-realtime", "GlobalStandard", 200, 0),
            ]
            conn.executemany("INSERT OR IGNORE INTO regional_quotas VALUES (?,?,?,?,?)", quotas)

            # 4. Seed Fine-Grained Principals with SHA-256 Hashes (Zero plaintext stored in DB!)
            def mk_vk(tag: str) -> tuple[str, str, str]:
                raw = f"fg-vk-{tag}-{secrets.token_hex(8)}"
                return raw, f"{raw[:10]}••••••••{raw[-4:]}", hash_virtual_key(raw)

            _, m1, h1 = mk_vk("alice")
            _, m2, h2 = mk_vk("bob")
            _, m3, h3 = mk_vk("svc")
            principals = [
                (
                    "usr-alice",
                    "alice@contoso.com",
                    "Alice Chen",
                    "Core AI Platform",
                    "staff-engineer",
                    "entra_rbac",
                    "[sha256-hashed-only]",
                    m1,
                    json.dumps(["eastus", "eastus2", "swedencentral"]),
                    json.dumps(["gpt-5.4", "gpt-6.2-sol", "claude-sonnet-4.5", "gpt-4.1-mini"]),
                    120,
                    250000,
                    50.0,
                    json.dumps([]),
                    "active",
                    now_iso,
                    h1,
                ),
                (
                    "usr-bob",
                    "bob@contoso.com",
                    "Bob Wang",
                    "Frontend Copilot",
                    "developer",
                    "key_vault",
                    "[sha256-hashed-only]",
                    m2,
                    json.dumps(["swedencentral", "eastus2"]),
                    json.dumps(["gpt-4.1-mini", "gpt-5.4"]),
                    60,
                    100000,
                    15.0,
                    json.dumps([]),
                    "active",
                    now_iso,
                    h2,
                ),
                (
                    "usr-svc-batch",
                    "rag-worker@contoso.com",
                    "RAG Ingestion Pipeline",
                    "Data Engineering",
                    "service-principal",
                    "auto_rotation",
                    "[sha256-hashed-only]",
                    m3,
                    json.dumps(["eastus2", "westus3"]),
                    json.dumps(["gpt-4.1-mini", "deepseek-r1"]),
                    300,
                    400000,
                    80.0,
                    json.dumps([]),
                    "active",
                    now_iso,
                    h3,
                ),
            ]
            conn.executemany("INSERT INTO principals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", principals)

            # 5. Seed Realistic 5W1H + 4D Cache Token Ledger Entries
            sample_calls = [
                ("alice@contoso.com", "Core AI Platform", "103.21.244.18", "Singapore · SG", "codex-cli", "entra_rbac", "eastus2", "foundry-eastus2-prod", "gpt-5.4", "gpt-5.4", "responses", 200, 285, 1140, 4200, 38000, 0, 1450, 620, "Codex multi-file refactor session", 2),
                ("alice@contoso.com", "Core AI Platform", "103.21.244.18", "Singapore · SG", "codex-cli", "entra_rbac", "swedencentral", "foundry-sweden-hub", "claude-sonnet-4.5", "claude-sonnet-4.5", "responses", 200, 340, 1620, 1800, 24000, 6500, 980, 0, "Architecture security audit", 6),
                ("bob@contoso.com", "Frontend Copilot", "52.184.91.12", "Tokyo · JP", "codex-cli", "key_vault", "swedencentral", "foundry-sweden-hub", "gpt-4.1-mini", "gpt-4.1-mini", "responses", 200, 145, 590, 2600, 19500, 0, 720, 0, "UI component Tailwind generation", 11),
                ("rag-worker@contoso.com", "Data Engineering", "20.112.52.89", "East US 2 · US", "python-httpx", "auto_rotation", "westus3", "foundry-westus3-research", "deepseek-r1", "deepseek-r1", "chat", 200, 410, 2190, 8500, 31000, 0, 2100, 1300, "Contract clause extraction batch", 18),
                ("alice@contoso.com", "Core AI Platform", "103.21.244.18", "Singapore · SG", "codex-cli", "entra_rbac", "eastus2", "foundry-eastus2-prod", "gpt-5.4", "gpt-5.4", "responses", 200, 260, 1080, 3100, 52000, 0, 1120, 480, "Test suite verification loop", 25),
            ]
            rate_map = {r[0]: r[1:] for r in DEFAULT_MODEL_PRICING}
            for idx, c in enumerate(sample_calls, start=1):
                email, team, ip, geo, tool, auth_m, reg, res_n, dep_n, mod_n, w_api, code, ttft, lat, u_in, c_read, c_write, out_t, reas_t, prev, mins_ago = c
                in_r, cr_r, cw_r, out_r = rate_map[mod_n]
                cost = (u_in * in_r + c_read * cr_r + c_write * cw_r + out_t * out_r) / 1_000_000.0
                baseline = ((u_in + c_read + c_write) * in_r + out_t * out_r) / 1_000_000.0
                saved = max(0.0, baseline - cost)
                ts = (now - timedelta(minutes=mins_ago)).replace(microsecond=0).isoformat()
                conn.execute(
                    "INSERT INTO request_ledger VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"req-seed-{idx:03d}",
                        ts,
                        email,
                        team,
                        ip,
                        geo,
                        tool,
                        auth_m,
                        reg,
                        res_n,
                        dep_n,
                        mod_n,
                        w_api,
                        code,
                        ttft,
                        lat,
                        u_in,
                        c_read,
                        c_write,
                        out_t,
                        reas_t,
                        u_in + c_read + c_write + out_t,
                        round(cost, 6),
                        round(baseline, 6),
                        round(saved, 6),
                        prev,
                    ),
                )

    def find_principal_by_virtual_key(self, raw_vk: str) -> dict[str, Any] | None:
        if not raw_vk:
            return None
        candidate_hash = hash_virtual_key(raw_vk)
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM principals").fetchall()
            for r in rows:
                stored_hash = r["virtual_key_hash"] or ""
                if stored_hash and hmac.compare_digest(stored_hash, candidate_hash):
                    return dict(r)
        return None

    def rotate_principal_virtual_key(self, principal_id: str) -> dict[str, str]:
        with self.connect() as conn:
            row = conn.execute("SELECT id, email FROM principals WHERE id = ?", (principal_id,)).fetchone()
            if not row:
                raise KeyError(f"Principal {principal_id} not found")
            tag = row["email"].split("@")[0][:8]
            raw_vk = f"fg-vk-{tag}-{secrets.token_hex(8)}"
            masked = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
            vk_hash = hash_virtual_key(raw_vk)
            conn.execute(
                "UPDATE principals SET virtual_key = '[sha256-hashed-only]', virtual_key_masked = ?, virtual_key_hash = ? WHERE id = ?",
                (masked, vk_hash, principal_id),
            )
            return {"id": principal_id, "email": row["email"], "one_time_virtual_key": raw_vk, "virtual_key_masked": masked}

    def get_setting(self, key: str, default: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM platform_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default or {}
            return json.loads(row["value_json"])

    def set_setting(self, key: str, value: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO platform_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), utc_now_iso()),
            )
        return value
