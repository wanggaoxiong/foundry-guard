from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .crypto_and_redaction import ENC_PREFIX, EnvelopeCipher


_LOG = logging.getLogger("foundry_guard.database")

# Monotonic on-disk schema version stamped into `PRAGMA user_version` after additive migrations run.
# Bump whenever a new additive migration is appended to `_init_schema` (never lower it).
#   1 = v6.6 go-live: request_ledger.{requested_model, rate_source, usage_source, is_probe} + principal VK hash indexes
#   2 = two-tier cache writes: model_pricing.{cache_write_long_per_1m, long_context_output_multiplier},
#       request_ledger.cache_write_long_tokens, cloud_direct_metrics.{cache_write_tokens, cache_write_long_tokens}
SCHEMA_VERSION: int = 2


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def hash_virtual_key(raw_vk: str) -> str:
    return hashlib.sha256(raw_vk.encode("utf-8")).hexdigest()


UNMAPPED_GATEWAY_TEAM = "External / Unmapped (gateway)"
UNVERIFIED_IDENTITY_PREFIX = "unverified:"


def unverified_gateway_identity(raw: str, fallback: str = "anonymous") -> str:
    """
    Labels a client-supplied (spoofable) gateway identity so it can NEVER collide with a real principal's
    `principal_email` (budgets, freeze rules, personal dashboards all key on the exact email).
    """
    clean = re.sub(r"[\x00-\x1f\x7f]", "", str(raw or "")).strip() or fallback
    clean = clean[:120]
    # Never let a spoofed identity masquerade as an internal gateway bridge hop (`*@gateway-bridge.local`)
    if clean.lower().endswith("@gateway-bridge.local"):
        clean = clean[: -len("@gateway-bridge.local")] + "@gateway-bridge.invalid"
    return f"{UNVERIFIED_IDENTITY_PREFIX}{clean}"


SENSITIVE_SETTINGS_FIELDS: dict[str, tuple[str, ...]] = {
    "connection_settings": ("client_secret", "bearer_token"),
    "notification_channels": ("sms_webhook_url", "teams_webhook_url", "smtp_password"),
    "github_copilot_settings": ("github_token",),
    "onboarding_hmac_secret": ("secret",),
    "sentinel_canary_secret": ("secret",),
    "appliance_kit_hmac_secret": ("secret",),
    "copilot_sync_hmac_secret": ("secret",),
}

DEFAULT_MODEL_PRICING = [
    ("gpt-6.2-terra", 3.20, 0.32, 3.20, 12.80, 272000, 2.0),
    ("gpt-6.2-sol", 3.00, 0.30, 3.00, 12.00, 272000, 2.0),
    ("gpt-6.2-astra", 2.80, 0.28, 2.80, 11.20, 272000, 2.0),
    ("gpt-6.1-terra", 2.90, 0.29, 2.90, 11.60, 272000, 2.0),
    ("gpt-6.1-sol", 2.60, 0.26, 2.60, 10.40, 272000, 2.0),
    ("gpt-6.1-luna", 2.40, 0.24, 2.40, 9.60, 272000, 2.0),
    ("gpt-6-astra", 2.50, 0.25, 2.50, 10.00, 272000, 2.0),
    ("gpt-5.6-sol", 2.50, 0.25, 2.50, 10.00, 272000, 2.0),
    ("gpt-5.4-pro", 5.00, 0.50, 5.00, 20.00, 272000, 2.0),
    ("gpt-5.4", 2.50, 0.25, 2.50, 10.00, 272000, 2.0),
    ("gpt-5.4-mini", 0.35, 0.035, 0.35, 1.40, 0, 1.0),
    ("gpt-5.3-codex", 2.00, 0.20, 2.00, 8.00, 272000, 2.0),
    ("gpt-5.3-chat", 1.80, 0.18, 1.80, 7.20, 0, 1.0),
    ("gpt-realtime-2.1", 4.00, 0.40, 4.00, 16.00, 0, 1.0),
    ("gpt-realtime", 4.00, 0.40, 4.00, 16.00, 0, 1.0),
    ("gpt-4.1-mini", 0.40, 0.04, 0.40, 1.60, 0, 1.0),
    ("claude-sonnet-4.5", 3.00, 0.30, 3.75, 15.00, 200000, 2.0),
    ("DeepSeek-V4-Pro", 0.65, 0.14, 0.65, 2.40, 0, 1.0),
    ("deepseek-r1", 0.55, 0.14, 0.55, 2.19, 0, 1.0),
    ("text-embedding-3-small", 0.02, 0.02, 0.02, 0.00, 0, 1.0),
    ("gpt-image-2.5-flare", 5.00, 0.50, 5.00, 15.00, 0, 1.0),
    ("gpt-image-2.5-sunburst", 5.00, 0.50, 5.00, 15.00, 0, 1.0),
    ("gpt-image-2", 4.00, 0.40, 4.00, 12.00, 0, 1.0),
    ("gpt-image-1.5", 3.50, 0.35, 3.50, 10.00, 0, 1.0),
    # Anthropic list prices (Anthropic pricing docs): write = 5-minute tier; 1-hour tier in DEFAULT_MODEL_PRICING_EXTRA
    ("claude-opus-5-5", 4.00, 0.20, 5.00, 20.00, 0, 1.0),
    ("claude-opus-5-6", 4.00, 0.20, 5.00, 20.00, 0, 1.0),
    ("claude-opus-5-5-fast", 8.00, 0.40, 10.00, 40.00, 0, 1.0),
    # list price — verify against Azure Retail Prices (OpenAI API list price; write = 30-minute default-TTL tier)
    ("gpt-6.3-astra", 8.00, 0.40, 10.00, 40.00, 272000, 2.0),
]

# Per-model fields added in SCHEMA_VERSION 2 (kept out of the tuple above so its arity stays stable):
#   cache_write_long_per_1m        = LONG-tier cache write rate (Anthropic 1-hour / Azure OpenAI 12-hour); 0 = bill at short rate
#   long_context_output_multiplier = output multiplier above context_cliff_tokens; 0 = derive from long_context_multiplier
DEFAULT_MODEL_PRICING_EXTRA: dict[str, dict[str, float]] = {
    "claude-opus-5-5": {"cache_write_long_per_1m": 8.00},
    "claude-opus-5-6": {"cache_write_long_per_1m": 8.00},
    "claude-opus-5-5-fast": {"cache_write_long_per_1m": 16.00},
    # list price — verify against Azure Retail Prices
    "gpt-6.3-astra": {"cache_write_long_per_1m": 20.00, "long_context_output_multiplier": 1.5},
}

# OpenAI GPT-5.6+ / GPT-6.x: 12-hour extended-TTL cache write is billed at 2.5x the input rate.
LONG_CACHE_WRITE_INPUT_RATIO_GPT56_PLUS: float = 2.5


def is_gpt56_plus_family(model_name: str) -> bool:
    """True for gpt-5.6* and gpt-6* model names (families whose 12h cache write defaults to 2.5x input)."""
    low = str(model_name or "").strip().lower()
    return low.startswith("gpt-5.6") or low.startswith("gpt-6")


class Database:
    """
    Crash-Durable SQLite WAL+FULL Persistence Engine:
      - PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=15000
      - 100% Explicit-Column INSERTs & Rollback-Safe Additive Migrations
      - Authenticated Envelope Encryption at rest (zero plaintext secrets in SQLite)
      - 24h Dual-Slot Grace Window for Virtual Key Rotation
      - Built-in 4-Layer Telemetry & Meta-Cost Ledgers
    """

    def __init__(self, db_path: str | None = None, seed_demo: bool | None = None) -> None:
        resolved = db_path or os.environ.get("FG_DB_PATH", str(Path.cwd() / ".foundry-guard-data" / "foundry_guard.db"))
        self.db_path = resolved
        if seed_demo is None:
            self.seed_demo = os.environ.get("FG_AZURE_MODE", "auto") == "twin" or resolved.endswith("_demo.db")
        else:
            self.seed_demo = seed_demo

        key_dir: Path | None = None
        if resolved != ":memory:":
            parent = Path(resolved).parent
            parent.mkdir(parents=True, exist_ok=True)
            key_dir = parent
        self.cipher = EnvelopeCipher(key_dir=key_dir)
        self._lock = threading.RLock()
        self._tls = threading.local()
        self._init_schema()
        self._enforce_file_permissions()
        self._seed_if_empty()

    def _enforce_file_permissions(self) -> None:
        if self.db_path == ":memory:":
            return
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.exists():
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass

    def encrypt_secret(self, raw: str) -> str:
        return self.cipher.encrypt(raw)

    def decrypt_secret(self, stored: str) -> str:
        return self.cipher.decrypt(stored)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._tls, "conn", None)
        if active is not None:
            yield active
            return
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=FULL;")
            conn.execute("PRAGMA busy_timeout=15000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA wal_autocheckpoint=1000;")
            self._tls.conn = conn
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                self._tls.conn = None
                conn.close()

    def checkpoint_and_optimize(self) -> None:
        if self.db_path == ":memory:":
            return
        try:
            with self.connect() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.execute("PRAGMA optimize;")
            self._enforce_file_permissions()
        except Exception:
            pass

    def online_backup(self, dest_path: str | Path) -> str:
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src_conn = sqlite3.connect(self.db_path, timeout=15.0)
            dst_conn = sqlite3.connect(str(dest), timeout=15.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
        try:
            os.chmod(dest, 0o600)
            if self.db_path != ":memory:":
                master_src = Path(self.db_path).parent / ".master.key"
                if master_src.is_file():
                    master_dst = dest.with_name(f"{dest.name}.master.key")
                    master_dst.write_bytes(master_src.read_bytes())
                    os.chmod(master_dst, 0o600)
        except OSError:
            pass
        return str(dest)

    def prune_retention(self, retention_days: int = 90) -> dict[str, int]:
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max(7, retention_days))).replace(microsecond=0).isoformat()
        now_iso = utc_now_iso()
        with self.connect() as conn:
            c1 = conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now_iso,)).rowcount
            c2 = conn.execute("DELETE FROM request_ledger WHERE timestamp < ?", (cutoff_iso,)).rowcount
            c3 = conn.execute("DELETE FROM cloud_direct_metrics WHERE bucket_timestamp < ?", (cutoff_iso,)).rowcount
            c4 = conn.execute("DELETE FROM ingested_external_logs WHERE ingested_at < ?", (cutoff_iso,)).rowcount
            c5 = conn.execute("DELETE FROM telemetry_system_logs WHERE created_at < ?", (cutoff_iso,)).rowcount
        return {
            "expired_sessions": c1,
            "pruned_ledger": c2,
            "pruned_direct_metrics": c3,
            "pruned_external_dedup": c4,
            "pruned_system_logs": c5,
        }

    def get_effective_allowed_subscription_ids(self) -> set[str] | None:
        """
        Returns None when subscription checkboxes have never been explicitly restricted (Day-0 / Demo default);
        otherwise returns the exact set of checked subscription IDs across enabled cloud accounts (can be empty set()).
        """
        conn_cfg = self.get_setting("connection_settings") or {}
        with self.connect() as conn:
            accts = [dict(r) for r in conn.execute("SELECT * FROM cloud_accounts").fetchall()]
            regs = [dict(r) for r in conn.execute("SELECT subscription_id, account_id FROM subscription_registry").fetchall()]

        host_explicit = bool(conn_cfg.get("subscriptions_explicitly_configured")) or bool(conn_cfg.get("selected_subscriptions"))
        acct_explicit = any(
            int(a.get("enabled", 1)) == 0
            or (
                a["id"] != "acct-host-default"
                and (int(a.get("subscriptions_configured") or 0) == 1 or bool(json.loads(a.get("selected_subscriptions_json") or "[]")))
            )
            for a in accts
        )
        if not host_explicit and not acct_explicit:
            return None

        subs_by_acct: dict[str, list[str]] = {}
        for r in regs:
            subs_by_acct.setdefault(str(r["account_id"]), []).append(str(r["subscription_id"]))

        allowed: set[str] = set()
        for a in accts:
            if int(a.get("enabled", 1)) == 0:
                continue
            aid = str(a["id"])
            if aid == "acct-host-default":
                host_sel = [str(x) for x in (conn_cfg.get("selected_subscriptions") or []) if str(x).strip()]
                if host_explicit:
                    allowed.update(host_sel)
                else:
                    allowed.update(subs_by_acct.get(aid, []))
            else:
                acct_sel = [str(x) for x in json.loads(a.get("selected_subscriptions_json") or "[]") if str(x).strip()]
                if int(a.get("subscriptions_configured") or 0) == 1 or acct_sel:
                    allowed.update(acct_sel)
                else:
                    allowed.update(subs_by_acct.get(aid, []))
        return allowed

    def prune_unselected_subscription_assets(self, keep_sub_ids: set[str]) -> int:
        """Removes cached Foundry resources/deployments/projects/quotas belonging to unchecked subscriptions (non-destructive to request_ledger)."""
        with self.connect() as conn:
            all_res_subs = {
                str(r["subscription_id"])
                for r in conn.execute("SELECT DISTINCT subscription_id FROM foundry_resources").fetchall()
            } | {
                str(r["subscription_id"])
                for r in conn.execute("SELECT DISTINCT subscription_id FROM subscription_regional_quotas").fetchall()
            }
            drop_subs = sorted(s for s in all_res_subs if s and s not in keep_sub_ids)
            if not drop_subs:
                return 0
            ph = ",".join("?" for _ in drop_subs)
            res_names = [
                str(r["name"])
                for r in conn.execute(f"SELECT name FROM foundry_resources WHERE subscription_id IN ({ph})", drop_subs).fetchall()
            ]
            if res_names:
                r_ph = ",".join("?" for _ in res_names)
                conn.execute(f"DELETE FROM foundry_deployments WHERE resource_name IN ({r_ph})", res_names)
            conn.execute(f"DELETE FROM foundry_projects WHERE subscription_id IN ({ph})", drop_subs)
            conn.execute(f"DELETE FROM foundry_resources WHERE subscription_id IN ({ph})", drop_subs)
            conn.execute(f"DELETE FROM subscription_regional_quotas WHERE subscription_id IN ({ph})", drop_subs)
            has_sub_q = conn.execute("SELECT COUNT(*) AS cnt FROM subscription_regional_quotas").fetchone()["cnt"]
            conn.execute("DELETE FROM regional_quotas")
            if has_sub_q > 0:
                conn.execute(
                    """
                    INSERT INTO regional_quotas (region, model_family, sku, total_tpm_k, used_tpm_k)
                    SELECT region, model_family, sku, SUM(total_tpm_k), SUM(used_tpm_k)
                    FROM subscription_regional_quotas
                    GROUP BY region, model_family, sku
                    """
                )
            return len(res_names)

    def _init_schema(self) -> None:
        with self.connect() as conn:
            try:
                opened_user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            except Exception:
                opened_user_version = 0
            self._opened_user_version = opened_user_version
            if opened_user_version > SCHEMA_VERSION:
                _LOG.warning(
                    "Foundry Guard database %s has schema user_version=%s which is NEWER than this code (SCHEMA_VERSION=%s). "
                    "Running in compatibility mode; do not downgrade migrations.",
                    self.db_path,
                    opened_user_version,
                    SCHEMA_VERSION,
                )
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

                CREATE TABLE IF NOT EXISTS subscription_regional_quotas (
                    subscription_id TEXT NOT NULL,
                    region TEXT NOT NULL,
                    model_family TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    total_tpm_k INTEGER NOT NULL,
                    used_tpm_k INTEGER NOT NULL,
                    PRIMARY KEY (subscription_id, region, model_family, sku)
                );

                CREATE TABLE IF NOT EXISTS model_pricing (
                    model_name TEXT PRIMARY KEY,
                    input_per_1m REAL NOT NULL,
                    cache_read_per_1m REAL NOT NULL,
                    cache_write_per_1m REAL NOT NULL,
                    output_per_1m REAL NOT NULL,
                    context_cliff_tokens INTEGER NOT NULL DEFAULT 0,
                    long_context_multiplier REAL NOT NULL DEFAULT 1.0,
                    cache_write_long_per_1m REAL NOT NULL DEFAULT 0,
                    long_context_output_multiplier REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS cloud_direct_bucket_tiers (
                    bucket_id TEXT PRIMARY KEY,
                    service_tier TEXT NOT NULL DEFAULT 'default',
                    max_prompt_tokens INTEGER NOT NULL DEFAULT 0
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
                    allowed_resources_json TEXT NOT NULL DEFAULT '["*"]',
                    rpm_limit INTEGER NOT NULL,
                    tpm_limit INTEGER NOT NULL,
                    daily_budget_usd REAL NOT NULL,
                    allowed_ips_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    virtual_key_hash TEXT NOT NULL DEFAULT '',
                    prev_virtual_key_hash TEXT NOT NULL DEFAULT '',
                    prev_key_expires_at TEXT NOT NULL DEFAULT '',
                    monthly_budget_usd REAL NOT NULL DEFAULT 500.0,
                    budget_exceeded_until TEXT NOT NULL DEFAULT '',
                    is_system_bridge INTEGER NOT NULL DEFAULT 0,
                    owner_node_id TEXT NOT NULL DEFAULT '',
                    target_channel TEXT NOT NULL DEFAULT 'builtin',
                    bound_gateway_node_id TEXT NOT NULL DEFAULT '',
                    gateway_token_id TEXT NOT NULL DEFAULT '',
                    gateway_key_masked TEXT NOT NULL DEFAULT ''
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
                    prompt_preview TEXT NOT NULL,
                    service_tier TEXT NOT NULL DEFAULT 'default'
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

                CREATE TABLE IF NOT EXISTS auth_migration_runs (
                    id TEXT PRIMARY KEY,
                    resource_id TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    from_mode TEXT NOT NULL,
                    to_mode TEXT NOT NULL,
                    execution_mode TEXT NOT NULL,
                    probe_model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    rolled_back INTEGER NOT NULL DEFAULT 0,
                    pre_probe_json TEXT NOT NULL,
                    post_probe_json TEXT NOT NULL,
                    rollback_probe_json TEXT NOT NULL DEFAULT '{}',
                    steps_json TEXT NOT NULL,
                    remediation_cli TEXT NOT NULL DEFAULT '',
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
                    last_checked_at TEXT NOT NULL,
                    upstream_mode TEXT NOT NULL DEFAULT 'fg_bridge',
                    upstream_resource_name TEXT NOT NULL DEFAULT '',
                    upstream_resources_json TEXT NOT NULL DEFAULT '[]',
                    upstream_region TEXT NOT NULL DEFAULT '',
                    fg_bridge_url TEXT NOT NULL DEFAULT '',
                    bind_host TEXT NOT NULL DEFAULT '127.0.0.1',
                    archived_at TEXT NOT NULL DEFAULT ''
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
                    created_at TEXT NOT NULL,
                    opened_at TEXT NOT NULL DEFAULT '',
                    acted_at TEXT NOT NULL DEFAULT '',
                    acknowledged_by TEXT NOT NULL DEFAULT '',
                    archived_at TEXT NOT NULL DEFAULT ''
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
                    synced_at TEXT NOT NULL,
                    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_write_long_tokens INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS gateway_node_credentials (
                    node_id TEXT PRIMARY KEY,
                    admin_key TEXT NOT NULL DEFAULT '',
                    callback_url TEXT NOT NULL DEFAULT '',
                    last_polled_at TEXT,
                    ingested_count INTEGER NOT NULL DEFAULT 0,
                    client_key_enc TEXT NOT NULL DEFAULT '',
                    client_key_masked TEXT NOT NULL DEFAULT '',
                    keys_rotated_at TEXT NOT NULL DEFAULT ''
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
                    subscriptions_configured INTEGER NOT NULL DEFAULT 0,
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

                CREATE TABLE IF NOT EXISTS benchmark_runs (
                    id TEXT PRIMARY KEY,
                    scenario TEXT NOT NULL,
                    probe_mode TEXT NOT NULL,
                    results_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                -- 4-Layer Production Telemetry Ledgers
                CREATE TABLE IF NOT EXISTS telemetry_business_events (
                    id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL DEFAULT '',
                    stage_mode TEXT NOT NULL DEFAULT 'stage_2_guardrail',
                    actor_role TEXT NOT NULL DEFAULT 'admin',
                    actor_id TEXT NOT NULL DEFAULT 'admin@local.foundry',
                    event_name TEXT NOT NULL,
                    entity_id TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telemetry_ops_reach (
                    id TEXT PRIMARY KEY,
                    alert_id TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL,
                    template_key TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    opened_at TEXT NOT NULL DEFAULT '',
                    acted_at TEXT NOT NULL DEFAULT '',
                    saved_seconds_est INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS telemetry_system_logs (
                    id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    method TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    engine_tier TEXT NOT NULL DEFAULT 'control_plane',
                    error_code TEXT NOT NULL DEFAULT '',
                    git_sha TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finops_meta_cost_ledger (
                    id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL DEFAULT '',
                    feature_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model_or_sku TEXT NOT NULL,
                    usage_qty REAL NOT NULL,
                    unit_type TEXT NOT NULL,
                    estimated_cost_usd REAL NOT NULL,
                    is_revenue_backed INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS onboarding_links (
                    id TEXT PRIMARY KEY,
                    token_hash TEXT NOT NULL UNIQUE,
                    token_masked TEXT NOT NULL,
                    email TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    team TEXT NOT NULL,
                    policy_template_id TEXT NOT NULL DEFAULT 'tpl-senior-eng',
                    allowed_models_json TEXT NOT NULL DEFAULT '["*"]',
                    allowed_resources_json TEXT NOT NULL DEFAULT '["*"]',
                    daily_budget_usd REAL NOT NULL DEFAULT 10.0,
                    harnesses_json TEXT NOT NULL DEFAULT '["codex-cli","claude-code","opencode"]',
                    max_uses INTEGER NOT NULL DEFAULT 3,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    expires_at TEXT NOT NULL,
                    redeemed_principal_id TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT 'admin',
                    created_at TEXT NOT NULL,
                    revoked_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS onboarding_redeem_codes (
                    code_hash TEXT PRIMARY KEY,
                    link_id TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    harnesses_json TEXT NOT NULL DEFAULT '[]',
                    enc_virtual_key TEXT NOT NULL DEFAULT '',
                    device_fp TEXT NOT NULL DEFAULT '',
                    lease_count INTEGER NOT NULL DEFAULT 0,
                    committed_at TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS me_sessions (
                    session_hash TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS principal_devices (
                    device_id TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    device_fp TEXT NOT NULL,
                    hostname TEXT NOT NULL DEFAULT '',
                    os_family TEXT NOT NULL DEFAULT '',
                    harnesses_installed_json TEXT NOT NULL DEFAULT '[]',
                    config_revision INTEGER NOT NULL DEFAULT 1,
                    posture_json TEXT NOT NULL DEFAULT '{}',
                    active_codex_mode TEXT NOT NULL DEFAULT 'unknown',
                    active_codex_provider TEXT NOT NULL DEFAULT '',
                    snapshots_json TEXT NOT NULL DEFAULT '[]',
                    agent_heartbeat_at TEXT NOT NULL DEFAULT '',
                    last_seen_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active'
                );

                CREATE TABLE IF NOT EXISTS device_commands (
                    id TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_snapshot_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    requested_by TEXT NOT NULL DEFAULT 'admin',
                    result_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS team_quotas (
                    team TEXT PRIMARY KEY,
                    monthly_budget_usd REAL NOT NULL DEFAULT 2000.0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS burst_grants (
                    id TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    email TEXT NOT NULL,
                    team TEXT NOT NULL,
                    requested_usd REAL NOT NULL,
                    duration_hours INTEGER NOT NULL DEFAULT 24,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    reviewed_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS sentinel_security_events (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    source_ip TEXT NOT NULL,
                    principal_email TEXT NOT NULL DEFAULT '',
                    endpoint TEXT NOT NULL,
                    user_agent TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL,
                    ai_verdict_json TEXT NOT NULL DEFAULT '{}',
                    countermeasure TEXT NOT NULL DEFAULT 'observed',
                    status TEXT NOT NULL DEFAULT 'open'
                );

                CREATE TABLE IF NOT EXISTS sentinel_countermeasures (
                    target_key TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_value TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    hits_trapped INTEGER NOT NULL DEFAULT 0,
                    tokens_saved_est INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL DEFAULT ''
                );

                -- Composite Secondary Indexes for Sub-Millisecond Lookups
                CREATE INDEX IF NOT EXISTS idx_ledger_ts ON request_ledger(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_ledger_principal_ts ON request_ledger(principal_email, timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_direct_res_ts ON cloud_direct_metrics(resource_name, bucket_timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_ext_logs_ingested ON ingested_external_logs(ingested_at);
                CREATE INDEX IF NOT EXISTS idx_alerts_created ON alert_events(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_sentinel_events_ts ON sentinel_security_events(timestamp DESC);
                """
            )

            # Rollback-Safe Additive Column Migrations for pre-v4.0 & v6.0 SQLite databases
            p_cols = {r["name"] for r in conn.execute("PRAGMA table_info(principals)").fetchall()}
            for col_name, col_def in [
                ("virtual_key_hash", "TEXT NOT NULL DEFAULT ''"),
                ("prev_virtual_key_hash", "TEXT NOT NULL DEFAULT ''"),
                ("prev_key_expires_at", "TEXT NOT NULL DEFAULT ''"),
                ("monthly_budget_usd", "REAL NOT NULL DEFAULT 500.0"),
                ("budget_exceeded_until", "TEXT NOT NULL DEFAULT ''"),
                ("allowed_resources_json", "TEXT NOT NULL DEFAULT '[\"*\"]'"),
                ("is_system_bridge", "INTEGER NOT NULL DEFAULT 0"),
                ("owner_node_id", "TEXT NOT NULL DEFAULT ''"),
                ("target_channel", "TEXT NOT NULL DEFAULT 'builtin'"),
                ("bound_gateway_node_id", "TEXT NOT NULL DEFAULT ''"),
                ("gateway_token_id", "TEXT NOT NULL DEFAULT ''"),
                ("gateway_key_masked", "TEXT NOT NULL DEFAULT ''"),
                ("policy_template_id", "TEXT NOT NULL DEFAULT 'tpl-senior-eng'"),
                ("subject_type", "TEXT NOT NULL DEFAULT 'employee'"),
                ("expires_at", "TEXT NOT NULL DEFAULT ''"),
                ("max_context_tokens", "INTEGER NOT NULL DEFAULT 0"),
                ("max_devices", "INTEGER NOT NULL DEFAULT 3"),
                ("economy_fallback_model", "TEXT NOT NULL DEFAULT ''"),
                ("onboarding_state", "TEXT NOT NULL DEFAULT 'active'"),
                ("policy_revision", "INTEGER NOT NULL DEFAULT 1"),
                ("offboarded_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in p_cols:
                    conn.execute(f"ALTER TABLE principals ADD COLUMN {col_name} {col_def}")
            conn.execute(
                "UPDATE principals SET is_system_bridge = 1 WHERE email LIKE '%@gateway-bridge.local' AND is_system_bridge = 0"
            )

            ol_cols = {r["name"] for r in conn.execute("PRAGMA table_info(onboarding_links)").fetchall()}
            if "policy_template_id" not in ol_cols:
                conn.execute("ALTER TABLE onboarding_links ADD COLUMN policy_template_id TEXT NOT NULL DEFAULT 'tpl-senior-eng'")

            orc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(onboarding_redeem_codes)").fetchall()}
            for col_name, col_def in [
                ("device_fp", "TEXT NOT NULL DEFAULT ''"),
                ("lease_count", "INTEGER NOT NULL DEFAULT 0"),
                ("committed_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in orc_cols:
                    conn.execute(f"ALTER TABLE onboarding_redeem_codes ADD COLUMN {col_name} {col_def}")

            pd_cols = {r["name"] for r in conn.execute("PRAGMA table_info(principal_devices)").fetchall()}
            for col_name, col_def in [
                ("active_codex_mode", "TEXT NOT NULL DEFAULT 'unknown'"),
                ("active_codex_provider", "TEXT NOT NULL DEFAULT ''"),
                ("snapshots_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("agent_heartbeat_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in pd_cols:
                    conn.execute(f"ALTER TABLE principal_devices ADD COLUMN {col_name} {col_def}")

            gnc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(gateway_node_credentials)").fetchall()}
            for col_name, col_def in [
                ("client_key_enc", "TEXT NOT NULL DEFAULT ''"),
                ("client_key_masked", "TEXT NOT NULL DEFAULT ''"),
                ("keys_rotated_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in gnc_cols:
                    conn.execute(f"ALTER TABLE gateway_node_credentials ADD COLUMN {col_name} {col_def}")

            g_cols = {r["name"] for r in conn.execute("PRAGMA table_info(gateway_nodes)").fetchall()}
            for col_name, col_def in [
                ("upstream_mode", "TEXT NOT NULL DEFAULT 'fg_bridge'"),
                ("upstream_resource_name", "TEXT NOT NULL DEFAULT ''"),
                ("upstream_resources_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("upstream_region", "TEXT NOT NULL DEFAULT ''"),
                ("fg_bridge_url", "TEXT NOT NULL DEFAULT ''"),
                ("bind_host", "TEXT NOT NULL DEFAULT '127.0.0.1'"),
                ("archived_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in g_cols:
                    conn.execute(f"ALTER TABLE gateway_nodes ADD COLUMN {col_name} {col_def}")

            ca_cols = {r["name"] for r in conn.execute("PRAGMA table_info(cloud_accounts)").fetchall()}
            if "subscriptions_configured" not in ca_cols:
                conn.execute("ALTER TABLE cloud_accounts ADD COLUMN subscriptions_configured INTEGER NOT NULL DEFAULT 0")

            a_cols = {r["name"] for r in conn.execute("PRAGMA table_info(alert_events)").fetchall()}
            for col_name, col_def in [
                ("opened_at", "TEXT NOT NULL DEFAULT ''"),
                ("acted_at", "TEXT NOT NULL DEFAULT ''"),
                ("acknowledged_by", "TEXT NOT NULL DEFAULT ''"),
                ("archived_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if col_name not in a_cols:
                    conn.execute(f"ALTER TABLE alert_events ADD COLUMN {col_name} {col_def}")
            # Migrate previously acknowledged alerts in pre-v4.6 DBs so they move cleanly out of the active inbox
            if "archived_at" not in a_cols:
                conn.execute("UPDATE alert_events SET archived_at = acted_at WHERE acted_at != '' AND archived_at = ''")

            mp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(model_pricing)").fetchall()}
            if "context_cliff_tokens" not in mp_cols:
                conn.execute("ALTER TABLE model_pricing ADD COLUMN context_cliff_tokens INTEGER NOT NULL DEFAULT 0")
            if "long_context_multiplier" not in mp_cols:
                conn.execute("ALTER TABLE model_pricing ADD COLUMN long_context_multiplier REAL NOT NULL DEFAULT 1.0")
            if "context_cliff_tokens" not in mp_cols:
                for m_name, _in, _cr, _cw, _out, cliff, lmult in DEFAULT_MODEL_PRICING:
                    if cliff > 0:
                        conn.execute(
                            "UPDATE model_pricing SET context_cliff_tokens = ?, long_context_multiplier = ? WHERE model_name = ? AND context_cliff_tokens = 0",
                            (cliff, lmult, m_name),
                        )
            # v2: two-tier cache-write pricing (values are filled by `_seed_if_empty`, never for custom-priced rows)
            for col_name, col_def in [
                ("cache_write_long_per_1m", "REAL NOT NULL DEFAULT 0"),
                ("long_context_output_multiplier", "REAL NOT NULL DEFAULT 0"),
            ]:
                if col_name not in mp_cols:
                    conn.execute(f"ALTER TABLE model_pricing ADD COLUMN {col_name} {col_def}")

            rl_cols = {r["name"] for r in conn.execute("PRAGMA table_info(request_ledger)").fetchall()}
            if "service_tier" not in rl_cols:
                conn.execute("ALTER TABLE request_ledger ADD COLUMN service_tier TEXT NOT NULL DEFAULT 'default'")
            # v6.6 go-live ledger provenance columns (requested vs routed model, pricing source, usage provenance, synthetic probe flag)
            for col_name, col_def in [
                ("requested_model", "TEXT NOT NULL DEFAULT ''"),
                ("rate_source", "TEXT NOT NULL DEFAULT ''"),
                ("usage_source", "TEXT NOT NULL DEFAULT ''"),
                ("is_probe", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                if col_name not in rl_cols:
                    conn.execute(f"ALTER TABLE request_ledger ADD COLUMN {col_name} {col_def}")
            # v2: LONG-tier cache writes (Anthropic 1h / Azure OpenAI 12h); `cache_write_tokens` stays the SHORT tier
            if "cache_write_long_tokens" not in rl_cols:
                conn.execute("ALTER TABLE request_ledger ADD COLUMN cache_write_long_tokens INTEGER NOT NULL DEFAULT 0")

            cdm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(cloud_direct_metrics)").fetchall()}
            for col_name in ("cache_write_tokens", "cache_write_long_tokens"):
                if col_name not in cdm_cols:
                    conn.execute(f"ALTER TABLE cloud_direct_metrics ADD COLUMN {col_name} INTEGER NOT NULL DEFAULT 0")

            # O(log n) Virtual Key lookup (replaces full `principals` table scan on every proxied request)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_principals_vk_hash ON principals(virtual_key_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_principals_prev_vk_hash ON principals(prev_virtual_key_hash)")

            bt_cols = {r["name"] for r in conn.execute("PRAGMA table_info(cloud_direct_bucket_tiers)").fetchall()}
            if "max_prompt_tokens" not in bt_cols:
                conn.execute("ALTER TABLE cloud_direct_bucket_tiers ADD COLUMN max_prompt_tokens INTEGER NOT NULL DEFAULT 0")

            # Self-heal contradictory resource rows where cloud/Azure Policy already disabled local API keys (disable_local_auth=1)
            conn.execute(
                "UPDATE foundry_resources SET security_mode = 'entra_rbac' WHERE disable_local_auth = 1 AND security_mode != 'entra_rbac'"
            )
            # Self-heal legacy v5.1.1 fabricated 'kv-<name[:16]>' placeholders immediately on DB open
            conn.execute(
                """
                UPDATE foundry_resources
                SET key_vault_name = ''
                WHERE key_vault_name = ('kv-' || substr(name, 1, 16))
                  AND NOT EXISTS (
                      SELECT 1 FROM auth_migration_runs m
                      WHERE m.resource_id = foundry_resources.id
                        AND m.to_mode = 'key_vault'
                        AND m.status = 'succeeded'
                  )
                """
            )

            # Self-heal historical gateway-bridge hops so NewAPI/LiteLLM -> :8787 bridge calls never masquerade as direct :8787 callers
            conn.execute(
                """
                UPDATE request_ledger
                SET client_tool = 'newapi-bridge'
                WHERE principal_email LIKE '%newapi%@gateway-bridge.local'
                  AND client_tool NOT IN ('newapi-gateway', 'newapi-bridge')
                """
            )
            conn.execute(
                """
                UPDATE request_ledger
                SET client_tool = 'litellm-bridge'
                WHERE principal_email LIKE '%litellm%@gateway-bridge.local'
                  AND client_tool NOT IN ('litellm-proxy', 'litellm-bridge')
                """
            )

            # Backfill hashes & migrate any legacy plaintext secrets to encrypted envelopes
            for row in conn.execute("SELECT id, virtual_key, virtual_key_hash, gateway_token_id FROM principals").fetchall():
                if not row["virtual_key_hash"] and row["virtual_key"] and not row["virtual_key"].startswith("["):
                    conn.execute(
                        "UPDATE principals SET virtual_key = '[sha256-hashed-only]', virtual_key_hash = ? WHERE id = ?",
                        (hash_virtual_key(row["virtual_key"]), row["id"]),
                    )
                gw_tid = str(row["gateway_token_id"] or "")
                if gw_tid and not gw_tid.startswith("fg:") and not gw_tid.startswith(ENC_PREFIX):
                    conn.execute(
                        "UPDATE principals SET gateway_token_id = ? WHERE id = ?",
                        (self.encrypt_secret(gw_tid), row["id"]),
                    )

            for row in conn.execute("SELECT id, client_secret, bearer_token FROM cloud_accounts").fetchall():
                cs, bt = row["client_secret"] or "", row["bearer_token"] or ""
                if (cs and not cs.startswith(ENC_PREFIX)) or (bt and not bt.startswith(ENC_PREFIX)):
                    conn.execute(
                        "UPDATE cloud_accounts SET client_secret = ?, bearer_token = ? WHERE id = ?",
                        (self.encrypt_secret(cs) if cs else "", self.encrypt_secret(bt) if bt else "", row["id"]),
                    )

            for row in conn.execute("SELECT node_id, admin_key, client_key_enc FROM gateway_node_credentials").fetchall():
                ak = row["admin_key"] or ""
                ck = row["client_key_enc"] or ""
                if (ak and not ak.startswith(ENC_PREFIX)) or (ck and not ck.startswith(ENC_PREFIX)):
                    conn.execute(
                        "UPDATE gateway_node_credentials SET admin_key = ?, client_key_enc = ? WHERE node_id = ?",
                        (
                            self.encrypt_secret(ak) if ak else "",
                            self.encrypt_secret(ck) if ck else "",
                            row["node_id"],
                        ),
                    )

            for s_key, fields in SENSITIVE_SETTINGS_FIELDS.items():
                s_row = conn.execute("SELECT value_json FROM platform_settings WHERE key = ?", (s_key,)).fetchone()
                if s_row:
                    try:
                        obj = json.loads(s_row["value_json"])
                        changed = False
                        for f in fields:
                            val = str(obj.get(f) or "")
                            if val and not val.startswith(ENC_PREFIX):
                                obj[f] = self.encrypt_secret(val)
                                changed = True
                        if changed:
                            conn.execute(
                                "UPDATE platform_settings SET value_json = ? WHERE key = ?",
                                (json.dumps(obj, ensure_ascii=False), s_key),
                            )
                    except Exception:
                        pass

            # Stamp schema version only AFTER all additive migrations succeeded (only ever raise, never lower)
            if opened_user_version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")

    def get_schema_status(self) -> dict[str, Any]:
        """Returns `{"code_version", "db_version", "newer_than_code"}` for health/readiness endpoints."""
        try:
            with self.connect() as conn:
                db_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        except Exception:
            db_version = int(getattr(self, "_opened_user_version", 0) or 0)
        return {
            "code_version": int(SCHEMA_VERSION),
            "db_version": db_version,
            "newer_than_code": db_version > SCHEMA_VERSION,
        }

    @staticmethod
    def _backfill_long_tier_pricing(conn: sqlite3.Connection) -> None:
        """
        Fills `cache_write_long_per_1m` / `long_context_output_multiplier` ONLY where the stored value is still 0 AND the
        model is not user-calibrated (`platform_settings.custom_priced_models`). Idempotent; never touches custom rows.
        """
        custom: set[str] = set()
        c_row = conn.execute("SELECT value_json FROM platform_settings WHERE key = 'custom_priced_models'").fetchone()
        if c_row:
            try:
                custom = {str(m) for m in (json.loads(c_row["value_json"]) or {}).get("models", [])}
            except Exception:
                custom = set()
        custom_low = {m.strip().lower() for m in custom}
        rows = conn.execute(
            "SELECT model_name, input_per_1m, cache_write_long_per_1m, long_context_output_multiplier FROM model_pricing"
        ).fetchall()
        for row in rows:
            m_name = str(row["model_name"])
            if m_name in custom or m_name.strip().lower() in custom_low:
                continue
            extra = DEFAULT_MODEL_PRICING_EXTRA.get(m_name, {})
            cwl = float(extra.get("cache_write_long_per_1m") or 0.0)
            if cwl <= 0 and is_gpt56_plus_family(m_name):
                cwl = round(float(row["input_per_1m"] or 0.0) * LONG_CACHE_WRITE_INPUT_RATIO_GPT56_PLUS, 6)
            if cwl > 0 and float(row["cache_write_long_per_1m"] or 0.0) == 0.0:
                conn.execute(
                    "UPDATE model_pricing SET cache_write_long_per_1m = ? WHERE model_name = ? AND cache_write_long_per_1m = 0",
                    (cwl, m_name),
                )
            out_mult = float(extra.get("long_context_output_multiplier") or 0.0)
            if out_mult > 0 and float(row["long_context_output_multiplier"] or 0.0) == 0.0:
                conn.execute(
                    "UPDATE model_pricing SET long_context_output_multiplier = ? WHERE model_name = ? AND long_context_output_multiplier = 0",
                    (out_mult, m_name),
                )

    def _seed_if_empty(self) -> None:
        with self.connect() as conn:
            now = datetime.now(timezone.utc)
            now_iso = now.replace(microsecond=0).isoformat()
            exp_iso = (now + timedelta(minutes=42)).replace(microsecond=0).isoformat()

            conn.executemany(
                """
                INSERT OR IGNORE INTO model_pricing (
                    model_name, input_per_1m, cache_read_per_1m, cache_write_per_1m, output_per_1m,
                    context_cliff_tokens, long_context_multiplier
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                DEFAULT_MODEL_PRICING,
            )
            self._backfill_long_tier_pricing(conn)

            rules_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM alert_rules").fetchone()["cnt"]
            if rules_cnt == 0:
                rules = [
                    # Observe/alert-only by default (auto_freeze=0): roaming laptops, VPN/CGNAT & mobile hotspots routinely cross 3 IPs in 5 min.
                    # Admins can opt into auto-freeze per rule; existing DBs keep their stored rule values.
                    ("rule-geo-theft", "跨地域/多 IP 并发盗刷熔断", "multi_ip_anomaly", 3.0, 5, json.dumps(["teams", "sms", "email"]), 0, 0, 1),
                    ("rule-budget-80", "单用户日预算超阈值保护 (80%)", "daily_budget_pct", 80.0, 60, json.dumps(["teams", "email"]), 1, 0, 1),
                    ("rule-tpm-85", "Region 模型 TPM 配额水位预警 (85%)", "tpm_saturation_pct", 85.0, 5, json.dumps(["teams", "email"]), 0, 0, 1),
                    ("rule-401-burst", "连续越权 / 401 暴力探测告警", "auth_failure_burst", 5.0, 5, json.dumps(["teams", "sms"]), 1, 0, 1),
                ]
                conn.executemany(
                    """
                    INSERT INTO alert_rules (
                        id, name, metric_type, threshold, window_minutes, channels_json, auto_freeze, auto_rotate_keys, enabled
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rules,
                )

            conn.execute(
                """
                INSERT OR IGNORE INTO cloud_accounts (
                    id, alias, cloud_env, auth_type, az_config_dir, tenant_id, client_id,
                    client_secret, bearer_token, selected_subscriptions_json, user_principal, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    "governance_stage",
                    json.dumps(
                        {
                            "rollout_stage": "stage_2_guardrail",
                            "display_currency": "USD",
                            "usd_to_cny_rate": 7.25,
                            "ptu_hourly_rate_usd": 2.00,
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
                            "subscriptions_explicitly_configured": False,
                            "prefer_az_cli_mutations": True,
                            "brain_resource_name": "",
                            "brain_deployment": "gpt-5.4-mini",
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
                            "model": "gpt-6.2-terra",
                            "reasoning_effort": "medium",
                            "base_url": "http://127.0.0.1:8787/v1",
                            "env_key": "AZURE_API_KEY",
                            "wire_api": "responses",
                            "multi_agent": True,
                            "revision": 5,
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
                            "smtp_port": 587,
                            "smtp_user": "",
                            "smtp_password": "",
                            "smtp_from": "",
                            "smtp_use_tls": True,
                            "sms_to": "+8613800138000",
                            "sms_webhook_url": "",
                            "teams_webhook_url": "",
                        }
                    ),
                    now_iso,
                ),
                (
                    "github_copilot_settings",
                    json.dumps(
                        {
                            "enabled": False,
                            "org_or_enterprise": "",
                            "scope_type": "org",
                            "auth_mode": "gh_cli",
                            "github_token": "",
                            "plan_tier": "enterprise",
                            "assigned_seats_override": 0,
                            "azure_acr_subscription_id": "",
                            "monthly_overage_cap_usd": 500.0,
                        }
                    ),
                    now_iso,
                ),
                (
                    "alert_retention_policy",
                    json.dumps(
                        {
                            "auto_archive_on_ack": True,
                            "auto_archive_stale_days": 7,
                            "purge_archived_after_days": 90,
                            "max_rotation_logs_keep": 50,
                            "max_benchmark_runs_keep": 30,
                        }
                    ),
                    now_iso,
                ),
                (
                    "voice_copilot",
                    json.dumps(
                        {
                            "recognition_mode": "browser_local_first",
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
            conn.executemany(
                "INSERT OR IGNORE INTO platform_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                default_settings,
            )

            base_catalog = [
                ("eastus", "gpt-6.2-terra", "2026-11-20", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                ("eastus", "gpt-6.2-sol", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                ("eastus", "gpt-6.2-astra", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                ("eastus", "gpt-6.1-luna", "2026-10-12", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                ("eastus", "gpt-6-astra", "2026-09-03", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 1000),
                ("eastus", "gpt-5.6-sol", "2026-07-09", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                ("eastus", "gpt-5.4", "2026-03-05", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                ("eastus", "gpt-5.4-mini", "2026-03-17", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                ("eastus2", "gpt-6.2-terra", "2026-11-20", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                ("eastus2", "gpt-6.2-sol", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard", "DataZoneStandard"]), 2000),
                ("eastus2", "gpt-6.1-luna", "2026-10-12", "OpenAI", json.dumps(["GlobalStandard"]), 1500),
                ("eastus2", "gpt-6.1-sol", "2026-09-29", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                ("eastus2", "gpt-5.4-pro", "2026-03-05", "OpenAI", json.dumps(["GlobalStandard"]), 500),
                ("eastus2", "gpt-5.4", "2026-06-01", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                ("eastus2", "gpt-5.3-codex", "2026-02-24", "OpenAI", json.dumps(["GlobalStandard"]), 500),
                ("eastus2", "gpt-realtime-2.1", "2026-07-07", "OpenAI", json.dumps(["GlobalStandard"]), 250),
                ("eastus2", "DeepSeek-V4-Pro", "2026-04-23", "DeepSeek", json.dumps(["GlobalStandard"]), 1000),
                ("swedencentral", "gpt-6.2-terra", "2026-11-20", "OpenAI", json.dumps(["GlobalStandard"]), 2000),
                ("swedencentral", "gpt-6.2-sol", "2026-11-17", "OpenAI", json.dumps(["GlobalStandard"]), 2000),
                ("swedencentral", "gpt-5.4", "2026-06-01", "OpenAI", json.dumps(["GlobalStandard"]), 1000),
                ("swedencentral", "gpt-4.1-mini", "2025-11-15", "OpenAI", json.dumps(["GlobalStandard"]), 1200),
                ("swedencentral", "claude-sonnet-4.5", "2026-02-01", "Anthropic", json.dumps(["GlobalStandard"]), 500),
                ("westus3", "gpt-5.4", "2026-06-01", "OpenAI", json.dumps(["GlobalStandard"]), 800),
                ("westus3", "deepseek-r1", "2025-09-01", "DeepSeek", json.dumps(["GlobalStandard"]), 600),
            ]
            conn.executemany(
                """
                INSERT OR IGNORE INTO foundry_catalog (
                    region, model_name, model_version, model_format, skus_json, max_capacity
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                base_catalog,
            )

            if not self.seed_demo:
                p_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM principals").fetchone()["cnt"]
                if p_cnt == 0:
                    raw_vk = f"fg-vk-admin-{secrets.token_hex(8)}"
                    masked = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
                    conn.execute(
                        """
                        INSERT INTO principals (
                            id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                            allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit, daily_budget_usd,
                            allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            "usr-admin-live",
                            "admin@local.foundry",
                            "本机默认受控网关凭证 (系统初始化槽位)",
                            "Local Gateway Default",
                            "admin",
                            "entra_rbac",
                            "[sha256-hashed-only]",
                            masked,
                            json.dumps([]),
                            json.dumps(["*"]),
                            json.dumps(["*"]),
                            300,
                            1000000,
                            200.0,
                            json.dumps([]),
                            "active",
                            now_iso,
                            hash_virtual_key(raw_vk),
                            2000.0,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO platform_settings (key, value_json, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                        """,
                        (
                            "codex_sync_keys",
                            json.dumps({"usr-admin-live": self.encrypt_secret(raw_vk)}),
                            now_iso,
                        ),
                    )
                return

            existing = conn.execute("SELECT COUNT(*) AS cnt FROM foundry_resources").fetchone()["cnt"]
            if existing > 0:
                return

            sub_id = "7b8f91a2-4c11-4e92-9f0a-8d2e1140a901"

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
            conn.executemany(
                """
                INSERT INTO foundry_resources (
                    id, name, subscription_id, resource_group, region, endpoint, kind, security_mode,
                    disable_local_auth, diagnostic_logging, key_vault_name, active_key_slot,
                    key1_masked, key2_masked, token_renewal_minutes, token_expires_at,
                    rotation_interval_days, last_rotated_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                resources,
            )

            deployments = [
                ("dep-01", "res-eastus2-01", "foundry-eastus2-prod", "eastus2", "gpt-5.4", "gpt-5.4", "2026-06-01", "GlobalStandard", 300, 1800, 1, "Succeeded", now_iso),
                ("dep-02", "res-eastus2-01", "foundry-eastus2-prod", "eastus2", "gpt-realtime", "gpt-realtime", "2026-04-01", "GlobalStandard", 100, 600, 0, "Succeeded", now_iso),
                ("dep-03", "res-sweden-01", "foundry-sweden-hub", "swedencentral", "gpt-4.1-mini", "gpt-4.1-mini", "2025-11-15", "GlobalStandard", 400, 2400, 0, "Succeeded", now_iso),
                ("dep-04", "res-sweden-01", "foundry-sweden-hub", "swedencentral", "claude-sonnet-4.5", "claude-sonnet-4.5", "2026-02-01", "GlobalStandard", 200, 1200, 0, "Succeeded", now_iso),
                ("dep-05", "res-westus3-01", "foundry-westus3-research", "westus3", "deepseek-r1", "deepseek-r1", "2025-09-01", "GlobalStandard", 150, 900, 0, "Succeeded", now_iso),
            ]
            conn.executemany(
                """
                INSERT INTO foundry_deployments (
                    id, resource_id, resource_name, region, deployment_name, model_name,
                    model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                deployments,
            )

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
            conn.executemany(
                "INSERT OR IGNORE INTO regional_quotas (region, model_family, sku, total_tpm_k, used_tpm_k) VALUES (?, ?, ?, ?, ?)",
                quotas,
            )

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
                    1000.0,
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
                    300.0,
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
                    1500.0,
                ),
            ]
            conn.executemany(
                """
                INSERT INTO principals (
                    id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                    allowed_regions_json, allowed_models_json, rpm_limit, tpm_limit, daily_budget_usd,
                    allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                principals,
            )

            sample_calls = [
                ("alice@contoso.com", "Core AI Platform", "103.21.244.18", "Singapore · SG", "codex-cli", "entra_rbac", "eastus2", "foundry-eastus2-prod", "gpt-5.4", "gpt-5.4", "responses", 200, 285, 1140, 4200, 38000, 0, 1450, 620, "Codex multi-file refactor session", 2),
                ("alice@contoso.com", "Core AI Platform", "103.21.244.18", "Singapore · SG", "codex-cli", "entra_rbac", "swedencentral", "foundry-sweden-hub", "claude-sonnet-4.5", "claude-sonnet-4.5", "responses", 200, 340, 1620, 1800, 24000, 6500, 980, 0, "Architecture security audit", 6),
                ("bob@contoso.com", "Frontend Copilot", "52.184.91.12", "Tokyo · JP", "codex-cli", "key_vault", "swedencentral", "foundry-sweden-hub", "gpt-4.1-mini", "gpt-4.1-mini", "responses", 200, 145, 590, 2600, 19500, 0, 720, 0, "UI component Tailwind generation", 11),
                ("rag-worker@contoso.com", "Data Engineering", "20.112.52.89", "East US 2 · US", "python-httpx", "auto_rotation", "westus3", "foundry-westus3-research", "deepseek-r1", "deepseek-r1", "chat", 200, 410, 2190, 8500, 31000, 0, 2100, 1300, "Contract clause extraction batch", 18),
                ("alice@contoso.com", "Core AI Platform", "103.21.244.18", "Singapore · SG", "codex-cli", "entra_rbac", "eastus2", "foundry-eastus2-prod", "gpt-5.4", "gpt-5.4", "responses", 200, 260, 1080, 3100, 52000, 0, 1120, 480, "Test suite verification loop", 25),
            ]
            rate_map = {r[0]: r[1:5] for r in DEFAULT_MODEL_PRICING}
            for idx, c in enumerate(sample_calls, start=1):
                email, team, ip, geo, tool, auth_m, reg, res_n, dep_n, mod_n, w_api, code, ttft, lat, u_in, c_read, c_write, out_t, reas_t, prev, mins_ago = c
                in_r, cr_r, cw_r, out_r = rate_map[mod_n]
                cost = (u_in * in_r + c_read * cr_r + c_write * cw_r + out_t * out_r) / 1_000_000.0
                baseline = ((u_in + c_read + c_write) * in_r + out_t * out_r) / 1_000_000.0
                saved = max(0.0, baseline - cost)
                ts = (now - timedelta(minutes=mins_ago)).replace(microsecond=0).isoformat()
                conn.execute(
                    """
                    INSERT INTO request_ledger (
                        id, timestamp, principal_email, team, client_ip, geo_location, client_tool,
                        auth_mode, region, resource_name, deployment_name, model_name, wire_api,
                        status_code, ttft_ms, latency_ms, uncached_input_tokens, cache_read_tokens,
                        cache_write_tokens, output_tokens, reasoning_tokens, total_tokens,
                        cost_usd, baseline_cost_usd, cache_savings_usd, prompt_preview
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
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
        now_iso = utc_now_iso()
        with self.connect() as conn:
            # Indexed lookup (idx_principals_vk_hash / idx_principals_prev_vk_hash); the SHA-256 digest is the lookup key,
            # and each candidate row is still re-verified with a constant-time compare + grace-window expiry below.
            rows = conn.execute(
                "SELECT * FROM principals WHERE virtual_key_hash = ? OR prev_virtual_key_hash = ?",
                (candidate_hash, candidate_hash),
            ).fetchall()
            for r in rows:
                stored_hash = r["virtual_key_hash"] or ""
                if stored_hash and hmac.compare_digest(stored_hash, candidate_hash):
                    return dict(r)
                prev_hash = r["prev_virtual_key_hash"] or ""
                prev_exp = r["prev_key_expires_at"] or ""
                if prev_hash and prev_exp > now_iso and hmac.compare_digest(prev_hash, candidate_hash):
                    return dict(r)
        return None

    def rotate_principal_virtual_key(self, principal_id: str, grace_hours: int = 24) -> dict[str, str]:
        with self.connect() as conn:
            row = conn.execute("SELECT id, email, virtual_key_hash FROM principals WHERE id = ?", (principal_id,)).fetchone()
            if not row:
                raise KeyError(f"Principal {principal_id} not found")
            tag = row["email"].split("@")[0][:8]
            raw_vk = f"fg-vk-{tag}-{secrets.token_hex(8)}"
            masked = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
            vk_hash = hash_virtual_key(raw_vk)
            old_hash = row["virtual_key_hash"] or ""
            grace_exp = (
                (datetime.now(timezone.utc) + timedelta(hours=max(0, grace_hours))).replace(microsecond=0).isoformat()
                if old_hash and grace_hours > 0
                else ""
            )
            conn.execute(
                """
                UPDATE principals
                SET virtual_key = '[sha256-hashed-only]',
                    virtual_key_masked = ?,
                    virtual_key_hash = ?,
                    prev_virtual_key_hash = ?,
                    prev_key_expires_at = ?
                WHERE id = ?
                """,
                (masked, vk_hash, old_hash if grace_exp else "", grace_exp, principal_id),
            )
            return {
                "id": principal_id,
                "email": row["email"],
                "one_time_virtual_key": raw_vk,
                "virtual_key_masked": masked,
                "grace_expires_at": grace_exp,
            }

    def delete_principal(self, principal_id: str) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone()
            if not row:
                raise KeyError(f"Principal {principal_id} not found")
            row_d = dict(row)
            if row_d["id"] == "usr-admin-live":
                raise ValueError("默认控制面兜底槽位 (usr-admin-live) 不可物理删除，可执行紧急轮换或冻结。")
            conn.execute("DELETE FROM principals WHERE id = ?", (principal_id,))

        sync_keys = dict(self.get_setting("codex_sync_keys") or {})
        if principal_id in sync_keys:
            sync_keys.pop(principal_id, None)
            self.set_setting("codex_sync_keys", sync_keys)
        self.log_business_event("principal_deleted", entity_id=principal_id, detail=row_d["email"])
        return {
            "deleted": principal_id,
            "email": row_d["email"],
            "target_channel": row_d.get("target_channel") or "builtin",
            "bound_gateway_node_id": row_d.get("bound_gateway_node_id") or "",
            "gateway_token_id": row_d.get("gateway_token_id") or "",
        }

    def resolve_principal_from_gateway_log(self, raw_ident: str, token_name: str = "") -> tuple[str, str] | None:
        """
        DEPRECATED (kept for backward compatibility). Free-text identities (`raw_ident`: LiteLLM `user`, request
        `metadata.principal_email`, NewAPI `username`) are client-controlled and are NEVER trusted any more.
        Only an FG-issued `fg:<email>` key alias / token name bound to a principal on a managed gateway channel resolves.
        """
        alias = str(token_name or "").strip()
        if not alias.startswith("fg:"):
            return None
        return self.resolve_principal_from_litellm_key(key_alias=alias) or self.resolve_principal_from_newapi_token(token_name=alias)

    def _gateway_channel_principals(self, channel: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT id, email, team, status, target_channel, bound_gateway_node_id, gateway_token_id FROM principals "
                    "WHERE is_system_bridge = 0 AND target_channel = ?",
                    (channel,),
                ).fetchall()
            ]

    def resolve_principal_from_litellm_key(
        self,
        *,
        key_alias: str = "",
        key_user_id: str = "",
        key_hash: str = "",
    ) -> tuple[str, str] | None:
        """
        Maps a LiteLLM spend-log row to a principal ONLY via server-side key identity of sub-keys FG itself issued
        (`issue_gateway_client_subkey`: key_alias=`fg:<email>`, user_id=<email>, raw key stored envelope-encrypted):
          1) `user_api_key_hash` / `api_key` == sha256(raw FG-issued key)   (strongest)
          2) `user_api_key_alias` == `fg:<email>` (and, if present, `user_api_key_user_id` must equal the same email)
          3) `user_api_key_user_id` == email of a principal provisioned on the LiteLLM channel
        """
        principals = self._gateway_channel_principals("litellm")
        if not principals:
            return None
        clean_hash = str(key_hash or "").strip().lower()
        if clean_hash.startswith("sk-"):
            # Some LiteLLM builds log the raw-looking token; hash it the same way LiteLLM does
            clean_hash = hashlib.sha256(clean_hash.encode("utf-8")).hexdigest()
        if clean_hash and re.fullmatch(r"[0-9a-f]{64}", clean_hash):
            for p in principals:
                raw_tok = self.decrypt_secret(str(p.get("gateway_token_id") or ""))
                if raw_tok and not raw_tok.startswith("fg:"):
                    if hmac.compare_digest(hashlib.sha256(raw_tok.encode("utf-8")).hexdigest(), clean_hash):
                        return str(p["email"]), str(p["team"])
        by_email = {str(p["email"]).strip().lower(): p for p in principals}
        clean_uid = str(key_user_id or "").strip().lower()
        clean_alias = str(key_alias or "").strip()
        if clean_alias.startswith("fg:"):
            alias_email = clean_alias[3:].strip().lower()
            p = by_email.get(alias_email)
            if p and (not clean_uid or clean_uid == alias_email):
                return str(p["email"]), str(p["team"])
            return None
        if clean_uid and clean_uid in by_email:
            p = by_email[clean_uid]
            return str(p["email"]), str(p["team"])
        return None

    def resolve_principal_from_newapi_token(
        self,
        *,
        token_name: str = "",
        token_id: Any = None,
        node_id: str = "",
        newapi_user_id: Any = None,
    ) -> tuple[str, str] | None:
        """
        Maps a NewAPI consumption log to a principal ONLY via tokens FG itself created (`issue_gateway_client_subkey`:
        token name `fg:<email>` under NewAPI user_id 1, numeric token id persisted envelope-encrypted when known).
        Arbitrary `token_name` / `username` free text never maps.
        """
        if newapi_user_id not in (None, "", 0, "0", 1, "1"):
            # FG mints every managed NewAPI token under the root user (id=1); tokens of other NewAPI users are not FG-issued.
            return None
        principals = self._gateway_channel_principals("newapi")
        if not principals:
            return None
        clean_node = str(node_id or "").strip()
        clean_tid = str(token_id).strip() if token_id not in (None, "") else ""

        def _node_ok(p: dict[str, Any]) -> bool:
            bound = str(p.get("bound_gateway_node_id") or "").strip()
            return not bound or not clean_node or bound == clean_node

        def _stored_tid(p: dict[str, Any]) -> str:
            dec = self.decrypt_secret(str(p.get("gateway_token_id") or "")).strip()
            return "" if dec.startswith("fg:") else dec

        clean_name = str(token_name or "").strip()
        if clean_name.startswith("fg:"):
            name_email = clean_name[3:].strip().lower()
            for p in principals:
                if str(p["email"]).strip().lower() != name_email or not _node_ok(p):
                    continue
                stored = _stored_tid(p)
                if stored and clean_tid and stored != clean_tid:
                    return None
                return str(p["email"]), str(p["team"])
            return None
        if clean_tid:
            for p in principals:
                if _node_ok(p) and _stored_tid(p) == clean_tid:
                    return str(p["email"]), str(p["team"])
        return None

    def ensure_service_bridge_principal(
        self,
        alias_tag: str = "gw-bridge",
        allowed_resources: list[str] | None = None,
        owner_node_id: str = "",
        grace_hours: int = 72,
    ) -> str:
        """Creates or rotates a collision-free dedicated gateway bridge Virtual Key for NewAPI / LiteLLM -> :8787/v1."""
        eff_owner = owner_node_id.strip() or alias_tag.strip() or "gw-bridge"
        node_digest = hashlib.sha256(eff_owner.encode("utf-8")).hexdigest()[:10]
        email = f"{eff_owner[:24]}-{node_digest}@gateway-bridge.local" if owner_node_id else f"{alias_tag}@gateway-bridge.local"
        now_iso = utc_now_iso()
        raw_vk = f"fg-vk-bridge-{secrets.token_hex(10)}"
        masked = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
        vk_hash = hash_virtual_key(raw_vk)
        res_json = json.dumps(allowed_resources if allowed_resources else ["*"])
        with self.connect() as conn:
            existing = None
            if owner_node_id:
                existing = conn.execute(
                    "SELECT id, virtual_key_hash FROM principals WHERE owner_node_id = ? OR email = ? LIMIT 1",
                    (owner_node_id, f"{owner_node_id[:18]}@gateway-bridge.local"),
                ).fetchone()
            if existing is None:
                existing = conn.execute("SELECT id, virtual_key_hash FROM principals WHERE email = ?", (email,)).fetchone()

            if existing:
                old_h = existing["virtual_key_hash"] or ""
                grace_exp = (
                    (datetime.now(timezone.utc) + timedelta(hours=max(0, grace_hours))).replace(microsecond=0).isoformat()
                    if old_h and grace_hours > 0
                    else ""
                )
                conn.execute(
                    """
                    UPDATE principals
                    SET email = ?, virtual_key_masked = ?, virtual_key_hash = ?, prev_virtual_key_hash = ?, prev_key_expires_at = ?,
                        allowed_regions_json = '[]', allowed_resources_json = ?, status = 'active',
                        is_system_bridge = 1, owner_node_id = ?
                    WHERE id = ?
                    """,
                    (
                        email,
                        masked,
                        vk_hash,
                        old_h if grace_exp else "",
                        grace_exp,
                        res_json,
                        owner_node_id,
                        existing["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO principals (
                        id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                        allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit, daily_budget_usd,
                        allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                        is_system_bridge, owner_node_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"usr-gw-{secrets.token_hex(4)}",
                        email,
                        f"Gateway Bridge ({owner_node_id or alias_tag})",
                        "Gateway Infrastructure",
                        "service-principal",
                        "entra_rbac",
                        "[sha256-hashed-only]",
                        masked,
                        json.dumps([]),
                        json.dumps(["*"]),
                        res_json,
                        10000,
                        20000000,
                        5000.0,
                        json.dumps([]),
                        "active",
                        now_iso,
                        vk_hash,
                        100000.0,
                        1,
                        owner_node_id,
                    ),
                )
        return raw_vk

    def get_setting(self, key: str, default: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM platform_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default or {}
            data = json.loads(row["value_json"])
        if key in SENSITIVE_SETTINGS_FIELDS and isinstance(data, dict):
            data = dict(data)
            for f in SENSITIVE_SETTINGS_FIELDS[key]:
                if data.get(f):
                    data[f] = self.decrypt_secret(str(data[f]))
        return data

    def set_setting(self, key: str, value: dict[str, Any]) -> dict[str, Any]:
        to_store = dict(value)
        if key in SENSITIVE_SETTINGS_FIELDS:
            for f in SENSITIVE_SETTINGS_FIELDS[key]:
                raw_v = str(to_store.get(f) or "")
                if raw_v:
                    to_store[f] = self.encrypt_secret(raw_v)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO platform_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, json.dumps(to_store, ensure_ascii=False), utc_now_iso()),
            )
        return value

    # --- 4-Layer Production Telemetry Helpers ---
    def log_business_event(
        self,
        event_name: str,
        *,
        actor_role: str = "admin",
        actor_id: str = "admin@local.foundry",
        entity_id: str = "",
        detail: str = "",
        trace_id: str = "",
    ) -> None:
        stage = self.get_setting("governance_stage").get("rollout_stage", "stage_2_guardrail")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_business_events (
                    id, trace_id, stage_mode, actor_role, actor_id, event_name, entity_id, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (f"bev-{secrets.token_hex(5)}", trace_id, stage, actor_role, actor_id, event_name, entity_id, detail[:240], utc_now_iso()),
            )

    def log_ops_reach(
        self,
        *,
        channel: str,
        template_key: str,
        alert_id: str = "",
        saved_seconds_est: int = 0,
        acted: bool = False,
    ) -> None:
        now_iso = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_ops_reach (
                    id, alert_id, channel, template_key, sent_at, opened_at, acted_at, saved_seconds_est
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"ops-{secrets.token_hex(5)}",
                    alert_id,
                    channel,
                    template_key,
                    now_iso,
                    now_iso if acted else "",
                    now_iso if acted else "",
                    saved_seconds_est,
                ),
            )

    def log_system_trace(
        self,
        *,
        trace_id: str,
        endpoint: str,
        method: str,
        status_code: int,
        latency_ms: int,
        engine_tier: str = "control_plane",
        error_code: str = "",
        git_sha: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_system_logs (
                    id, trace_id, endpoint, method, status_code, latency_ms, engine_tier, error_code, git_sha, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (f"sys-{secrets.token_hex(5)}", trace_id, endpoint[:120], method, status_code, latency_ms, engine_tier, error_code[:60], git_sha[:16], utc_now_iso()),
            )

    def log_meta_cost(
        self,
        *,
        feature_key: str,
        provider: str,
        model_or_sku: str,
        usage_qty: float,
        unit_type: str,
        estimated_cost_usd: float,
        trace_id: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO finops_meta_cost_ledger (
                    id, trace_id, feature_key, provider, model_or_sku, usage_qty, unit_type, estimated_cost_usd, is_revenue_backed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"mc-{secrets.token_hex(5)}",
                    trace_id,
                    feature_key,
                    provider,
                    model_or_sku,
                    round(float(usage_qty), 4),
                    unit_type,
                    round(float(estimated_cost_usd), 6),
                    1,
                    utc_now_iso(),
                ),
            )

    def get_four_layer_telemetry_summary(self) -> dict[str, Any]:
        cutoff_30d = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat()
        with self.connect() as conn:
            funnel_rows = conn.execute(
                """
                SELECT event_name, COUNT(*) AS cnt
                FROM telemetry_business_events
                WHERE created_at >= ?
                GROUP BY event_name ORDER BY cnt DESC
                """,
                (cutoff_30d,),
            ).fetchall()
            ops_stats = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_sent,
                    COALESCE(SUM(CASE WHEN acted_at != '' THEN 1 ELSE 0 END), 0) AS acted_cnt,
                    COALESCE(SUM(saved_seconds_est), 0) AS saved_sec
                FROM telemetry_ops_reach
                WHERE sent_at >= ?
                """,
                (cutoff_30d,),
            ).fetchone()
            tier_rows = conn.execute(
                """
                SELECT engine_tier, COUNT(*) AS cnt, COALESCE(AVG(latency_ms), 0) AS avg_ms
                FROM telemetry_system_logs
                WHERE created_at >= ?
                GROUP BY engine_tier
                """,
                (cutoff_30d,),
            ).fetchall()
            meta_rows = conn.execute(
                """
                SELECT feature_key, provider, COUNT(*) AS events, COALESCE(SUM(estimated_cost_usd), 0.0) AS cost_usd
                FROM finops_meta_cost_ledger
                WHERE created_at >= ?
                GROUP BY feature_key, provider
                """,
                (cutoff_30d,),
            ).fetchall()

        total_sent = int(ops_stats["total_sent"])
        acted_cnt = int(ops_stats["acted_cnt"])
        saved_sec = int(ops_stats["saved_sec"])
        observed_meta_usd = round(sum(float(r["cost_usd"]) for r in meta_rows), 4)
        return {
            "layer1_business_funnel": [{"event_name": r["event_name"], "count": int(r["cnt"])} for r in funnel_rows],
            "layer2_ops_reach": {
                "total_dispatched": total_sent,
                "acknowledged_or_acted": acted_cnt,
                "action_rate_pct": round((acted_cnt / max(1, total_sent)) * 100.0, 1) if total_sent > 0 else 100.0,
                "saved_minutes_est": round(saved_sec / 60.0, 1),
            },
            "layer3_system_routing": [
                {"engine_tier": r["engine_tier"], "calls": int(r["cnt"]), "avg_latency_ms": round(float(r["avg_ms"]), 1)}
                for r in tier_rows
            ],
            "layer4_self_meta_cost": {
                "observed_30d_meta_cost_usd": observed_meta_usd,
                "by_feature": [
                    {
                        "feature_key": r["feature_key"],
                        "provider": r["provider"],
                        "events": int(r["events"]),
                        "cost_usd": round(float(r["cost_usd"]), 5),
                    }
                    for r in meta_rows
                ],
            },
        }
