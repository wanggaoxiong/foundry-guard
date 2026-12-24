from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from .az_cli_manager import AzCliManager
from .database import Database, utc_now_iso
from .schemas import CloudAccountCreateRequest, CloudAccountPatchRequest, ConsentPolicyUpdateRequest


AZURE_IMDS_TOKEN_URL = "http://169.254.169.254/metadata/identity/oauth2/token"

CLOUD_ENDPOINTS: dict[str, dict[str, str]] = {
    "AzureCloud": {
        "arm_base": "https://management.azure.com",
        "login_base": "https://login.microsoftonline.com",
        "cognitive_scope": "https://cognitiveservices.azure.com",
        "vault_scope": "https://vault.azure.net",
        "vault_suffix": "vault.azure.net",
        "device_login_url": "https://microsoft.com/devicelogin",
    },
    "AzureChinaCloud": {
        "arm_base": "https://management.chinacloudapi.cn",
        "login_base": "https://login.partner.microsoftonline.cn",
        "cognitive_scope": "https://cognitiveservices.azure.cn",
        "vault_scope": "https://vault.azure.cn",
        "vault_suffix": "vault.azure.cn",
        "device_login_url": "https://microsoft.com/devicelogin",
    },
}


TOKEN_EXPIRY_SAFETY_MARGIN_SEC = 300.0
TOKEN_CACHE_FALLBACK_TTL_SEC = 2700.0

# Last observed IMDS token expiry (epoch seconds) per (resource, client_id). Kept as a side channel so that
# `fetch_imds_managed_identity_token` keeps its historical `str | None` signature (tests monkeypatch it).
_IMDS_EXPIRY_HINTS: dict[tuple[str, str], float] = {}
_IMDS_HINT_LOCK = threading.Lock()


def parse_token_expiry_epoch(payload: dict[str, Any] | None) -> float | None:
    """Extracts the absolute expiry (epoch seconds) from IMDS / AAD v2 / `az account get-access-token` payloads.

    Supported fields: `expires_on` (epoch int/str — IMDS, az>=2.54), `expiresOn` (az local-time string),
    `expires_in` (relative seconds — AAD client_credentials & IMDS).
    """
    if not isinstance(payload, dict):
        return None
    now_epoch = time.time()
    for key in ("expires_on", "expiresOn"):
        raw = payload.get(key)
        if raw in (None, ""):
            continue
        try:
            val = float(str(raw).strip())
            if val > 1_000_000_000:
                return val
        except ValueError:
            pass
        try:
            from datetime import datetime

            txt = str(raw).strip()
            # az CLI legacy `expiresOn` is a naive local-time string, e.g. "2026-12-24 13:45:12.000000"
            dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
            return dt.timestamp()
        except Exception:
            pass
    raw_in = payload.get("expires_in")
    if raw_in not in (None, ""):
        try:
            return now_epoch + float(str(raw_in).strip())
        except ValueError:
            pass
    return None


def compute_token_cache_deadline(expiry_epoch: float | None, now_monotonic: float | None = None) -> float:
    """Returns a `time.monotonic()` deadline = real expiry minus 5 minutes (fallback 45 minutes when unknown)."""
    now_m = time.monotonic() if now_monotonic is None else now_monotonic
    if expiry_epoch is None:
        return now_m + TOKEN_CACHE_FALLBACK_TTL_SEC
    remaining = float(expiry_epoch) - time.time() - TOKEN_EXPIRY_SAFETY_MARGIN_SEC
    if remaining <= 0:
        # Token is about to expire: do not cache (next call re-acquires).
        return now_m
    return now_m + remaining


def pop_imds_expiry_hint(resource_url: str, client_id: str = "") -> float | None:
    with _IMDS_HINT_LOCK:
        return _IMDS_EXPIRY_HINTS.pop((resource_url.rstrip("/"), client_id.strip()), None)


def fetch_imds_managed_identity_token(resource_url: str, client_id: str = "") -> str | None:
    """
    Fetches an Entra ID Bearer token directly from Azure VM Instance Metadata Service (IMDS 169.254.169.254).
    Works out-of-the-box on Ubuntu/Linux Azure VMs with System-Assigned or User-Assigned Managed Identity —
    zero `az` CLI required and zero secrets stored on disk!
    The real `expires_on` is recorded and can be read once via `pop_imds_expiry_hint()`.
    """
    params: dict[str, str] = {
        "api-version": "2018-02-01",
        "resource": resource_url.rstrip("/"),
    }
    if client_id.strip():
        params["client_id"] = client_id.strip()
    try:
        resp = httpx.get(
            AZURE_IMDS_TOKEN_URL,
            headers={"Metadata": "true"},
            params=params,
            timeout=httpx.Timeout(2.5, connect=1.2),
        )
        if resp.status_code == 200:
            body = resp.json()
            tok = str(body.get("access_token") or "") or None
            if tok:
                exp = parse_token_expiry_epoch(body)
                if exp is not None:
                    with _IMDS_HINT_LOCK:
                        _IMDS_EXPIRY_HINTS[(resource_url.rstrip("/"), client_id.strip())] = exp
            return tok
    except Exception:
        return None
    return None


class MultiAccountAndConsentEngine:
    """
    1) Multi-Account / Multi-Tenant Azure Connector Pool:
       - Supports unlimited Azure accounts coexisting without overwriting `~/.azure` via isolated `AZURE_CONFIG_DIR`!
       - Supports `host_az_cli` (~/.azure), `isolated_az_profile` (sandboxed device-code login), `service_principal`, and `bearer_token`.
       - Supports both Global `AzureCloud` and 21Vianet `AzureChinaCloud`.
    2) Architecture Transparency, Meta-Cost Disclosure & Explicit 3-Tier Consent Gate.
    """

    def __init__(self, db: Database, az_manager: AzCliManager, state_dir: Path) -> None:
        self.db = db
        self.az_manager = az_manager
        self.state_dir = state_dir
        self.profiles_root = state_dir / "az-profiles"
        self.profiles_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._token_cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._device_flows: dict[str, dict[str, Any]] = {}

    def get_cloud_endpoints(self, cloud_env: str) -> dict[str, str]:
        return CLOUD_ENDPOINTS.get(cloud_env, CLOUD_ENDPOINTS["AzureCloud"])

    def list_accounts(self) -> list[dict[str, Any]]:
        conn_cfg = self.db.get_setting("connection_settings") or {}
        host_explicit = bool(conn_cfg.get("subscriptions_explicitly_configured")) or bool(conn_cfg.get("selected_subscriptions"))
        host_selected_set = set(conn_cfg.get("selected_subscriptions") or [])
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM cloud_accounts ORDER BY created_at ASC").fetchall()
            subs = conn.execute("SELECT * FROM subscription_registry ORDER BY subscription_name ASC").fetchall()

        subs_by_acct: dict[str, list[dict[str, Any]]] = {}
        for s in subs:
            subs_by_acct.setdefault(s["account_id"], []).append(dict(s))

        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            raw_sel = json.loads(d.pop("selected_subscriptions_json") or "[]")
            subs_configured = bool(d.pop("subscriptions_configured", 0))
            if d["id"] == "acct-host-default":
                host_auth = str(conn_cfg.get("auth_method") or "az_cli")
                if d.get("alias") == "本机默认 Azure CLI 账号 (~/.azure)":
                    if host_auth == "managed_identity":
                        d["alias"] = "Azure VM 托管身份 (IMDS)"
                    elif host_auth == "service_principal":
                        d["alias"] = "Service Principal 免 CLI 连接"
                    elif host_auth == "bearer_token":
                        d["alias"] = "Bearer 令牌直连"
                d["selected_subscriptions"] = list(conn_cfg.get("selected_subscriptions") or [])
                d["subscriptions_configured"] = host_explicit
                eff_sel_set = host_selected_set
                eff_configured = host_explicit
            else:
                d["selected_subscriptions"] = raw_sel
                d["subscriptions_configured"] = subs_configured or bool(raw_sel)
                eff_sel_set = set(raw_sel)
                eff_configured = d["subscriptions_configured"]

            d["has_client_secret"] = bool(d.pop("client_secret", ""))
            d["has_bearer_token"] = bool(d.pop("bearer_token", ""))
            disc_subs = subs_by_acct.get(d["id"], [])
            d["discovered_subscriptions"] = disc_subs
            d["managed_subscriptions"] = (
                [s for s in disc_subs if s["subscription_id"] in eff_sel_set]
                if eff_configured
                else disc_subs
            )
            d["device_login"] = self._device_flows.get(d["id"])
            if d["auth_type"] == "isolated_az_profile" and d.get("az_config_dir"):
                prof_ok = (Path(d["az_config_dir"]) / "azureProfile.json").exists()
                t_arg = f" --tenant {d['tenant_id']}" if d.get("tenant_id") else ""
                d["auth_ready"] = prof_ok
                d["pkce_login_cli"] = f"AZURE_CONFIG_DIR='{d['az_config_dir']}' az login{t_arg}"
            elif d["auth_type"] == "service_principal":
                d["auth_ready"] = bool(d.get("tenant_id") and d.get("client_id") and d["has_client_secret"])
                d["pkce_login_cli"] = ""
            elif d["auth_type"] == "managed_identity":
                d["auth_ready"] = True
                d["pkce_login_cli"] = ""
            elif d["auth_type"] == "bearer_token":
                d["auth_ready"] = d["has_bearer_token"]
                d["pkce_login_cli"] = ""
            else:
                d["auth_ready"] = len(disc_subs) > 0
                d["pkce_login_cli"] = ""
            out.append(d)
        return out

    def create_account(self, req: CloudAccountCreateRequest) -> dict[str, Any]:
        acct_id = f"acct-{secrets.token_hex(4)}"
        az_dir = ""
        if req.auth_type == "isolated_az_profile":
            profile_path = self.profiles_root / acct_id
            profile_path.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(profile_path, 0o700)
            except OSError:
                pass
            az_dir = str(profile_path)

        now_iso = utc_now_iso()
        enc_secret = self.db.encrypt_secret(req.client_secret.strip()) if req.client_secret.strip() else ""
        enc_bearer = self.db.encrypt_secret(req.bearer_token.strip()) if req.bearer_token.strip() else ""
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO cloud_accounts (
                    id, alias, cloud_env, auth_type, az_config_dir, tenant_id, client_id,
                    client_secret, bearer_token, selected_subscriptions_json, subscriptions_configured,
                    user_principal, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    acct_id,
                    req.alias.strip(),
                    req.cloud_env,
                    req.auth_type,
                    az_dir,
                    req.tenant_id.strip(),
                    req.client_id.strip(),
                    enc_secret,
                    enc_bearer,
                    json.dumps(req.selected_subscriptions),
                    1 if req.selected_subscriptions else 0,
                    req.client_id.strip() if req.auth_type == "service_principal" else "",
                    1 if req.enabled else 0,
                    now_iso,
                ),
            )
        self.db.log_business_event("cloud_account_connected", entity_id=acct_id, detail=f"{req.alias} ({req.cloud_env})")
        return next(a for a in self.list_accounts() if a["id"] == acct_id)

    def patch_account(self, account_id: str, req: CloudAccountPatchRequest) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM cloud_accounts WHERE id = ?", (account_id,)).fetchone()
            if not row:
                raise KeyError(f"Account {account_id} not found")
            alias = req.alias.strip() if req.alias is not None else row["alias"]
            sel_subs = json.dumps(req.selected_subscriptions) if req.selected_subscriptions is not None else row["selected_subscriptions_json"]
            subs_cfg = 1 if req.selected_subscriptions is not None else int(row["subscriptions_configured"] if "subscriptions_configured" in row.keys() else 0)
            tenant_id = req.tenant_id.strip() if req.tenant_id is not None else row["tenant_id"]
            client_id = req.client_id.strip() if req.client_id is not None else row["client_id"]
            client_secret = (
                self.db.encrypt_secret(req.client_secret.strip())
                if (req.client_secret is not None and req.client_secret.strip() not in ("", "••••••••"))
                else row["client_secret"]
            )
            bearer_token = (
                self.db.encrypt_secret(req.bearer_token.strip())
                if (req.bearer_token is not None and req.bearer_token.strip() not in ("", "••••••••"))
                else row["bearer_token"]
            )
            enabled = (1 if req.enabled else 0) if req.enabled is not None else row["enabled"]

            conn.execute(
                """
                UPDATE cloud_accounts
                SET alias = ?, selected_subscriptions_json = ?, subscriptions_configured = ?, tenant_id = ?, client_id = ?,
                    client_secret = ?, bearer_token = ?, enabled = ?
                WHERE id = ?
                """,
                (alias, sel_subs, subs_cfg, tenant_id, client_id, client_secret, bearer_token, enabled, account_id),
            )
        allowed_after = self.db.get_effective_allowed_subscription_ids()
        if allowed_after is not None:
            self.db.prune_unselected_subscription_assets(allowed_after)
        with self._lock:
            self._token_cache = {k: v for k, v in self._token_cache.items() if k[0] != account_id}
        return next(a for a in self.list_accounts() if a["id"] == account_id)

    def delete_account(self, account_id: str) -> dict[str, Any]:
        if account_id == "acct-host-default":
            raise ValueError("默认本机连接器不可物理删除，可将其设为停用 (enabled=false)。")
        az_dir = ""
        with self.db.connect() as conn:
            acct_row = conn.execute("SELECT az_config_dir FROM cloud_accounts WHERE id = ?", (account_id,)).fetchone()
            if acct_row and acct_row["az_config_dir"]:
                az_dir = str(acct_row["az_config_dir"])
            sub_ids = [
                r["subscription_id"]
                for r in conn.execute("SELECT subscription_id FROM subscription_registry WHERE account_id = ?", (account_id,)).fetchall()
            ]
            if sub_ids:
                ph = ",".join("?" for _ in sub_ids)
                res_names = [
                    r["name"]
                    for r in conn.execute(f"SELECT name FROM foundry_resources WHERE subscription_id IN ({ph})", sub_ids).fetchall()
                ]
                if res_names:
                    r_ph = ",".join("?" for _ in res_names)
                    conn.execute(f"DELETE FROM foundry_deployments WHERE resource_name IN ({r_ph})", res_names)
                    bad_buckets = [
                        b["bucket_id"]
                        for b in conn.execute(f"SELECT bucket_id FROM cloud_direct_metrics WHERE resource_name IN ({r_ph})", res_names).fetchall()
                    ]
                    if bad_buckets:
                        b_ph = ",".join("?" for _ in bad_buckets)
                        conn.execute(f"DELETE FROM cloud_direct_bucket_tiers WHERE bucket_id IN ({b_ph})", bad_buckets)
                    conn.execute(f"DELETE FROM cloud_direct_metrics WHERE resource_name IN ({r_ph})", res_names)
                conn.execute(f"DELETE FROM foundry_projects WHERE subscription_id IN ({ph})", sub_ids)
                conn.execute(f"DELETE FROM foundry_resources WHERE subscription_id IN ({ph})", sub_ids)
                conn.execute(f"DELETE FROM subscription_regional_quotas WHERE subscription_id IN ({ph})", sub_ids)
                conn.execute("DELETE FROM regional_quotas")
                conn.execute(
                    """
                    INSERT INTO regional_quotas (region, model_family, sku, total_tpm_k, used_tpm_k)
                    SELECT region, model_family, sku, SUM(total_tpm_k), SUM(used_tpm_k)
                    FROM subscription_regional_quotas
                    GROUP BY region, model_family, sku
                    """
                )
            conn.execute("DELETE FROM cloud_accounts WHERE id = ?", (account_id,))
            conn.execute("DELETE FROM subscription_registry WHERE account_id = ?", (account_id,))
        conn_cfg = self.db.get_setting("connection_settings") or {}
        if sub_ids and res_names:
            changed_cfg = False
            if conn_cfg.get("brain_resource_name") in res_names:
                conn_cfg["brain_resource_name"] = ""
                changed_cfg = True
            if conn_cfg.get("realtime_resource_name") in res_names:
                conn_cfg["realtime_resource_name"] = ""
                changed_cfg = True
            if changed_cfg:
                self.db.set_setting("connection_settings", conn_cfg)
        with self._lock:
            self._token_cache = {k: v for k, v in self._token_cache.items() if k[0] != account_id}
            self._device_flows.pop(account_id, None)
        if az_dir and "az-profiles" in az_dir:
            shutil.rmtree(az_dir, ignore_errors=True)
        return {"deleted": account_id}

    def start_isolated_device_login(self, account_id: str) -> dict[str, Any]:
        az_bin = self.az_manager.resolve_az_binary()
        if not az_bin:
            raise RuntimeError("本机尚未安装 Azure CLI，请先安装或使用 Service Principal 免 CLI 模式添加账号。")

        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM cloud_accounts WHERE id = ?", (account_id,)).fetchone()
            if not row:
                raise KeyError(f"Account {account_id} not found")
            acct = dict(row)

        env = os.environ.copy()
        if acct["auth_type"] == "isolated_az_profile" and acct["az_config_dir"]:
            Path(acct["az_config_dir"]).mkdir(parents=True, exist_ok=True)
            env["AZURE_CONFIG_DIR"] = acct["az_config_dir"]

        cloud_env = acct["cloud_env"]
        ready_evt = threading.Event()
        with self._lock:
            self._device_flows[account_id] = {
                "status": "awaiting_code",
                "user_code": None,
                "verification_url": self.get_cloud_endpoints(cloud_env)["device_login_url"],
                "message": "正在隔离环境中向 Entra ID 申请设备验证码（不覆盖本机默认 ~/.azure）...",
            }

        def _worker() -> None:
            try:
                if acct["auth_type"] == "isolated_az_profile":
                    subprocess.run([az_bin, "cloud", "set", "--name", cloud_env], env=env, capture_output=True, timeout=8, check=False)
                cmd = [az_bin, "login", "--use-device-code", "--output", "json"]
                if acct.get("tenant_id"):
                    cmd.extend(["--tenant", acct["tenant_id"]])
                proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                assert proc.stdout is not None
                for line in proc.stdout:
                    clean = line.strip()
                    if not clean:
                        continue
                    code_m = re.search(r"code\s+([A-Z0-9]{8,12})\s+to\s+authenticate", clean, re.IGNORECASE)
                    url_m = re.search(r"(https://[\w\./-]+devicelogin[\w\./-]*)", clean, re.IGNORECASE)
                    with self._lock:
                        if code_m:
                            self._device_flows[account_id]["user_code"] = code_m.group(1)
                            self._device_flows[account_id]["message"] = clean
                            ready_evt.set()
                        if url_m:
                            self._device_flows[account_id]["verification_url"] = url_m.group(1)
                rc = proc.wait(timeout=600)
                user_upn = ""
                if rc == 0:
                    show_p = subprocess.run([az_bin, "account", "show", "-o", "json"], env=env, capture_output=True, text=True, timeout=6, check=False)
                    if show_p.returncode == 0:
                        user_upn = (json.loads(show_p.stdout).get("user") or {}).get("name", "")
                    with self.db.connect() as c2:
                        c2.execute("UPDATE cloud_accounts SET user_principal = ? WHERE id = ?", (user_upn, account_id))
                with self._lock:
                    self._device_flows[account_id]["status"] = "authenticated" if rc == 0 else "failed"
                ready_evt.set()
            except Exception as exc:
                with self._lock:
                    self._device_flows[account_id]["status"] = "failed"
                    self._device_flows[account_id]["message"] = str(exc)
                ready_evt.set()

        threading.Thread(target=_worker, daemon=True).start()
        ready_evt.wait(timeout=4.5)
        return self._device_flows[account_id]

    def get_account_token(
        self,
        acct: dict[str, Any],
        scope_kind: str = "arm",
        *,
        subscription_id: str = "",
        tenant_override: str = "",
    ) -> str | None:
        endpoints = self.get_cloud_endpoints(acct.get("cloud_env", "AzureCloud"))
        if scope_kind == "arm":
            resource_url = endpoints["arm_base"]
        elif scope_kind == "vault":
            resource_url = endpoints["vault_scope"]
        else:
            resource_url = endpoints["cognitive_scope"]
        eff_tenant = (tenant_override or acct.get("tenant_id") or "").strip()
        cache_key = (acct["id"], f"{resource_url}|{eff_tenant}|{subscription_id}")

        now = time.monotonic()
        with self._lock:
            cached = self._token_cache.get(cache_key)
            if cached and cached[1] > now:
                return cached[0]

        auth_type = acct.get("auth_type", "host_az_cli")
        token: str | None = None
        expiry_epoch: float | None = None
        dec_secret = self.db.decrypt_secret(str(acct.get("client_secret") or ""))
        dec_bearer = self.db.decrypt_secret(str(acct.get("bearer_token") or ""))

        # Strict per-account credential isolation: each auth_type uses ONLY its own credential. On failure this
        # returns None — callers must never silently fall back to the host identity.
        if auth_type == "managed_identity":
            mi_client = str(acct.get("client_id") or "")
            token = fetch_imds_managed_identity_token(resource_url, client_id=mi_client)
            expiry_epoch = pop_imds_expiry_hint(resource_url, mi_client)
        elif auth_type == "service_principal" and eff_tenant and acct.get("client_id") and dec_secret:
            try:
                resp = httpx.post(
                    f"{endpoints['login_base']}/{eff_tenant}/oauth2/v2.0/token",
                    data={
                        "grant_type": "client_credentials",
                        "client_id": acct["client_id"],
                        "client_secret": dec_secret,
                        "scope": f"{resource_url.rstrip('/')}/.default",
                    },
                    timeout=8.0,
                )
                if resp.status_code == 200:
                    sp_body = resp.json()
                    token = sp_body.get("access_token")
                    expiry_epoch = parse_token_expiry_epoch(sp_body)
            except Exception:
                token = None
        elif auth_type == "bearer_token" and dec_bearer:
            token = dec_bearer.strip()
        elif auth_type in ("host_az_cli", "isolated_az_profile"):
            az_bin = self.az_manager.resolve_az_binary()
            if az_bin:
                env = os.environ.copy()
                if auth_type == "isolated_az_profile":
                    if not acct.get("az_config_dir") or not (Path(acct["az_config_dir"]) / "azureProfile.json").exists():
                        return None
                    env["AZURE_CONFIG_DIR"] = acct["az_config_dir"]
                try:
                    cmd = [az_bin, "account", "get-access-token", "--resource", resource_url, "--output", "json"]
                    if subscription_id:
                        cmd.extend(["--subscription", subscription_id])
                    elif eff_tenant:
                        cmd.extend(["--tenant", eff_tenant])
                    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=7, check=False)
                    if proc.returncode != 0 and subscription_id and eff_tenant:
                        proc = subprocess.run(
                            [az_bin, "account", "get-access-token", "--resource", resource_url, "--tenant", eff_tenant, "--output", "json"],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=7,
                            check=False,
                        )
                    if proc.returncode == 0:
                        az_body = json.loads(proc.stdout)
                        token = az_body.get("accessToken")
                        expiry_epoch = parse_token_expiry_epoch(az_body)
                except Exception:
                    token = None

        if token:
            deadline = compute_token_cache_deadline(expiry_epoch, now)
            if deadline > now:
                with self._lock:
                    self._token_cache[cache_key] = (token, deadline)
        return token

    # --- Architecture Blueprint, Meta-Cost Transparency & Explicit 3-Tier Consent Gate ---
    def get_consent_policy(self) -> dict[str, Any]:
        return self.db.get_setting("consent_policy")

    def update_consent_policy(self, req: ConsentPolicyUpdateRequest) -> dict[str, Any]:
        payload = {
            **req.model_dump(),
            "updated_at": utc_now_iso(),
        }
        return self.db.set_setting("consent_policy", payload)

    def get_architecture_and_cost_blueprint(self) -> dict[str, Any]:
        consent = self.get_consent_policy()
        with self.db.connect() as conn:
            res_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM foundry_resources").fetchone()["cnt"]
            gw_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM gateway_nodes").fetchone()["cnt"]
            acct_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM cloud_accounts WHERE enabled = 1").fetchone()["cnt"]

        daily_gb = float(consent.get("estimated_daily_log_gb", 0.5))
        la_monthly_usd = round(daily_gb * 30.0 * 2.50, 2) if consent.get("l2_log_analytics_ingestion") else 0.0
        ai_monthly_usd = round(daily_gb * 30.0 * 1.35, 2) if consent.get("l2_app_insights_prompt_trace") else 0.0
        monitor_monthly_usd = round(max(1, res_cnt) * 0.12, 2) if consent.get("l1_azure_monitor_metrics", True) else 0.0
        probe_monthly_usd = 1.50 if consent.get("l2_live_benchmark_probes") else 0.0
        sms_monthly_usd = 2.00 if consent.get("l2_sms_paid_channel") else 0.0
        total_meta_monthly = round(la_monthly_usd + ai_monthly_usd + monitor_monthly_usd + probe_monthly_usd + sms_monthly_usd, 2)

        components = [
            {
                "id": "comp-builtin-gw",
                "layer": "Data Plane · 数据面",
                "name": "Foundry Guard 内置流式网关 (:8787/v1) + SQLite WAL",
                "tech_stack": "FastAPI Async SSE Proxy · SHA-256 Virtual Keys · Sliding-Window 429 Limiter",
                "status": "enabled",
                "data_locality": "100% 本地/自托管服务器存储（敏感明文永不落库）",
                "azure_extra_cost": "$0.00 / 月（零云端附加费）",
                "monthly_est_usd": 0.0,
                "required_rbac": "Cognitive Services OpenAI User（仅转发模型请求时使用）",
            },
            {
                "id": "comp-ext-gw",
                "layer": "Data Plane · 数据面",
                "name": f"外部独立高并发网关集群 (已纳管 {gw_cnt} 个 LiteLLM / NewAPI)",
                "tech_stack": "Docker Compose · PostgreSQL 16 · Redis 7 · Active Log Poller + Webhook",
                "status": "enabled" if gw_cnt > 0 else "optional",
                "data_locality": "客户自有 Linux / macOS 节点",
                "azure_extra_cost": "$0.00 / 月（使用自有主机算力）",
                "monthly_est_usd": 0.0,
                "required_rbac": "无需额外 Azure 控制面权限",
            },
            {
                "id": "comp-arm-graph",
                "layer": "Control Plane · 控制面",
                "name": f"多账号/跨租户资产与配额引擎 ({acct_cnt} 个连接器在线)",
                "tech_stack": "Azure ARM REST API · Isolated AZURE_CONFIG_DIR · 5m SWR Cache",
                "status": "enabled" if consent.get("l1_read_only_inventory", True) else "disabled",
                "data_locality": "只读元数据缓存于本机 SQLite",
                "azure_extra_cost": "$0.00 / 月（Azure 管理面 API 免费）",
                "monthly_est_usd": 0.0,
                "required_rbac": "Reader（默认只读）；仅在创建部署/轮换密钥时需 Cognitive Services Contributor",
            },
            {
                "id": "comp-az-monitor",
                "layer": "Observability · 观测面",
                "name": "Azure Monitor 旁路直连指标同步",
                "tech_stack": "microsoft.insights/metrics (2021-05-01) · PT15M 增量去重",
                "status": "enabled" if consent.get("l1_azure_monitor_metrics", True) else "disabled",
                "data_locality": "仅拉取聚合请求数与 Token 计数（无对话正文）",
                "azure_extra_cost": f"极低（~$0.01/千次查询，当前 {res_cnt} 个资源约 ${monitor_monthly_usd:.2f}/月）",
                "monthly_est_usd": monitor_monthly_usd,
                "required_rbac": "Monitoring Reader",
            },
            {
                "id": "comp-log-analytics",
                "layer": "Observability · 观测面 (按量计费)",
                "name": "Diagnostic Settings → Log Analytics 审计仓",
                "tech_stack": "AzureDiagnostics · RequestResponse · AzureOpenAIRequestUsage (KQL)",
                "status": "enabled" if consent.get("l2_log_analytics_ingestion") else "consent_required",
                "data_locality": "存储于客户指定的 Azure Log Analytics Workspace",
                "azure_extra_cost": f"按摄入量计费（~$2.50/GB；按 {daily_gb}GB/天估算约 ${la_monthly_usd:.2f}/月）",
                "monthly_est_usd": la_monthly_usd,
                "required_rbac": "Monitoring Contributor（需 L2 显式授权确认后才允许开启）",
            },
            {
                "id": "comp-app-insights",
                "layer": "Observability · 观测面 (按量计费 + 隐私敏感)",
                "name": "Application Insights / OpenTelemetry 对话正文追踪",
                "tech_stack": "Foundry Tracing · GenAI Semantic Conventions · Span Content Recording",
                "status": "enabled" if consent.get("l2_app_insights_prompt_trace") else "consent_required",
                "data_locality": "包含完整 Prompt/Completion 文本，写入客户 App Insights",
                "azure_extra_cost": f"按遥测流量计费（约 ${ai_monthly_usd:.2f}/月）",
                "monthly_est_usd": ai_monthly_usd,
                "required_rbac": "Application Insights Component Contributor（需隐私合规签字确认）",
            },
        ]

        least_privilege_cli = (
            "# 1. 仅授予只读资产盘点与旁路指标监控权限（零写风险、推荐安全团队优先审批）\n"
            'az role assignment create --assignee "<PRINCIPAL_OR_SP_APP_ID>" --role "Reader" --scope "/subscriptions/<SUBSCRIPTION_ID>"\n'
            'az role assignment create --assignee "<PRINCIPAL_OR_SP_APP_ID>" --role "Monitoring Reader" --scope "/subscriptions/<SUBSCRIPTION_ID>"\n\n'
            "# 2. 授予网关数据面免密推理权限（仅允许调用模型，禁止修改/删除云资源）\n"
            'az role assignment create --assignee "<PRINCIPAL_OR_SP_APP_ID>" --role "Cognitive Services OpenAI User" \\\n'
            '  --scope "/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/<RG>/providers/Microsoft.CognitiveServices/accounts/<FOUNDRY_NAME>"'
        )

        return {
            "consent": consent,
            "governance_stage": self.db.get_setting("governance_stage"),
            "four_layer_telemetry": self.db.get_four_layer_telemetry_summary(),
            "estimated_monthly_meta_cost_usd": total_meta_monthly,
            "components": components,
            "least_privilege_cli_script": least_privilege_cli,
        }
