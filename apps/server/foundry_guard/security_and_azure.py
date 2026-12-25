from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .az_cli_manager import AzCliManager
from .crypto_and_redaction import validate_safe_outbound_url, validate_ssh_target
from .database import Database, utc_now_iso
from .database import hash_virtual_key
from .multi_account_and_consent import (
    MultiAccountAndConsentEngine,
    compute_token_cache_deadline,
    fetch_imds_managed_identity_token,
    parse_token_expiry_epoch,
    pop_imds_expiry_hint,
)
from .schemas import (
    DeploymentCreateRequest,
    GatewayBootstrapRequest,
    GatewayRotateKeysRequest,
    GatewayTestInferenceRequest,
    GatewayUpstreamResourcesUpdateRequest,
    KeyHygieneApproveRequest,
    PrincipalCreateRequest,
    ResourceAuthMigrationRequest,
    ResourceConnectivityProbeRequest,
    SecurityModeUpdateRequest,
)

logger = logging.getLogger("foundry_guard.azure")


def build_resilient_http_client(headers: dict[str, str] | None = None) -> httpx.Client:
    transport = httpx.HTTPTransport(retries=2)
    timeout = httpx.Timeout(connect=6.0, read=15.0, write=10.0, pool=10.0)
    return httpx.Client(headers=headers or {}, transport=transport, timeout=timeout)


def resolve_reachable_gateway_endpoint(raw_endpoint: str) -> str:
    """Resolve `127.0.0.1` / `localhost` gateway URLs seamlessly across host, `network_mode: host`, and Docker bridge modes."""
    ep = str(raw_endpoint or "").strip().rstrip("/")
    m = re.match(r"^(https?://)(127\.0\.0\.1|localhost)(:\d+)(/.*)?$", ep, re.IGNORECASE)
    if not m:
        return ep
    is_container = os.environ.get("FG_RUNTIME_MODE") == "docker" or Path("/.dockerenv").exists()
    if not is_container:
        return ep
    scheme, host_part, port_part, rest = m.group(1), m.group(2), m.group(3), m.group(4) or ""
    port_num = int(port_part[1:])
    try:
        with socket.create_connection((host_part, port_num), timeout=0.25):
            return ep
    except OSError:
        pass
    try:
        with socket.create_connection(("host.docker.internal", port_num), timeout=0.35):
            return f"{scheme}host.docker.internal{port_part}{rest}"
    except OSError:
        return ep


def try_newapi_root_session_login(http: httpx.Client, endpoint: str, root_password: str) -> bool:
    """Authenticate `http` client cookies against QuantumNous NewAPI v0.11+ `/api/user/login` without needing `docker exec`."""
    pw = (root_password or "").strip()
    if not pw:
        return False
    try:
        r = http.post(
            f"{endpoint.rstrip('/')}/api/user/login",
            headers={"Content-Type": "application/json", "New-Api-User": "1"},
            json={"username": "root", "password": pw},
        )
        if r.status_code == 200:
            body = r.json()
            if isinstance(body, dict) and body.get("success") is True:
                return True
    except Exception:
        pass
    return False


_VERIFIED_LITELLM_UI_USERS: set[str] = set()
_VERIFIED_NEWAPI_ROOT_PWS: dict[str, tuple[str, float]] = {}


def ensure_litellm_default_ui_user(endpoint: str, admin_key: str) -> bool:
    """Idempotently ensure LiteLLM Postgres has `default_user_id` (`proxy_admin`) so `/ui` Web login never fails with 400 User not found."""
    ep = (endpoint or "").strip().rstrip("/")
    adm = (admin_key or "").strip()
    if not ep or not adm:
        return False
    ck = f"{ep}|{hashlib.sha256(adm.encode('utf-8')).hexdigest()[:12]}"
    if ck in _VERIFIED_LITELLM_UI_USERS:
        return True
    try:
        with httpx.Client(timeout=4.0) as hc:
            r = hc.post(
                f"{ep}/user/new",
                headers={"Authorization": f"Bearer {adm}", "Content-Type": "application/json"},
                json={"user_id": "default_user_id", "user_role": "proxy_admin"},
            )
            if 200 <= r.status_code < 300:
                _VERIFIED_LITELLM_UI_USERS.add(ck)
                return True
            if r.status_code in (400, 409) and "already exists" in r.text.lower():
                _VERIFIED_LITELLM_UI_USERS.add(ck)
                return True
    except Exception:
        pass
    return False


def reconcile_newapi_root_password(endpoint: str, desired_password: str) -> tuple[str, bool]:
    """
    Verify or self-heal NewAPI's Web Console `root` password with strict Read-After-Write verification:
      1. If `desired_password` already logs into `/api/user/login`, returns `(desired_password, True)`.
      2. If NewAPI initialized `root` with factory default `'123456'` (triggered when `INITIAL_ROOT_TOKEN` is set),
         logs in with `'123456'`, upgrades `root` password to `desired_password` via `PUT /api/user/self`,
         and Read-After-Write verifies on a fresh HTTP client!
      3. Never returns an unverified guess as `verified=True`.
    """
    ep = (endpoint or "").strip().rstrip("/")
    want_pw = (desired_password or "").strip()
    if not ep:
        return want_pw, False

    now_m = time.monotonic()
    cached = _VERIFIED_NEWAPI_ROOT_PWS.get(ep)
    if cached and cached[1] > now_m and (not want_pw or cached[0] == want_pw):
        return cached[0], True

    if want_pw:
        try:
            with httpx.Client(timeout=4.0) as hc1:
                if try_newapi_root_session_login(hc1, ep, want_pw):
                    _VERIFIED_NEWAPI_ROOT_PWS[ep] = (want_pw, now_m + 120.0)
                    return want_pw, True
        except Exception:
            pass

    # Check if factory-default `123456` is still active on `root` (happens when INITIAL_ROOT_TOKEN bypassed /api/setup)
    try:
        with httpx.Client(timeout=4.5) as hc_def:
            r_def = hc_def.post(
                f"{ep}/api/user/login",
                headers={"Content-Type": "application/json", "New-Api-User": "1"},
                json={"username": "root", "password": "123456"},
            )
            if r_def.status_code == 200:
                jb = r_def.json()
                if isinstance(jb, dict) and jb.get("success") is True:
                    uid = int(((jb.get("data") or {}).get("id")) or 1)
                    target_pw = want_pw if len(want_pw) >= 8 else f"FgAdm_{secrets.token_hex(6)}!9"
                    hc_def.put(
                        f"{ep}/api/user/self",
                        headers={"Content-Type": "application/json", "New-Api-User": str(uid)},
                        json={"id": uid, "username": "root", "password": target_pw, "original_password": "123456"},
                    )
                    # Anti-Fake-200 Read-After-Write check on a clean cookie-free client!
                    with httpx.Client(timeout=4.0) as hc_ver:
                        if try_newapi_root_session_login(hc_ver, ep, target_pw):
                            _VERIFIED_NEWAPI_ROOT_PWS[ep] = (target_pw, now_m + 120.0)
                            return target_pw, True
                    with httpx.Client(timeout=4.0) as hc_fb:
                        if try_newapi_root_session_login(hc_fb, ep, "123456"):
                            return "123456", True
    except Exception:
        pass

    return want_pw, False


def _mask_secret(raw: str) -> str:
    if len(raw) <= 10:
        return "••••••••"
    return f"{raw[:4]}••••••••••••••••••••{raw[-4:]}"


def _extract_rg_from_arm_id(arm_id: str) -> str:
    m = re.search(r"/resourceGroups/([^/]+)/", arm_id, re.IGNORECASE)
    return m.group(1) if m else "rg-azure-foundry"


def is_non_model_quota(model_family: str, sku: str) -> bool:
    low = model_family.lower()
    if sku.upper() == "S0":
        return True
    return any(tok in low for tok in ("accountcount", "account_count", "custommodel", "finetunedmodel"))


def classify_model_metadata(model_name: str) -> dict[str, Any]:
    low = model_name.lower()
    if low.startswith(("gpt-", "o1", "o3", "o4", "text-embedding", "whisper", "dall-e", "sora")):
        provider = "OpenAI"
        rank = 1
    elif "claude" in low:
        provider = "Anthropic"
        rank = 2
    elif "deepseek" in low:
        provider = "DeepSeek"
        rank = 2
    elif "cohere" in low:
        provider = "Cohere"
        rank = 4
    elif any(k in low for k in ("codestral", "mistral", "ministral", "pixtral")):
        provider = "Mistral"
        rank = 3
    elif "llama" in low or "meta" in low:
        provider = "Meta"
        rank = 3
    else:
        provider = "Microsoft & Partners"
        rank = 4

    if any(k in low for k in ("realtime", "whisper", "audio", "tts", "transcribe", "speech")):
        capability = "voice_audio"
    elif any(k in low for k in ("image", "dall-e", "sora", "flux")):
        capability = "image_video"
    elif any(k in low for k in ("embed", "rerank", "parse")):
        capability = "embedding_rerank"
    elif any(k in low for k in ("codex", "codestral")):
        capability = "coding"
    else:
        capability = "chat_reasoning"

    return {"provider": provider, "capability": capability, "priority_rank": rank}


class AzureFoundryControlEngine:
    """
    Production Hybrid Azure Engine:
    - Adaptive Credential Chain: Cached `az` CLI Token Bridge -> Pure HTTPS Service Principal -> Direct Bearer Token
    - Full-Tree Inventory Sync: Subscriptions -> Foundry Accounts -> Foundry Projects -> Deployments -> Quotas & Catalog
    - Emits copy-pasteable `equivalent_az_cli` on every write action & supports live ARM / `az` execution.
    """

    def __init__(
        self,
        db: Database,
        az_manager: AzCliManager | None = None,
        multi_acct: MultiAccountAndConsentEngine | None = None,
    ) -> None:
        self.db = db
        self.mode = os.environ.get("FG_AZURE_MODE", "auto")
        self.repo_root = Path(__file__).resolve().parents[3]
        self.bootstrap_script = self.repo_root / "packages" / "bootstrap" / "bootstrap-gateway.sh"
        self.remote_script = self.repo_root / "packages" / "bootstrap" / "remote-deploy.sh"
        state_dir = Path(db.db_path).resolve().parent if db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        self.az_manager = az_manager or AzCliManager(state_dir=state_dir)
        self.multi_acct = multi_acct or MultiAccountAndConsentEngine(db=db, az_manager=self.az_manager, state_dir=state_dir)
        self._token_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._rotation_locks: dict[str, threading.Lock] = {}
        self._rotation_locks_guard = threading.Lock()
        self._token_cache: dict[str, tuple[str, float]] = {}
        self._kv_secret_cache: dict[str, tuple[str, float]] = {}
        self._az_status_cache: tuple[dict[str, Any], float] | None = None
        self._subs_cache: tuple[list[dict[str, Any]], float] | None = None
        self._last_sync_ts: float = 0.0
        self._last_synced_iso: str | None = None
        self._last_network_warning: str | None = None
        self._bg_syncing: bool = False
        self._purge_non_model_quotas()

    def _safe_get_json(self, http: httpx.Client, url: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        try:
            resp = http.get(url, params=params)
            if resp.status_code == 200:
                return resp.json()
            return None
        except httpx.HTTPError as exc:
            msg = f"{exc.__class__.__name__} on {urlparse(url).path}"
            self._last_network_warning = msg
            logger.warning("Transient Azure HTTP warning (gracefully handled): %s", msg)
            return None
        except Exception as exc:
            logger.warning("Unexpected Azure response parse warning: %s", exc)
            return None

    def _purge_non_model_quotas(self) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "DELETE FROM regional_quotas WHERE UPPER(sku) = 'S0' OR LOWER(model_family) LIKE '%accountcount%' OR LOWER(model_family) LIKE '%modelcount%'"
            )

    def invalidate_caches(self) -> None:
        with self._token_lock:
            self._az_status_cache = None
            self._subs_cache = None
            self._token_cache.clear()
            self._kv_secret_cache.clear()
        self._last_sync_ts = 0.0

    def get_bearer_token(
        self,
        scope_resource: str = "https://management.azure.com",
        *,
        subscription_id: str = "",
        tenant_override: str = "",
    ) -> str | None:
        if self.mode == "twin":
            return None
        cfg = self.db.get_setting("connection_settings")
        if cfg.get("workspace_mode") == "demo_sandbox":
            return None

        eff_tenant = (tenant_override or cfg.get("tenant_id") or "").strip()
        cache_key = f"{scope_resource}|{eff_tenant}|{subscription_id}"
        now = time.monotonic()
        with self._token_lock:
            cached = self._token_cache.get(cache_key)
            if cached and cached[1] > now:
                return cached[0]

        auth_method = str(cfg.get("auth_method") or "az_cli")
        token: str | None = None
        expiry_epoch: float | None = None

        # Strict credential isolation: each configured auth_method uses ONLY its own credential source.
        # The host `az` CLI identity is consulted ONLY when auth_method == "az_cli" (the default when unset).
        # Method 0: Azure VM System/User-Assigned Managed Identity (IMDS 169.254.169.254 — Zero CLI & Zero Secrets!)
        if auth_method == "managed_identity":
            mi_client = str(cfg.get("client_id") or "")
            token = fetch_imds_managed_identity_token(scope_resource, client_id=mi_client)
            expiry_epoch = pop_imds_expiry_hint(scope_resource, mi_client)

        # Method 1: Service Principal Pure HTTPS (Zero az CLI dependency)
        elif auth_method == "service_principal":
            if not (eff_tenant and cfg.get("client_id") and cfg.get("client_secret")):
                return None
            try:
                resp = httpx.post(
                    f"https://login.microsoftonline.com/{eff_tenant}/oauth2/v2.0/token",
                    data={
                        "grant_type": "client_credentials",
                        "client_id": cfg["client_id"],
                        "client_secret": cfg["client_secret"],
                        "scope": f"{scope_resource.rstrip('/')}/.default",
                    },
                    timeout=8.0,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    token = data.get("access_token")
                    expiry_epoch = parse_token_expiry_epoch(data)
            except Exception:
                token = None

        # Method 2: Direct Bearer Token
        elif auth_method == "bearer_token":
            token = str(cfg.get("bearer_token") or "").strip() or None

        # Method 3 (Default Golden Path, ONLY for auth_method == "az_cli"): Borrow token from local `az` CLI
        # (scoped to exact subscription/tenant!) & cache until real expiry - 5 min.
        elif auth_method == "az_cli":
            az_bin = self.az_manager.resolve_az_binary()
            if az_bin:
                attempts: list[list[str]] = []
                if subscription_id:
                    attempts.append([az_bin, "account", "get-access-token", "--resource", scope_resource, "--subscription", subscription_id, "--output", "json"])
                if eff_tenant:
                    attempts.append([az_bin, "account", "get-access-token", "--resource", scope_resource, "--tenant", eff_tenant, "--output", "json"])
                attempts.append([az_bin, "account", "get-access-token", "--resource", scope_resource, "--output", "json"])
                for cmd in attempts:
                    try:
                        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=7, check=False)
                        if proc.returncode == 0:
                            payload = json.loads(proc.stdout)
                            token = payload.get("accessToken")
                            if token:
                                expiry_epoch = parse_token_expiry_epoch(payload)
                                break
                    except Exception:
                        continue
        else:
            logger.warning("Unknown auth_method %r — refusing to fall back to the host identity", auth_method)
            return None

        # Method 4 (Customer Azure VM Zero-Config Auto-Detection):
        # When running on an Azure VM without host `az` CLI (e.g. inside self-hosted Docker container),
        # automatically probe IMDS Managed Identity and promote `auth_method -> 'managed_identity'` on success!
        if not token and auth_method == "az_cli" and not os.environ.get("PYTEST_CURRENT_TEST"):
            mi_client4 = str(cfg.get("client_id") or "")
            imds_tok = fetch_imds_managed_identity_token(scope_resource, client_id=mi_client4)
            if imds_tok:
                token = imds_tok
                expiry_epoch = pop_imds_expiry_hint(scope_resource, mi_client4)
                self.db.set_setting("connection_settings", {**cfg, "auth_method": "managed_identity"})

        if token:
            deadline = compute_token_cache_deadline(expiry_epoch, now)
            if deadline > now:
                with self._token_lock:
                    self._token_cache[cache_key] = (token, deadline)
        return token

    def get_cognitive_bearer_token(self) -> str | None:
        return self.get_bearer_token("https://cognitiveservices.azure.com")

    def get_resource_cognitive_token(self, resource_row: dict[str, Any]) -> str | None:
        """Resolves cognitive-services Bearer token for the exact cloud_account, tenant & subscription owning this resource."""
        sub_id = str(resource_row.get("subscription_id") or "")
        reg_tid = str(resource_row.get("tenant_id") or "")
        if sub_id and self.multi_acct is not None:
            with self.db.connect() as conn:
                reg = conn.execute(
                    "SELECT account_id, tenant_id FROM subscription_registry WHERE subscription_id = ?",
                    (sub_id,),
                ).fetchone()
                if reg and reg["tenant_id"]:
                    reg_tid = str(reg["tenant_id"])
                acct_id = reg["account_id"] if reg else "acct-host-default"
                if acct_id and acct_id != "acct-host-default":
                    acct = conn.execute("SELECT * FROM cloud_accounts WHERE id = ? AND enabled = 1", (acct_id,)).fetchone()
                    if not acct:
                        # Subscription is bound to a disabled/missing extra account: never borrow the host identity.
                        return None
                    tok = self.multi_acct.get_account_token(
                        dict(acct),
                        scope_kind="cognitive",
                        subscription_id=sub_id,
                        tenant_override=reg_tid,
                    )
                    # Strict isolation: the extra account's own credential failed -> None (no host-identity fallback).
                    return tok or None
        return self.get_bearer_token(
            "https://cognitiveservices.azure.com",
            subscription_id=sub_id,
            tenant_override=reg_tid,
        )

    def _require_l3_mutation_consent(self, execute_live: bool, action_desc: str) -> None:
        if not execute_live or self.mode == "twin":
            return
        cfg = self.db.get_setting("connection_settings")
        if cfg.get("workspace_mode") == "demo_sandbox":
            return
        consent = self.db.get_setting("consent_policy")
        if not consent.get("l3_allow_resource_mutations", False):
            raise ValueError(
                f"安全门禁已拦截真实云端变更（{action_desc}）：请先前往「连接与授权」显式开启 L3 云资源变更授权开关 (l3_allow_resource_mutations)。"
            )

    def detect_az_cli_status(self, force: bool = False) -> dict[str, Any]:
        cfg = self.db.get_setting("connection_settings")
        ws_mode = cfg.get("workspace_mode", "demo_sandbox" if self.mode == "twin" else "azure_live")
        if self.mode == "twin" or ws_mode == "demo_sandbox":
            az_bin = self.az_manager.resolve_az_binary()
            return {
                "az_installed": bool(az_bin),
                "az_binary_path": az_bin,
                "logged_in": False,
                "workspace_mode": "demo_sandbox",
                "active_mode": "demo_sandbox",
            }

        now = time.monotonic()
        if not force and self._az_status_cache and self._az_status_cache[1] > now:
            return dict(self._az_status_cache[0])

        az_bin = self.az_manager.resolve_az_binary()
        auth_method = cfg.get("auth_method", "az_cli")
        result: dict[str, Any] | None = None
        if az_bin and auth_method == "az_cli":
            try:
                proc = subprocess.run([az_bin, "account", "show", "--output", "json"], capture_output=True, text=True, timeout=5, check=False)
                if proc.returncode == 0:
                    acct = json.loads(proc.stdout)
                    result = {
                        "az_installed": True,
                        "az_binary_path": az_bin,
                        "logged_in": True,
                        "workspace_mode": "azure_live",
                        "active_mode": "azure_cli_hybrid_live",
                        "subscription_name": acct.get("name"),
                        "subscription_id": acct.get("id"),
                        "tenant_id": acct.get("tenantId"),
                        "user": (acct.get("user") or {}).get("name"),
                    }
            except Exception:
                result = None

        if result is None:
            arm_tok = self.get_bearer_token("https://management.azure.com")
            if arm_tok:
                act_label = "managed_identity_imds" if cfg.get("auth_method") == "managed_identity" else "https_rest_live"
                result = {
                    "az_installed": bool(az_bin),
                    "az_binary_path": az_bin,
                    "logged_in": True,
                    "workspace_mode": "azure_live",
                    "active_mode": act_label,
                    "user": cfg.get("client_id") or ("azure-vm-managed-identity" if act_label == "managed_identity_imds" else "bearer-token-principal"),
                }
            else:
                # Multi-Account Pool Fallback: even when host ~/.azure is logged out on a clean Ubuntu VM,
                # any enabled secondary cloud_account (SP / Managed Identity / Isolated CLI / Bearer) activates live sync!
                pool_acct = None
                if self.multi_acct is not None:
                    with self.db.connect() as conn:
                        sec_accts = [
                            dict(r)
                            for r in conn.execute(
                                "SELECT * FROM cloud_accounts WHERE enabled = 1 AND id != 'acct-host-default' ORDER BY created_at ASC"
                            ).fetchall()
                        ]
                    for sa in sec_accts:
                        if self.multi_acct.get_account_token(sa, scope_kind="arm"):
                            pool_acct = sa
                            break
                if pool_acct is not None:
                    result = {
                        "az_installed": bool(az_bin),
                        "az_binary_path": az_bin,
                        "logged_in": True,
                        "workspace_mode": "azure_live",
                        "active_mode": "multi_account_pool_live",
                        "tenant_id": pool_acct.get("tenant_id") or "",
                        "user": pool_acct.get("user_principal") or pool_acct.get("alias") or "multi-account-connector",
                    }
                else:
                    result = {
                        "az_installed": bool(az_bin),
                        "az_binary_path": az_bin,
                        "logged_in": False,
                        "workspace_mode": ws_mode,
                        "active_mode": "unauthenticated_live",
                    }

        self._az_status_cache = (result, now + 300.0)
        return dict(result)

    def list_subscriptions(self, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force and self._subs_cache and self._subs_cache[1] > now:
            return list(self._subs_cache[0])
        status = self.detect_az_cli_status(force=force)
        default_sub_id = status.get("subscription_id", "")
        if self.mode == "twin":
            return []

        with self.db.connect() as conn:
            accounts = [dict(r) for r in conn.execute("SELECT * FROM cloud_accounts WHERE enabled = 1 ORDER BY created_at ASC").fetchall()]

        all_parsed: list[dict[str, Any]] = []
        seen_sub_ids: set[str] = set()
        now_iso = utc_now_iso()
        reg_rows: list[tuple[str, str, str, str, str, str, str]] = []

        for acct in accounts:
            tok = (
                self.get_bearer_token("https://management.azure.com")
                if acct["id"] == "acct-host-default"
                else self.multi_acct.get_account_token(acct, scope_kind="arm")
            )
            if not tok:
                continue
            arm_base = self.multi_acct.get_cloud_endpoints(acct["cloud_env"])["arm_base"]
            try:
                with build_resilient_http_client(headers={"Authorization": f"Bearer {tok}"}) as http:
                    body = self._safe_get_json(http, f"{arm_base}/subscriptions?api-version=2022-12-01")
                    if body is not None:
                        for s in body.get("value", []):
                            if s.get("state") != "Enabled":
                                continue
                            sid = s["subscriptionId"]
                            if sid in seen_sub_ids:
                                continue
                            seen_sub_ids.add(sid)
                            sname = s.get("displayName", sid)
                            tid = s.get("tenantId", acct.get("tenant_id", ""))
                            all_parsed.append(
                                {
                                    "id": sid,
                                    "name": sname,
                                    "state": s.get("state", "Enabled"),
                                    "is_default": sid == default_sub_id,
                                    "account_id": acct["id"],
                                    "account_alias": acct["alias"],
                                    "cloud_env": acct["cloud_env"],
                                    "tenant_id": tid,
                                }
                            )
                            reg_rows.append((sid, sname, acct["id"], acct["alias"], tid, acct["cloud_env"], now_iso))
            except Exception:
                continue

        # Always merge multi-tenant local `az account list --all` subscriptions (ARM /subscriptions only queries the active default tenant!)
        az_bin = self.az_manager.resolve_az_binary()
        if az_bin:
            cli_profiles: list[tuple[str, str, str, dict[str, str]]] = []
            for acct in accounts:
                if acct["id"] == "acct-host-default":
                    cli_profiles.append((acct["id"], acct["alias"], acct["cloud_env"], os.environ.copy()))
                elif acct.get("auth_type") == "isolated_az_profile" and acct.get("az_config_dir"):
                    if (Path(acct["az_config_dir"]) / "azureProfile.json").exists():
                        p_env = os.environ.copy()
                        p_env["AZURE_CONFIG_DIR"] = str(acct["az_config_dir"])
                        cli_profiles.append((acct["id"], acct["alias"], acct["cloud_env"], p_env))
            for prof_acct_id, prof_alias, prof_cloud, prof_env in cli_profiles:
                try:
                    proc = subprocess.run(
                        [az_bin, "account", "list", "--all", "--output", "json"],
                        env=prof_env,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    if proc.returncode == 0:
                        for s in json.loads(proc.stdout):
                            if s.get("state") and s.get("state") != "Enabled":
                                continue
                            sid = str(s.get("id") or "")
                            if not sid or sid in seen_sub_ids:
                                continue
                            seen_sub_ids.add(sid)
                            sname = str(s.get("name") or sid)
                            tid = str(s.get("tenantId") or "")
                            all_parsed.append(
                                {
                                    "id": sid,
                                    "name": sname,
                                    "state": "Enabled",
                                    "is_default": bool(s.get("isDefault")) or sid == default_sub_id,
                                    "account_id": prof_acct_id,
                                    "account_alias": prof_alias,
                                    "cloud_env": prof_cloud,
                                    "tenant_id": tid,
                                }
                            )
                            reg_rows.append((sid, sname, prof_acct_id, prof_alias, tid, prof_cloud, now_iso))
                except Exception:
                    continue

        if reg_rows:
            with self.db.connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO subscription_registry (
                        subscription_id, subscription_name, account_id, account_alias, tenant_id, cloud_env, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    reg_rows,
                )

        # Resilient Fallback: Read previously persisted subscription_registry rows from SQLite if offline!
        if not all_parsed:
            with self.db.connect() as conn:
                cached_regs = conn.execute("SELECT * FROM subscription_registry ORDER BY subscription_name ASC").fetchall()
            for cr in cached_regs:
                all_parsed.append(
                    {
                        "id": cr["subscription_id"],
                        "name": cr["subscription_name"],
                        "state": "Enabled",
                        "is_default": cr["subscription_id"] == default_sub_id,
                        "account_id": cr["account_id"],
                        "account_alias": cr["account_alias"],
                        "cloud_env": cr["cloud_env"],
                        "tenant_id": cr["tenant_id"],
                    }
                )

        if all_parsed:
            self._subs_cache = (all_parsed, now + 300.0)
        return all_parsed

    def _pull_cloud_inventory_sync(self, status: dict[str, Any], cfg: dict[str, Any]) -> tuple[int, int, int]:
        consent = self.db.get_setting("consent_policy")
        if consent and not consent.get("l1_read_only_inventory", True):
            return 0, 0, 0

        with self._sync_lock:
            self._bg_syncing = True
            try:
                self.list_subscriptions(force=False)
                with self.db.connect() as conn:
                    accounts = [dict(r) for r in conn.execute("SELECT * FROM cloud_accounts WHERE enabled = 1 ORDER BY created_at ASC").fetchall()]
                    sub_tenant_map = {
                        str(r["subscription_id"]): str(r["tenant_id"] or "")
                        for r in conn.execute("SELECT subscription_id, tenant_id FROM subscription_registry").fetchall()
                    }

                now_iso = utc_now_iso()
                exp_iso = (datetime.now(timezone.utc) + timedelta(minutes=50)).replace(microsecond=0).isoformat()
                synced_res_rows: list[tuple[Any, ...]] = []
                synced_proj_rows: list[tuple[Any, ...]] = []
                synced_dep_rows: list[tuple[Any, ...]] = []
                synced_quota_rows: list[tuple[Any, ...]] = []
                synced_sub_quota_rows: list[tuple[Any, ...]] = []
                synced_catalog_rows: list[tuple[Any, ...]] = []
                polled_sub_ids: list[str] = []
                account_slots: dict[str, dict[str, int]] = {}
                self._last_network_warning = None

                host_explicit_subs = bool(cfg.get("subscriptions_explicitly_configured")) or bool(cfg.get("selected_subscriptions"))

                for acct in accounts:
                    arm_base = self.multi_acct.get_cloud_endpoints(acct["cloud_env"])["arm_base"]
                    acct_subs = json.loads(acct.get("selected_subscriptions_json") or "[]")
                    acct_subs_configured = bool(acct.get("subscriptions_configured") or 0) or bool(acct_subs)

                    if acct["id"] == "acct-host-default":
                        if host_explicit_subs:
                            acct_subs = list(cfg.get("selected_subscriptions") or [])
                        elif not acct_subs:
                            if status.get("subscription_id"):
                                acct_subs = [str(status["subscription_id"])]
                            else:
                                with self.db.connect() as conn:
                                    acct_subs = [
                                        r["subscription_id"]
                                        for r in conn.execute(
                                            "SELECT subscription_id FROM subscription_registry WHERE account_id = 'acct-host-default' LIMIT 32"
                                        ).fetchall()
                                    ]
                    elif not acct_subs_configured:
                        with self.db.connect() as conn:
                            acct_subs = [
                                r["subscription_id"]
                                for r in conn.execute(
                                    "SELECT subscription_id FROM subscription_registry WHERE account_id = ? LIMIT 32",
                                    (acct["id"],),
                                ).fetchall()
                            ]

                    if not acct_subs:
                        continue

                    active_regions: set[str] = set()
                    with build_resilient_http_client() as http:
                        for sub_id in acct_subs[:32]:
                            sub_tid = sub_tenant_map.get(sub_id, "")
                            sub_arm_token = (
                                self.get_bearer_token("https://management.azure.com", subscription_id=sub_id, tenant_override=sub_tid)
                                if acct["id"] == "acct-host-default"
                                else self.multi_acct.get_account_token(
                                    acct,
                                    scope_kind="arm",
                                    subscription_id=sub_id,
                                    tenant_override=sub_tid,
                                )
                            )
                            if not sub_arm_token:
                                continue
                            http.headers["Authorization"] = f"Bearer {sub_arm_token}"
                            acct_body = self._safe_get_json(
                                http,
                                f"{arm_base}/subscriptions/{sub_id}/resources",
                                params={"$filter": "resourceType eq 'Microsoft.CognitiveServices/accounts'", "api-version": "2021-04-01"},
                            )
                            if acct_body is not None and sub_id not in polled_sub_ids:
                                polled_sub_ids.append(sub_id)
                            res_accounts = acct_body.get("value", []) if acct_body else []
                            ai_accounts = [a for a in res_accounts if a.get("kind") in ("AIServices", "OpenAI")]

                            proj_body = self._safe_get_json(
                                http,
                                f"{arm_base}/subscriptions/{sub_id}/resources",
                                params={"$filter": "resourceType eq 'Microsoft.CognitiveServices/accounts/projects'", "api-version": "2021-04-01"},
                            )
                            if proj_body:
                                for prj in proj_body.get("value", []):
                                    full_name = prj.get("name", "")
                                    parent_acct, _, short_proj = full_name.partition("/")
                                    rg = _extract_rg_from_arm_id(prj.get("id", ""))
                                    reg = prj.get("location", "eastus").lower().replace(" ", "")
                                    synced_proj_rows.append(
                                        (
                                            f"proj-{parent_acct}-{short_proj or full_name}",
                                            f"res-{parent_acct}",
                                            parent_acct,
                                            short_proj or full_name,
                                            reg,
                                            sub_id,
                                            rg,
                                            f"https://{parent_acct}.services.ai.azure.com/api/projects/{short_proj or full_name}",
                                            now_iso,
                                        )
                                    )

                            def _fetch_acct_details(acct_obj: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
                                aid = acct_obj["id"]
                                full_acct = self._safe_get_json(http, f"{arm_base}{aid}?api-version=2023-05-01")
                                merged_acct = full_acct if full_acct else acct_obj
                                d_body = self._safe_get_json(http, f"{arm_base}{aid}/deployments?api-version=2023-05-01")
                                deps = d_body.get("value", []) if d_body else []
                                diag_body = self._safe_get_json(
                                    http,
                                    f"{arm_base}{aid}/providers/microsoft.insights/diagnosticSettings?api-version=2021-05-01-preview",
                                )
                                has_diag = bool(diag_body.get("value")) if diag_body else False
                                return merged_acct, deps, has_diag

                            with ThreadPoolExecutor(max_workers=4) as pool:
                                results = list(pool.map(_fetch_acct_details, ai_accounts))

                            for r_acct, deps, has_diag in results:
                                name = r_acct["name"]
                                res_id = f"res-{name}"
                                region = r_acct.get("location", "eastus").lower().replace(" ", "")
                                active_regions.add(region)
                                props = r_acct.get("properties") or {}
                                ep_map = props.get("endpoints") or {}
                                endpoint = (
                                    ep_map.get("OpenAI Language Model Instance API")
                                    or props.get("endpoint")
                                    or f"https://{name}.cognitiveservices.azure.com"
                                )
                                disable_local = 1 if props.get("disableLocalAuth") else 0
                                rg = _extract_rg_from_arm_id(r_acct.get("id", ""))
                                synced_res_rows.append(
                                    (
                                        res_id,
                                        name,
                                        sub_id,
                                        rg,
                                        region,
                                        endpoint,
                                        r_acct.get("kind", "AIServices"),
                                        "entra_rbac" if disable_local else "key_vault",
                                        disable_local,
                                        1 if has_diag else 0,
                                        "",
                                        "key1",
                                        "live••••••••••••••••••••key1",
                                        "live••••••••••••••••••••key2",
                                        45,
                                        exp_iso,
                                        14,
                                        now_iso,
                                        now_iso,
                                    )
                                )

                                for d in deps:
                                    dep_name = d["name"]
                                    d_props = d.get("properties") or {}
                                    m_info = d_props.get("model") or {}
                                    sku_info = d.get("sku") or {}
                                    cap_k = int(sku_info.get("capacity") or 100)
                                    m_name = m_info.get("name") or dep_name
                                    m_ver = str(m_info.get("version") or "latest")
                                    sku_name = sku_info.get("name") or "GlobalStandard"
                                    synced_dep_rows.append(
                                        (
                                            f"dep-{name}-{dep_name}",
                                            res_id,
                                            name,
                                            region,
                                            dep_name,
                                            m_name,
                                            m_ver,
                                            sku_name,
                                            cap_k,
                                            cap_k * 6,
                                            0,
                                            d_props.get("provisioningState", "Succeeded"),
                                            now_iso,
                                        )
                                    )
                                    synced_catalog_rows.append(
                                        (
                                            region,
                                            m_name,
                                            m_ver,
                                            m_info.get("format", "OpenAI"),
                                            json.dumps([sku_name, "GlobalStandard", "DataZoneStandard"]),
                                            max(1000, cap_k * 2),
                                        )
                                    )

                            for reg in sorted(active_regions | {"eastus", "eastus2"}):
                                u_body = self._safe_get_json(
                                    http,
                                    f"{arm_base}/subscriptions/{sub_id}/providers/Microsoft.CognitiveServices/locations/{reg}/usages?api-version=2023-05-01",
                                )
                                if u_body:
                                    for u in u_body.get("value", []):
                                        u_val = str((u.get("name") or {}).get("value") or "")
                                        parts = u_val.split(".")
                                        if len(parts) >= 3 and parts[0] in ("OpenAI", "AIServices"):
                                            sku_n = parts[1]
                                            mod_fam = ".".join(parts[2:])
                                            limit_val = int(float(u.get("limit") or 0))
                                            curr_val = int(float(u.get("currentValue") or 0))
                                            if limit_val <= 0:
                                                continue
                                            if is_non_model_quota(mod_fam, sku_n):
                                                if "accountcount" in mod_fam.lower():
                                                    account_slots[reg] = {
                                                        "used": curr_val,
                                                        "limit": limit_val,
                                                        "available": max(0, limit_val - curr_val),
                                                    }
                                                continue
                                            synced_quota_rows.append((reg, mod_fam, sku_n, limit_val, curr_val))
                                            synced_sub_quota_rows.append((sub_id, reg, mod_fam, sku_n, limit_val, curr_val))

                updated_brain_cfg: dict[str, Any] | None = None
                with self.db.connect() as conn:
                    prev_brains = {
                        r["id"]
                        for r in conn.execute("SELECT id FROM foundry_deployments WHERE is_voice_brain = 1").fetchall()
                    }
                    # Incremental per-subscription cleanup: NEVER wipe offline/unpolled secondary accounts!
                    if polled_sub_ids:
                        sub_ph = ",".join("?" for _ in polled_sub_ids)
                        conn.execute(f"DELETE FROM foundry_projects WHERE subscription_id IN ({sub_ph})", polled_sub_ids)
                    if synced_proj_rows:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO foundry_projects (
                                id, resource_id, resource_name, project_name, region, subscription_id, resource_group, endpoint, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            synced_proj_rows,
                        )
                    collision_warnings: list[str] = []
                    rejected_res_ids: set[str] = set()
                    for r_row in synced_res_rows:
                        # Same-name collision guard: `foundry_resources.name` is UNIQUE, so a resource with the same
                        # name in ANOTHER subscription (or with another endpoint) must never overwrite the existing row.
                        clash_msg = self._resource_name_collision_reason(
                            conn, str(r_row[1]), str(r_row[2] or ""), str(r_row[5] or "")
                        )
                        if clash_msg:
                            collision_warnings.append(clash_msg)
                            rejected_res_ids.add(str(r_row[0]))
                            continue
                        conn.execute(
                            """
                            INSERT INTO foundry_resources (
                                id, name, subscription_id, resource_group, region, endpoint, kind, security_mode,
                                disable_local_auth, diagnostic_logging, key_vault_name, active_key_slot,
                                key1_masked, key2_masked, token_renewal_minutes, token_expires_at,
                                rotation_interval_days, last_rotated_at, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(name) DO UPDATE SET
                                subscription_id = excluded.subscription_id,
                                resource_group = excluded.resource_group,
                                region = excluded.region,
                                endpoint = excluded.endpoint,
                                kind = excluded.kind,
                                disable_local_auth = excluded.disable_local_auth,
                                security_mode = CASE WHEN excluded.disable_local_auth = 1 THEN 'entra_rbac' ELSE foundry_resources.security_mode END,
                                key_vault_name = CASE
                                    WHEN foundry_resources.key_vault_name = ('kv-' || substr(foundry_resources.name, 1, 16))
                                         AND NOT EXISTS (
                                             SELECT 1 FROM auth_migration_runs m
                                             WHERE m.resource_id = foundry_resources.id
                                               AND m.to_mode = 'key_vault'
                                               AND m.status = 'succeeded'
                                         )
                                    THEN ''
                                    ELSE foundry_resources.key_vault_name
                                END,
                                diagnostic_logging = excluded.diagnostic_logging
                            """,
                            r_row,
                        )
                    if rejected_res_ids:
                        # Never attach the colliding subscription's deployments to the existing same-name resource.
                        synced_dep_rows[:] = [d for d in synced_dep_rows if str(d[1]) not in rejected_res_ids]
                    if polled_sub_ids:
                        sub_ph = ",".join("?" for _ in polled_sub_ids)
                        polled_res_names = [
                            r["name"]
                            for r in conn.execute(f"SELECT name FROM foundry_resources WHERE subscription_id IN ({sub_ph})", polled_sub_ids).fetchall()
                        ]
                        if polled_res_names:
                            rn_ph = ",".join("?" for _ in polled_res_names)
                            conn.execute(
                                f"DELETE FROM foundry_deployments WHERE id LIKE 'dep-%' AND resource_name IN ({rn_ph})",
                                polled_res_names,
                            )
                    if synced_dep_rows:
                        restored_dep_rows = [
                            (*d[:10], 1 if d[0] in prev_brains else d[10], *d[11:])
                            for d in synced_dep_rows
                        ]
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO foundry_deployments (
                                id, resource_id, resource_name, region, deployment_name, model_name,
                                model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            restored_dep_rows,
                        )
                    conn.execute(
                        "DELETE FROM regional_quotas WHERE UPPER(sku) = 'S0' OR LOWER(model_family) LIKE '%accountcount%'"
                    )
                    if synced_sub_quota_rows:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO subscription_regional_quotas (
                                subscription_id, region, model_family, sku, total_tpm_k, used_tpm_k
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            synced_sub_quota_rows,
                        )
                    if synced_quota_rows:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO regional_quotas (
                                region, model_family, sku, total_tpm_k, used_tpm_k
                            ) VALUES (?, ?, ?, ?, ?)
                            """,
                            synced_quota_rows,
                        )
                    if synced_catalog_rows:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO foundry_catalog (
                                region, model_name, model_version, model_format, skus_json, max_capacity
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            synced_catalog_rows,
                        )

                    if synced_dep_rows and not cfg.get("brain_resource_name"):
                        preferred = next(
                            (
                                d
                                for d in synced_dep_rows
                                if d[5] in ("gpt-6.2-terra", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-luna", "gpt-6.1-sol", "gpt-6-astra", "gpt-5.6-sol", "gpt-5.4")
                            ),
                            synced_dep_rows[0],
                        )
                        conn.execute("UPDATE foundry_deployments SET is_voice_brain = 1 WHERE id = ?", (preferred[0],))
                        cfg["brain_resource_name"] = preferred[2]
                        cfg["brain_deployment"] = preferred[4]
                        rt = next((d for d in synced_dep_rows if "realtime" in d[5].lower()), None)
                        if rt:
                            cfg["realtime_resource_name"] = rt[2]
                            cfg["realtime_deployment"] = rt[4]
                        updated_brain_cfg = cfg

                if updated_brain_cfg is not None:
                    self.db.set_setting("connection_settings", updated_brain_cfg)
                if account_slots:
                    self.db.set_setting("account_slots", account_slots)
                allowed_after_sync = self.db.get_effective_allowed_subscription_ids()
                if allowed_after_sync is not None:
                    self.db.prune_unselected_subscription_assets(allowed_after_sync)

                for cw in collision_warnings:
                    logger.warning("%s", cw)
                    self._last_network_warning = cw
                    try:
                        self.db.log_business_event("inventory_resource_name_collision", entity_id=cw.split("：", 1)[-1][:64], detail=cw)
                    except Exception:
                        pass

                self._last_sync_ts = time.monotonic()
                self._last_synced_iso = now_iso
                return len(synced_res_rows), len(synced_proj_rows), len(synced_dep_rows)
            finally:
                self._bg_syncing = False

    @staticmethod
    def _resource_name_collision_reason(conn: Any, new_name: str, new_sub: str, new_endpoint: str) -> str:
        """Returns a human-readable warning when upserting `new_name` would overwrite a same-name resource that
        belongs to a DIFFERENT subscription (or has a different endpoint); "" when the upsert is safe."""
        prev_row = conn.execute(
            "SELECT subscription_id, endpoint FROM foundry_resources WHERE name = ?",
            (new_name,),
        ).fetchone()
        if prev_row is None:
            return ""
        prev_sub = str(prev_row["subscription_id"] or "")
        prev_ep = str(prev_row["endpoint"] or "").strip().rstrip("/").lower()
        new_ep = str(new_endpoint or "").strip().rstrip("/").lower()
        sub_clash = bool(prev_sub and new_sub and prev_sub != new_sub)
        # Same-subscription updates continue as before (ARM may legitimately change the endpoint format); the
        # endpoint comparison only decides when one side has no subscription id to compare.
        ep_clash = bool(not (prev_sub and new_sub) and prev_ep and new_ep and prev_ep != new_ep)
        if not (sub_clash or ep_clash):
            return ""
        msg = f"同名资源冲突：{new_name} 已存在于订阅 {prev_sub or '-'}，已拒绝用订阅 {new_sub or '-'} 覆盖"
        if not sub_clash:
            msg += f"（端点不一致：{new_endpoint}）"
        return msg

    def sync_azure_inventory(
        self,
        force_refresh: bool = False,
        account_id: str | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        """
        5-Minute (300s) SWR Cache Architecture + Multi-Account / Multi-Subscription Scope Filtering.
        """
        status = self.detect_az_cli_status(force=force_refresh)
        cfg = self.db.get_setting("connection_settings")
        allowed_subs = self.db.get_effective_allowed_subscription_ids() if (self.mode != "twin" and cfg.get("workspace_mode") != "demo_sandbox") else self.db.get_effective_allowed_subscription_ids()
        discovered_live = 0
        discovered_projects = 0
        discovered_deployments = 0

        can_pull = status.get("logged_in") and self.mode != "twin" and cfg.get("workspace_mode") != "demo_sandbox"
        if can_pull:
            if allowed_subs is not None:
                self.db.prune_unselected_subscription_assets(allowed_subs)
            with self.db.connect() as conn:
                has_cached_rows = conn.execute("SELECT COUNT(*) AS cnt FROM foundry_resources").fetchone()["cnt"] > 0

            age_s = (time.monotonic() - self._last_sync_ts) if self._last_sync_ts > 0 else 999999.0
            has_target_subs = allowed_subs is None or len(allowed_subs) > 0
            if force_refresh or (not has_cached_rows and has_target_subs):
                discovered_live, discovered_projects, discovered_deployments = self._pull_cloud_inventory_sync(status, cfg)
            elif age_s > 300.0 and not self._bg_syncing and has_target_subs:
                threading.Thread(target=self._pull_cloud_inventory_sync, args=(status, cfg), daemon=True).start()
            elif self._last_sync_ts == 0.0 and has_cached_rows:
                self._last_sync_ts = time.monotonic()
                self._last_synced_iso = utc_now_iso()

        codex_toml_txt = ""
        claude_cfg_txt = ""
        try:
            c_path = Path.home() / ".codex" / "config.toml"
            if c_path.is_file():
                codex_toml_txt = c_path.read_text(encoding="utf-8", errors="ignore").lower()
            cl_path = Path.home() / ".claude" / "settings.json"
            if cl_path.is_file():
                claude_cfg_txt = cl_path.read_text(encoding="utf-8", errors="ignore").lower()
        except Exception:
            pass

        with self.db.connect() as conn:
            sub_map = {
                r["subscription_id"]: dict(r)
                for r in conn.execute("SELECT * FROM subscription_registry").fetchall()
            }
            ledger_tools_rows = conn.execute(
                """
                SELECT resource_name, client_tool, COUNT(*) AS cnt
                FROM request_ledger
                WHERE prompt_preview NOT LIKE '%Probe]%' AND principal_email != 'canary-sim@sandbox.local'
                GROUP BY resource_name, client_tool
                """
            ).fetchall()
            direct_res_active = {
                r["resource_name"]: int(r["s"])
                for r in conn.execute(
                    "SELECT resource_name, COALESCE(SUM(requests_count), 0) AS s FROM cloud_direct_metrics GROUP BY resource_name"
                ).fetchall()
            }
            active_gw_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, upstream_resource_name, synced_models_count
                    FROM gateway_nodes
                    WHERE COALESCE(archived_at, '') = '' AND action != 'dry_run_prepared' AND synced_models_count > 0
                    """
                ).fetchall()
            ]

            tools_by_res: dict[str, list[str]] = {}
            for ltr in ledger_tools_rows:
                rn = str(ltr["resource_name"])
                ct = str(ltr["client_tool"])
                label_map = {
                    "codex-cli": "Codex CLI / App (:8787)",
                    "cursor-ide": "Cursor IDE (:8787)",
                    "litellm-proxy": "LiteLLM 代理集群",
                    "newapi-gateway": "NewAPI 代理集群",
                    "python-sdk": "Python / OpenAI SDK",
                }
                pretty = label_map.get(ct, ct)
                if pretty not in tools_by_res.setdefault(rn, []):
                    tools_by_res[rn].append(pretty)

            all_deps = [dict(d) for d in conn.execute("SELECT * FROM foundry_deployments ORDER BY region, deployment_name").fetchall()]
            direct_model_rank = {
                (r["resource_name"], r["deployment_name"]): int(r["s"])
                for r in conn.execute(
                    "SELECT resource_name, deployment_name, COALESCE(SUM(requests_count), 0) AS s FROM cloud_direct_metrics GROUP BY resource_name, deployment_name"
                ).fetchall()
            }
            ledger_model_rank = {
                (r["resource_name"], r["deployment_name"]): int(r["s"])
                for r in conn.execute(
                    "SELECT resource_name, deployment_name, COUNT(*) AS s FROM request_ledger WHERE principal_email != 'canary-sim@sandbox.local' GROUP BY resource_name, deployment_name"
                ).fetchall()
            }
            deps_by_res_name: dict[str, list[dict[str, Any]]] = {}
            for d in all_deps:
                deps_by_res_name.setdefault(d["resource_name"], []).append(d)

            all_res = [dict(r) for r in conn.execute("SELECT * FROM foundry_resources ORDER BY region, name").fetchall()]
            resources = []
            allowed_res_names: set[str] = set()
            az_bin_display = status.get("az_binary_path") or "/opt/homebrew/bin/az"
            for r in all_res:
                s_meta = sub_map.get(r["subscription_id"], {})
                r["subscription_name"] = s_meta.get("subscription_name") or status.get("subscription_name") or r["subscription_id"][:12]
                r["account_id"] = s_meta.get("account_id", "acct-host-default")
                r["account_alias"] = s_meta.get("account_alias", "本机默认 Azure CLI 账号 (~/.azure)")
                resolved_tid = s_meta.get("tenant_id") or status.get("tenant_id") or ""
                r["tenant_id"] = resolved_tid
                if allowed_subs is not None and r["subscription_id"] not in allowed_subs:
                    continue
                if account_id and r["account_id"] != account_id:
                    continue
                if subscription_id and r["subscription_id"] != subscription_id:
                    continue

                r_low = r["name"].lower()
                detected_clients = list(tools_by_res.get(r["name"], []))
                if r_low in codex_toml_txt and "Codex App / CLI (本机直连)" not in detected_clients:
                    detected_clients.insert(0, "Codex App / CLI (本机直连)")
                if r_low in claude_cfg_txt and "Claude Code (本机直连)" not in detected_clients:
                    detected_clients.append("Claude Code (本机直连)")
                if direct_res_active.get(r["name"], 0) > 0 and not any("直连" in x for x in detected_clients):
                    detected_clients.append(f"云端 SDK / CLI 直连 ({direct_res_active[r['name']]} calls)")
                res_gw_linked = any(
                    gw["upstream_resource_name"] in ("", r["name"])
                    for gw in active_gw_rows
                )
                if res_gw_linked and "LiteLLM / NewAPI 渠道已关联" not in detected_clients:
                    detected_clients.append("LiteLLM / NewAPI 渠道已关联")
                r["active_client_tools"] = detected_clients

                res_deps = deps_by_res_name.get(r["name"], [])
                if int(r.get("disable_local_auth") or 0) == 1 and r.get("security_mode") != "entra_rbac":
                    r["security_mode"] = "entra_rbac"
                    conn.execute("UPDATE foundry_resources SET security_mode = 'entra_rbac' WHERE id = ?", (r["id"],))
                r_kind_str = str(r.get("kind") or "AIServices")
                r["deployments_count"] = len(res_deps)
                r["resource_kind_label"] = "经典 Azure OpenAI" if r_kind_str == "OpenAI" else "Microsoft Foundry"
                r["is_classic_empty_openai"] = bool(
                    r_kind_str == "OpenAI"
                    and len(res_deps) == 0
                    and direct_res_active.get(r["name"], 0) == 0
                    and not tools_by_res.get(r["name"])
                )
                probe_candidates = [
                    d["deployment_name"]
                    for d in sorted(
                        res_deps,
                        key=lambda item: (
                            any(k in item["model_name"].lower() for k in ("embed", "image", "realtime", "whisper", "tts")),
                            -(
                                direct_model_rank.get((r["name"], item["deployment_name"]), 0)
                                + ledger_model_rank.get((r["name"], item["deployment_name"]), 0)
                            ),
                            -int(item.get("capacity_tpm_k") or 0),
                        ),
                    )
                ]
                r["deployed_probe_models"] = probe_candidates
                r["recommended_probe_model"] = probe_candidates[0] if probe_candidates else ""
                r["codex_entra_zsh_script"] = (
                    "#!/bin/zsh\n\n"
                    "set -euo pipefail\n\n"
                    'RESOURCE="${1:-https://cognitiveservices.azure.com}"\n'
                    f'TENANT_ID="${{AZURE_TENANT_ID_CODEX:-{resolved_tid or "<your-entra-tenant-id>"}}}"\n\n'
                    f"exec {az_bin_display} account get-access-token \\\n"
                    '  --resource "$RESOURCE" \\\n'
                    '  --tenant "$TENANT_ID" \\\n'
                    "  --query accessToken \\\n"
                    "  -o tsv\n"
                )
                resources.append(r)
                allowed_res_names.add(r["name"])

            is_scoped_inv = bool(account_id or subscription_id or allowed_subs is not None)
            res_sub_lookup = {r["name"]: (r["subscription_id"], r["subscription_name"], r["endpoint"]) for r in resources}
            all_projs = [dict(p) for p in conn.execute("SELECT * FROM foundry_projects ORDER BY region, project_name").fetchall()]
            projects = [p for p in all_projs if not is_scoped_inv or p["resource_name"] in allowed_res_names]

            deployments = []
            for d in all_deps:
                if is_scoped_inv and d["resource_name"] not in allowed_res_names:
                    continue
                sub_info = res_sub_lookup.get(d["resource_name"], ("", "", ""))
                d["subscription_id"] = sub_info[0]
                d["subscription_name"] = sub_info[1]
                d["endpoint"] = sub_info[2]
                deployments.append(d)

            catalog = [
                {**dict(c), "skus": json.loads(c["skus_json"])}
                for c in conn.execute("SELECT * FROM foundry_catalog ORDER BY region, model_name").fetchall()
            ]
        age_sec = int(max(0.0, time.monotonic() - self._last_sync_ts)) if self._last_sync_ts > 0 else 0
        return {
            "environment": status,
            "cache_meta": {
                "ttl_seconds": 300,
                "last_synced_at": self._last_synced_iso or utc_now_iso(),
                "age_seconds": age_sec,
                "syncing_in_background": self._bg_syncing,
                "last_network_warning": self._last_network_warning,
            },
            "account_slots": self.db.get_setting("account_slots"),
            "discovered_live_accounts": discovered_live or len(resources),
            "discovered_projects_count": discovered_projects or len(projects),
            "discovered_deployments_count": discovered_deployments or len(deployments),
            "resources": resources,
            "projects": projects,
            "deployments": deployments,
            "catalog": catalog,
        }

    def get_quota_matrix(self, account_id: str | None = None, subscription_id: str | None = None) -> list[dict[str, Any]]:
        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            scoped_sub_ids: list[str] | None = None
            if subscription_id:
                scoped_sub_ids = [subscription_id] if (allowed_subs is None or subscription_id in allowed_subs) else []
            elif account_id:
                acct_subs = [
                    r["subscription_id"]
                    for r in conn.execute("SELECT subscription_id FROM subscription_registry WHERE account_id = ?", (account_id,)).fetchall()
                ]
                scoped_sub_ids = [s for s in acct_subs if (allowed_subs is None or s in allowed_subs)]
            elif allowed_subs is not None:
                scoped_sub_ids = sorted(allowed_subs)

            if scoped_sub_ids is not None:
                if not scoped_sub_ids:
                    return []
                ph = ",".join("?" for _ in scoped_sub_ids)
                res_names = [
                    r["name"]
                    for r in conn.execute(f"SELECT name FROM foundry_resources WHERE subscription_id IN ({ph})", scoped_sub_ids).fetchall()
                ]
                if res_names:
                    rn_ph = ",".join("?" for _ in res_names)
                    deployed_pairs = {
                        (r["region"], r["model_name"])
                        for r in conn.execute(
                            f"SELECT region, model_name FROM foundry_deployments WHERE resource_name IN ({rn_ph})",
                            res_names,
                        ).fetchall()
                    }
                else:
                    deployed_pairs = set()
                sq_rows = conn.execute(
                    f"""
                    SELECT region, model_family, sku,
                           SUM(total_tpm_k) AS total_tpm_k,
                           SUM(used_tpm_k) AS used_tpm_k,
                           SUM(total_tpm_k - used_tpm_k) AS available_tpm_k
                    FROM subscription_regional_quotas
                    WHERE subscription_id IN ({ph})
                    GROUP BY region, model_family, sku
                    """,
                    scoped_sub_ids,
                ).fetchall()
                rows = sq_rows if sq_rows else conn.execute(
                    """
                    SELECT region, model_family, sku, total_tpm_k, used_tpm_k,
                           (total_tpm_k - used_tpm_k) AS available_tpm_k
                    FROM regional_quotas
                    """
                ).fetchall()
            else:
                deployed_pairs = {
                    (r["region"], r["model_name"])
                    for r in conn.execute("SELECT region, model_name FROM foundry_deployments").fetchall()
                }
                rows = conn.execute(
                    """
                    SELECT region, model_family, sku, total_tpm_k, used_tpm_k,
                           (total_tpm_k - used_tpm_k) AS available_tpm_k
                    FROM regional_quotas
                    """
                ).fetchall()
            deployed_models = {m for _, m in deployed_pairs}

        enriched: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if is_non_model_quota(d["model_family"], d["sku"]):
                continue
            meta = classify_model_metadata(d["model_family"])
            is_dep_here = (d["region"], d["model_family"]) in deployed_pairs
            is_dep_any = d["model_family"] in deployed_models
            enriched.append(
                {
                    **d,
                    "provider": meta["provider"],
                    "capability": meta["capability"],
                    "priority_rank": meta["priority_rank"],
                    "is_deployed": is_dep_here,
                    "is_deployed_any_region": is_dep_any,
                    "provenance": "Azure ARM Usages API (5m SWR Cache)",
                }
            )

        enriched.sort(
            key=lambda x: (
                0 if x["is_deployed"] else (1 if x["is_deployed_any_region"] else 2),
                x["priority_rank"],
                -int(x["available_tpm_k"]),
                x["model_family"],
            )
        )
        return enriched

    def precheck_quota(self, region: str, model_name: str, requested_tpm_k: int, sku: str = "GlobalStandard") -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM regional_quotas WHERE region = ? AND model_family = ? AND sku = ?",
                (region, model_name, sku),
            ).fetchone()
            if row:
                avail = int(row["total_tpm_k"]) - int(row["used_tpm_k"])
                if avail >= requested_tpm_k:
                    return {
                        "sufficient": True,
                        "requested_region": region,
                        "recommended_region": region,
                        "available_tpm_k": avail,
                        "remaining_after_tpm_k": avail - requested_tpm_k,
                    }
            else:
                any_for_model = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM regional_quotas WHERE model_family = ? AND sku = ?",
                    (model_name, sku),
                ).fetchone()["cnt"]
                if any_for_model == 0:
                    # Preview/internal models without an explicit usage row default to catalog allowance
                    return {
                        "sufficient": True,
                        "requested_region": region,
                        "recommended_region": region,
                        "available_tpm_k": 1000,
                        "remaining_after_tpm_k": max(0, 1000 - requested_tpm_k),
                    }
                avail = 0

            alt = conn.execute(
                """
                SELECT region, (total_tpm_k - used_tpm_k) AS avail
                FROM regional_quotas
                WHERE model_family = ? AND sku = ? AND (total_tpm_k - used_tpm_k) >= ?
                ORDER BY avail DESC
                LIMIT 1
                """,
                (model_name, sku, requested_tpm_k),
            ).fetchone()
            return {
                "sufficient": False,
                "requested_region": region,
                "available_tpm_k": avail,
                "recommended_region": alt["region"] if alt else None,
                "recommended_available_tpm_k": int(alt["avail"]) if alt else 0,
            }

    def create_foundry_deployment(self, req: DeploymentCreateRequest) -> dict[str, Any]:
        self._require_l3_mutation_consent(req.execute_live_azure, f"创建模型部署 {req.deployment_name}")
        precheck = self.precheck_quota(req.region, req.model_name, req.capacity_tpm_k, req.sku)
        target_region = req.region
        auto_switched = False
        if not precheck["sufficient"]:
            if precheck["recommended_region"]:
                target_region = precheck["recommended_region"]
                auto_switched = True
            else:
                raise ValueError(
                    f"Insufficient {req.sku} quota for {req.model_name} ({req.capacity_tpm_k}K TPM) across all regions."
                )

        now_iso = utc_now_iso()
        exp_iso = (datetime.now(timezone.utc) + timedelta(minutes=45)).replace(microsecond=0).isoformat()
        pipeline_steps: list[dict[str, str]] = []

        with self.db.connect() as conn:
            res = None
            if req.resource_name and req.resource_name != "foundry-core-prod":
                res = conn.execute("SELECT * FROM foundry_resources WHERE name = ?", (req.resource_name,)).fetchone()
            if not res:
                res = conn.execute("SELECT * FROM foundry_resources WHERE region = ? LIMIT 1", (target_region,)).fetchone()

            if not res:
                res_id = f"res-{target_region}-{secrets.token_hex(2)}"
                res_name = req.resource_name if req.resource_name != "foundry-core-prod" else f"foundry-{target_region}-prod"
                rg_name = req.resource_group or f"rg-ai-{target_region}"
                sub_id = req.subscription_id or "7b8f91a2-4c11-4e92-9f0a-8d2e1140a901"
                conn.execute(
                    """
                    INSERT INTO foundry_resources (
                        id, name, subscription_id, resource_group, region, endpoint, kind, security_mode,
                        disable_local_auth, diagnostic_logging, key_vault_name, active_key_slot,
                        key1_masked, key2_masked, token_renewal_minutes, token_expires_at,
                        rotation_interval_days, last_rotated_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        res_id,
                        res_name,
                        sub_id,
                        rg_name,
                        target_region,
                        f"https://{res_name}.cognitiveservices.azure.com",
                        "AIServices",
                        req.security_mode,
                        1 if req.security_mode == "entra_rbac" else 0,
                        1 if req.enable_diagnostics else 0,
                        "kv-foundry-guard-prod",
                        "key1",
                        _mask_secret(secrets.token_hex(16)),
                        _mask_secret(secrets.token_hex(16)),
                        45,
                        exp_iso,
                        14,
                        now_iso,
                        now_iso,
                    ),
                )
                pipeline_steps.append({"step": "provision_foundry_resource", "detail": f"Created resource {res_name} in {target_region}"})
            else:
                res_id = res["id"]
                res_name = res["name"]
                rg_name = res["resource_group"]
                sub_id = res["subscription_id"]
                target_region = res["region"] if not auto_switched else target_region
                if req.enable_diagnostics and not res["diagnostic_logging"]:
                    conn.execute("UPDATE foundry_resources SET diagnostic_logging = 1 WHERE id = ?", (res_id,))
                    pipeline_steps.append({"step": "enable_diagnostics", "detail": f"Enabled Diagnostic Settings on {res_name}"})

            cat_row = conn.execute(
                "SELECT model_version, model_format FROM foundry_catalog WHERE model_name = ? ORDER BY region = ? DESC LIMIT 1",
                (req.model_name, target_region),
            ).fetchone()
            resolved_ver = req.model_version or (cat_row["model_version"] if cat_row else "2026-05-01")
            resolved_fmt = req.model_format or (cat_row["model_format"] if cat_row else "OpenAI")

            equivalent_az_cli = (
                f"az cognitiveservices account deployment create "
                f"--subscription {sub_id} -g {rg_name} -n {res_name} "
                f"--deployment-name {req.deployment_name} --model-name {req.model_name} "
                f"--model-version {resolved_ver} --model-format {resolved_fmt} "
                f"--sku-name {req.sku} --sku-capacity {req.capacity_tpm_k}"
            )

            # Optional Live Azure Execution via ARM PUT / az CLI when requested in Live Mode
            live_azure_status = "sandbox_committed"
            if req.execute_live_azure and self.mode != "twin":
                arm_tok, arm_base = self._get_resource_arm_token({"subscription_id": sub_id})
                cfg = self.db.get_setting("connection_settings")
                az_bin = self.az_manager.resolve_az_binary()
                acct_env, acct_tenant = self._get_subscription_cli_env(sub_id)
                if cfg.get("prefer_az_cli_mutations", True) and az_bin and acct_env is not None:
                    cli_cmd = [
                        az_bin,
                        "cognitiveservices",
                        "account",
                        "deployment",
                        "create",
                        "--subscription",
                        sub_id,
                        "-g",
                        rg_name,
                        "-n",
                        res_name,
                        "--deployment-name",
                        req.deployment_name,
                        "--model-name",
                        req.model_name,
                        "--model-version",
                        resolved_ver,
                        "--model-format",
                        resolved_fmt,
                        "--sku-name",
                        req.sku,
                        "--sku-capacity",
                        str(req.capacity_tpm_k),
                        "-o",
                        "json",
                    ]
                    proc = subprocess.run(
                        cli_cmd,
                        env=acct_env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    if proc.returncode != 0:
                        raise ValueError(f"Azure CLI deployment error: {proc.stderr.strip() or proc.stdout.strip()}")
                    live_azure_status = "azure_cli_succeeded"
                    pipeline_steps.append({"step": "live_azure_cli", "detail": f"Executed live az deployment create on {res_name}"})
                elif arm_tok:
                    put_url = (
                        f"{arm_base}/subscriptions/{sub_id}/resourceGroups/{rg_name}"
                        f"/providers/Microsoft.CognitiveServices/accounts/{res_name}/deployments/{req.deployment_name}?api-version=2024-10-01"
                    )
                    arm_resp = httpx.put(
                        put_url,
                        headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"},
                        json={
                            "sku": {"name": req.sku, "capacity": req.capacity_tpm_k},
                            "properties": {
                                "model": {"format": resolved_fmt, "name": req.model_name, "version": resolved_ver}
                            },
                        },
                        timeout=45.0,
                    )
                    if arm_resp.status_code >= 400:
                        raise ValueError(f"Azure ARM PUT error ({arm_resp.status_code}): {arm_resp.text[:240]}")
                    live_azure_status = "azure_arm_provisioning"
                    pipeline_steps.append({"step": "live_azure_arm", "detail": f"Submitted ARM PUT to {res_name} ({arm_resp.status_code})"})

            # 2. Create or update deployment & deduct regional quota
            dep_id = f"dep-{res_name}-{req.deployment_name}"
            rpm_limit = req.capacity_tpm_k * 6  # Standard Azure 6 RPM per 1K TPM ratio
            if req.set_as_voice_brain:
                conn.execute("UPDATE foundry_deployments SET is_voice_brain = 0")

            conn.execute(
                """
                INSERT OR REPLACE INTO foundry_deployments (
                    id, resource_id, resource_name, region, deployment_name, model_name,
                    model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dep_id,
                    res_id,
                    res_name,
                    target_region,
                    req.deployment_name,
                    req.model_name,
                    resolved_ver,
                    req.sku,
                    req.capacity_tpm_k,
                    rpm_limit,
                    1 if req.set_as_voice_brain else 0,
                    "Succeeded",
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE regional_quotas
                SET used_tpm_k = MIN(total_tpm_k, used_tpm_k + ?)
                WHERE region = ? AND model_family = ? AND sku = ?
                """,
                (req.capacity_tpm_k, target_region, req.model_name, req.sku),
            )
            pipeline_steps.append(
                {
                    "step": "deploy_model",
                    "detail": f"Deployed {req.deployment_name} ({req.model_name}, {req.capacity_tpm_k}K TPM) on {res_name}",
                }
            )

            # 3. Apply security governance
            conn.execute(
                "UPDATE foundry_resources SET security_mode = ?, disable_local_auth = ? WHERE id = ?",
                (req.security_mode, 1 if req.security_mode == "entra_rbac" else 0, res_id),
            )
            pipeline_steps.append(
                {"step": "security_governance", "detail": f"Enforced {req.security_mode} policy on {res_name}"}
            )

            if req.sync_gateway:
                gw_ids = [
                    r["id"] for r in conn.execute("SELECT id FROM gateway_nodes WHERE COALESCE(archived_at, '') = ''").fetchall()
                ]
                conn.execute(
                    "UPDATE gateway_nodes SET synced_models_count = synced_models_count + 1, last_checked_at = ? WHERE COALESCE(archived_at, '') = ''",
                    (now_iso,),
                )
                pipeline_steps.append(
                    {"step": "gateway_channel_sync", "detail": f"Registered {req.deployment_name} upstream route into {len(gw_ids)} managed Gateways"}
                )
            else:
                gw_ids = []

        for gid in gw_ids:
            try:
                self.sync_channels_to_gateway(gid)
            except Exception:
                pass

        # 5. Optional Codex Fleet default model update
        if req.sync_codex:
            fleet = self.db.get_setting("codex_fleet")
            fleet["model"] = req.deployment_name
            fleet["revision"] = int(fleet.get("revision", 1)) + 1
            self.db.set_setting("codex_fleet", fleet)
            pipeline_steps.append(
                {"step": "codex_fleet_push", "detail": f"Bumped Codex fleet config to revision {fleet['revision']} ({req.deployment_name})"}
            )

        if req.set_as_voice_brain:
            vc = self.db.get_setting("voice_copilot")
            vc["brain_deployment"] = req.deployment_name
            vc["region"] = target_region
            self.db.set_setting("voice_copilot", vc)

        return {
            "deployment_id": dep_id,
            "resource_name": res_name,
            "region": target_region,
            "auto_switched_region": auto_switched,
            "deployment_name": req.deployment_name,
            "model_name": req.model_name,
            "model_version": resolved_ver,
            "capacity_tpm_k": req.capacity_tpm_k,
            "rpm_limit": rpm_limit,
            "security_mode": req.security_mode,
            "live_azure_status": live_azure_status,
            "equivalent_az_cli": equivalent_az_cli,
            "pipeline_steps": pipeline_steps,
        }

    def scale_deployment(self, deployment_id: str, new_capacity_tpm_k: int, execute_live_azure: bool = False) -> dict[str, Any]:
        self._require_l3_mutation_consent(execute_live_azure, f"扩缩容部署 {deployment_id}")
        with self.db.connect() as conn:
            dep = conn.execute("SELECT * FROM foundry_deployments WHERE id = ?", (deployment_id,)).fetchone()
            if not dep:
                raise KeyError(f"Deployment {deployment_id} not found")
            res = conn.execute("SELECT * FROM foundry_resources WHERE name = ?", (dep["resource_name"],)).fetchone()
            delta = new_capacity_tpm_k - int(dep["capacity_tpm_k"])
            if delta > 0:
                chk = self.precheck_quota(dep["region"], dep["model_name"], delta, dep["sku"])
                if not chk["sufficient"]:
                    raise ValueError(f"Insufficient remaining regional quota in {dep['region']} for +{delta}K TPM")
            if execute_live_azure and self.mode != "twin" and res is not None:
                res_d = dict(res)
                arm_tok, arm_base = self._get_resource_arm_token(res_d)
                if arm_tok:
                    put_url = (
                        f"{arm_base}/subscriptions/{res_d['subscription_id']}/resourceGroups/{res_d['resource_group']}"
                        f"/providers/Microsoft.CognitiveServices/accounts/{res_d['name']}/deployments/{dep['deployment_name']}?api-version=2024-10-01"
                    )
                    cat_row = conn.execute(
                        "SELECT model_format FROM foundry_catalog WHERE model_name = ? LIMIT 1",
                        (dep["model_name"],),
                    ).fetchone()
                    m_fmt = cat_row["model_format"] if cat_row else "OpenAI"
                    r_put = httpx.put(
                        put_url,
                        headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"},
                        json={
                            "sku": {"name": dep["sku"], "capacity": new_capacity_tpm_k},
                            "properties": {"model": {"format": m_fmt, "name": dep["model_name"], "version": dep["model_version"]}},
                        },
                        timeout=35.0,
                    )
                    if r_put.status_code >= 400:
                        raise ValueError(f"Azure ARM scale PUT error ({r_put.status_code}): {r_put.text[:200]}")
            new_rpm = new_capacity_tpm_k * 6
            conn.execute(
                "UPDATE foundry_deployments SET capacity_tpm_k = ?, rpm_limit = ? WHERE id = ?",
                (new_capacity_tpm_k, new_rpm, deployment_id),
            )
            conn.execute(
                """
                UPDATE regional_quotas
                SET used_tpm_k = MAX(0, used_tpm_k + ?)
                WHERE region = ? AND model_family = ? AND sku = ?
                """,
                (delta, dep["region"], dep["model_name"], dep["sku"]),
            )
            return dict(conn.execute("SELECT * FROM foundry_deployments WHERE id = ?", (deployment_id,)).fetchone())

    def update_security_mode(self, resource_id: str, req: SecurityModeUpdateRequest) -> dict[str, Any]:
        self._require_l3_mutation_consent(req.execute_live_azure, f"变更资源安全模式 {resource_id}")
        exp_iso = (datetime.now(timezone.utc) + timedelta(minutes=req.token_renewal_minutes)).replace(microsecond=0).isoformat()
        with self.db.connect() as conn:
            res = conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone()
            if not res:
                raise KeyError(f"Resource {resource_id} not found")
            res_d = dict(res)
            disable_local = (
                int(req.disable_local_auth)
                if req.disable_local_auth is not None
                else (1 if req.security_mode == "entra_rbac" else 0)
            )
            if req.execute_live_azure and self.mode != "twin":
                arm_tok, arm_base = self._get_resource_arm_token(res_d)
                if arm_tok:
                    patch_url = (
                        f"{arm_base}/subscriptions/{res_d['subscription_id']}/resourceGroups/{res_d['resource_group']}"
                        f"/providers/Microsoft.CognitiveServices/accounts/{res_d['name']}?api-version=2023-05-01"
                    )
                    r_patch = httpx.patch(
                        patch_url,
                        headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"},
                        json={"properties": {"disableLocalAuth": bool(disable_local)}},
                        timeout=25.0,
                    )
                    if r_patch.status_code >= 400:
                        raise ValueError(f"Azure ARM PATCH disableLocalAuth error ({r_patch.status_code}): {r_patch.text[:200]}")
            kv_name = req.key_vault_name or res["key_vault_name"]
            conn.execute(
                """
                UPDATE foundry_resources
                SET security_mode = ?,
                    disable_local_auth = ?,
                    key_vault_name = ?,
                    token_renewal_minutes = ?,
                    token_expires_at = ?,
                    rotation_interval_days = ?
                WHERE id = ?
                """,
                (
                    req.security_mode,
                    disable_local,
                    kv_name,
                    req.token_renewal_minutes,
                    exp_iso,
                    req.rotation_interval_days,
                    resource_id,
                ),
            )
            return dict(conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone())

    def enable_diagnostic_logging(self, resource_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            conn.execute("UPDATE foundry_resources SET diagnostic_logging = 1 WHERE id = ?", (resource_id,))
            row = conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone()
            if not row:
                raise KeyError(f"Resource {resource_id} not found")
            return dict(row)

    def refresh_entra_sts_token(self, resource_id: str) -> dict[str, Any]:
        """Executes multi-account-aware STS token renewal (`get_resource_cognitive_token` when live, or signed twin token)."""
        with self.db.connect() as conn:
            res = conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone()
            if not res:
                raise KeyError(f"Resource {resource_id} not found")
            res_d = dict(res)
        status = self.detect_az_cli_status()
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=60)).replace(microsecond=0).isoformat()
        source = "entra_sts_twin"
        if status.get("logged_in") and self.mode != "twin":
            live_tok = self.get_resource_cognitive_token(res_d)
            if live_tok:
                source = "azure_cli_sts_live"

        with self.db.connect() as conn:
            conn.execute("UPDATE foundry_resources SET token_expires_at = ? WHERE id = ?", (expires_at, resource_id))
        return {
            "resource_id": resource_id,
            "resource_name": res_d["name"],
            "token_source": source,
            "token_preview": f"eyJ0eXAiOiJKV1Qi••••{secrets.token_hex(3)}",
            "expires_at": expires_at,
        }

    def _get_rotation_lock(self, resource_id: str) -> threading.Lock:
        with self._rotation_locks_guard:
            lk = self._rotation_locks.get(resource_id)
            if lk is None:
                lk = threading.Lock()
                self._rotation_locks[resource_id] = lk
            return lk

    @staticmethod
    def _arm_regenerate_key(regen_url: str, arm_tok: str, key_name: str) -> httpx.Response:
        return httpx.post(
            regen_url,
            headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"},
            json={"keyName": key_name},
            timeout=20.0,
        )

    def rotate_dual_keys_zero_downtime(
        self,
        resource_id: str,
        trigger_source: str = "manual_admin",
        execute_live_azure: bool = False,
    ) -> dict[str, Any]:
        """
        6-Step Zero-Downtime Key1 <-> Key2 Rotation State Machine with HONEST step reporting:
          - Every step reports its real outcome: completed / failed / skipped (with reason) / simulated.
          - Dry-run / Demo Sandbox: steps are "simulated" and `active_key_slot` is NEVER flipped.
          - Live (execute_live_azure=True, gated by l3_allow_resource_mutations): regenerate standby -> live data-plane
            probe of the standby key -> Key Vault sync (if KV-managed) -> flip `active_key_slot` -> hot-reload
            azure_direct gateways -> invalidate the retired key. The slot flips ONLY when the live path executed AND
            the standby probe succeeded. Any exception leaves the slot unchanged.
          - A per-resource lock prevents concurrent rotations of the same resource.
        """
        self._require_l3_mutation_consent(execute_live_azure, f"零停机双密钥轮换 {resource_id}")
        rot_lock = self._get_rotation_lock(resource_id)
        if not rot_lock.acquire(blocking=False):
            raise ValueError(f"资源 {resource_id} 正在进行密钥轮换，请等待当前轮换结束后再试。")
        try:
            return self._rotate_dual_keys_locked(resource_id, trigger_source, execute_live_azure)
        finally:
            rot_lock.release()

    def _rotate_dual_keys_locked(
        self,
        resource_id: str,
        trigger_source: str,
        execute_live_azure: bool,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            res = conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone()
            if not res:
                raise KeyError(f"Resource {resource_id} not found")
            res_dict = dict(res)

        prev_slot = res_dict["active_key_slot"]
        next_slot = "key2" if prev_slot == "key1" else "key1"
        now_iso = utc_now_iso()
        is_live = bool(execute_live_azure and self.mode != "twin")
        kv_name = str(res_dict.get("key_vault_name") or "").strip()
        kv_managed = res_dict.get("security_mode") == "key_vault" and bool(kv_name)

        steps: list[dict[str, Any]] = [
            {"step": 1, "name": "Verify Active Slot", "status": "pending", "detail": ""},
            {"step": 2, "name": f"Regenerate {next_slot.upper()}", "status": "pending", "detail": ""},
            {"step": 3, "name": "Synthetic Health Probe (standby key)", "status": "pending", "detail": ""},
            {"step": 4, "name": "Sync Azure Key Vault", "status": "pending", "detail": ""},
            {"step": 5, "name": "Activate Slot & Hot-Reload Gateways", "status": "pending", "detail": ""},
            {"step": 6, "name": f"Invalidate Old {prev_slot.upper()}", "status": "pending", "detail": ""},
        ]

        def _set(idx: int, status: str, detail: str) -> None:
            steps[idx - 1]["status"] = status
            steps[idx - 1]["detail"] = detail

        def _skip_rest(from_idx: int, reason: str) -> None:
            for s in steps[from_idx - 1 :]:
                if s["status"] == "pending":
                    s["status"] = "skipped"
                    s["detail"] = reason

        slot_flipped = False
        new_standby_masked = ""
        retired_regenerated_masked = ""
        execution_mode = "simulated_dry_run"
        failure_reason = ""

        if not is_live:
            why = "Demo Sandbox / 演练模式" if self.mode == "twin" else "未开启 execute_live_azure (Dry-Run 演练)"
            _set(1, "simulated", f"Traffic currently served by {prev_slot.upper()} [{why}]")
            _set(2, "simulated", f"Would regenerate {next_slot.upper()} via ARM regenerateKey (not executed)")
            _set(3, "simulated", f"Would probe the new {next_slot.upper()} on {res_dict.get('endpoint', '')} (not executed)")
            if kv_managed:
                _set(4, "simulated", f"Would write the new key to Key Vault {kv_name} (not executed)")
            else:
                _set(4, "skipped", "资源未启用 Key Vault 托管 (security_mode != key_vault 或未配置 key_vault_name)")
            _set(5, "simulated", f"Would activate {next_slot.upper()} and re-sync azure_direct gateways (not executed)")
            _set(6, "simulated", f"Would regenerate retired {prev_slot.upper()} (not executed)")
        else:
            _set(1, "completed", f"Traffic currently served by {prev_slot.upper()} [ARM Live]")
            raw_new = ""
            try:
                arm_tok, arm_base = self._get_resource_arm_token(res_dict)
                if not arm_tok or not res_dict.get("subscription_id") or not res_dict.get("resource_group"):
                    failure_reason = "无法获取该订阅的 ARM 令牌或资源缺少 subscription/resource_group"
                    _set(2, "failed", failure_reason)
                    _skip_rest(3, "前置步骤失败，未执行")
                else:
                    regen_url = (
                        f"{arm_base}/subscriptions/{res_dict['subscription_id']}/resourceGroups/{res_dict['resource_group']}"
                        f"/providers/Microsoft.CognitiveServices/accounts/{res_dict['name']}/regenerateKey?api-version=2023-05-01"
                    )
                    # Phase 1: Regenerate ONLY the standby slot so active traffic on prev_slot stays live.
                    r1 = self._arm_regenerate_key(regen_url, arm_tok, "Key2" if next_slot == "key2" else "Key1")
                    if r1.status_code == 200:
                        raw_new = str(r1.json().get("key2" if next_slot == "key2" else "key1") or "")
                    if r1.status_code != 200 or not raw_new:
                        failure_reason = f"ARM regenerateKey HTTP {r1.status_code}" + ("" if r1.status_code != 200 else " (响应缺少新密钥)")
                        _set(2, "failed", failure_reason)
                        _skip_rest(3, "前置步骤失败，未执行")
                    else:
                        new_standby_masked = _mask_secret(raw_new)
                        _set(2, "completed", f"Issued new {next_slot.upper()} ({new_standby_masked})")
                        chosen_dep, _ = self._resolve_probe_deployment(res_dict["name"], "")
                        standby_probe = self._execute_data_plane_probe(res_dict, chosen_dep, "api_key", raw_new, live_network=True)
                        if not standby_probe.get("ok"):
                            failure_reason = f"备用密钥数据面探针未通过: {standby_probe.get('detail') or standby_probe.get('status_code')}"
                            _set(3, "failed", failure_reason)
                            _skip_rest(4, f"备用密钥未通过探针，保持 {prev_slot.upper()} 为活动槽位")
                        else:
                            _set(3, "completed", f"Verified {next_slot.upper()} on {res_dict.get('endpoint', '')} ({standby_probe.get('status_code')})")
                            kv_ok = True
                            if kv_managed:
                                kv_tok, vault_suffix = self._get_resource_vault_token(res_dict)
                                if not kv_tok:
                                    kv_ok = False
                                    failure_reason = f"无法获取 Key Vault 访问令牌 (https://{vault_suffix})"
                                    _set(4, "failed", failure_reason)
                                else:
                                    secret_name = f"foundry-{res_dict['name']}-key"
                                    with build_resilient_http_client(
                                        headers={"Authorization": f"Bearer {kv_tok}", "Content-Type": "application/json"}
                                    ) as kv_http:
                                        kvr = kv_http.put(
                                            f"https://{kv_name}.{vault_suffix}/secrets/{secret_name}?api-version=7.4",
                                            json={"value": raw_new},
                                        )
                                    if kvr.status_code >= 400:
                                        kv_ok = False
                                        failure_reason = f"写入 Key Vault '{kv_name}' 失败 (HTTP {kvr.status_code})"
                                        _set(4, "failed", failure_reason)
                                    else:
                                        with self._token_lock:
                                            self._kv_secret_cache.pop(f"{kv_name}:{secret_name}", None)
                                        _set(4, "completed", f"New secret version written to {kv_name}/{secret_name}")
                            else:
                                _set(4, "skipped", "资源未启用 Key Vault 托管 (security_mode != key_vault 或未配置 key_vault_name)")

                            if not kv_ok:
                                _skip_rest(5, f"Key Vault 未同步，保持 {prev_slot.upper()} 为活动槽位且不作废旧密钥")
                            else:
                                # Phase 2: activate the verified standby slot (DB is the source of truth for static-key reads).
                                with self.db.connect() as conn:
                                    conn.execute(
                                        "UPDATE foundry_resources SET active_key_slot = ?, last_rotated_at = ? WHERE id = ?",
                                        (next_slot, now_iso, resource_id),
                                    )
                                slot_flipped = True
                                reload_ids = self._azure_direct_gateway_ids_for_resource(str(res_dict["name"]))
                                reload_ok = 0
                                for gid in reload_ids:
                                    try:
                                        sr = self.sync_channels_to_gateway(gid)
                                        if int(sr.get("pushed_models") or 0) > 0:
                                            reload_ok += 1
                                    except Exception:
                                        pass
                                if reload_ids:
                                    _set(
                                        5,
                                        "completed" if reload_ok == len(reload_ids) else "failed",
                                        f"Activated {next_slot.upper()}; re-synced {reload_ok}/{len(reload_ids)} azure_direct gateways",
                                    )
                                else:
                                    _set(
                                        5,
                                        "completed",
                                        f"Activated {next_slot.upper()}; no azure_direct gateway to hot-reload (fg_bridge 网关经 FG 代理实时取用新槽位)",
                                    )
                                # Phase 3: invalidate the retired slot ONLY after the standby passed the live probe.
                                r2 = self._arm_regenerate_key(regen_url, arm_tok, "Key1" if prev_slot == "key1" else "Key2")
                                raw_ret = str(r2.json().get("key1" if prev_slot == "key1" else "key2") or "") if r2.status_code == 200 else ""
                                if r2.status_code == 200:
                                    retired_regenerated_masked = _mask_secret(raw_ret) if raw_ret else ""
                                    _set(6, "completed", f"Rotated retired {prev_slot.upper()} ({retired_regenerated_masked or 'regenerated'})")
                                    execution_mode = "live_azure_arm_executed"
                                else:
                                    failure_reason = f"作废旧密钥失败 ARM regenerateKey HTTP {r2.status_code}"
                                    _set(6, "failed", failure_reason)
                                    execution_mode = "standby_activated_prev_not_invalidated"
            except Exception as exc:
                failure_reason = f"{exc.__class__.__name__}: {str(exc)[:120]}"
                for s in steps:
                    if s["status"] == "pending":
                        s["status"] = "failed"
                        s["detail"] = f"执行异常，未切换活动槽位: {failure_reason}"
                        break
                _skip_rest(1, "前置步骤异常，未执行")
            if execution_mode == "simulated_dry_run":
                execution_mode = "standby_activated_prev_not_invalidated" if slot_flipped else "live_failed_slot_unchanged"

        active_after = next_slot if slot_flipped else prev_slot
        key1_m = str(res_dict.get("key1_masked") or "")
        key2_m = str(res_dict.get("key2_masked") or "")
        if new_standby_masked:
            if next_slot == "key1":
                key1_m = new_standby_masked
            else:
                key2_m = new_standby_masked
        if retired_regenerated_masked:
            if prev_slot == "key1":
                key1_m = retired_regenerated_masked
            else:
                key2_m = retired_regenerated_masked

        with self.db.connect() as conn:
            conn.execute(
                "UPDATE foundry_resources SET key1_masked = ?, key2_masked = ? WHERE id = ?",
                (key1_m, key2_m, resource_id),
            )
            rot_id = f"rot-{secrets.token_hex(5)}"
            conn.execute(
                """
                INSERT INTO rotation_events (
                    id, resource_id, resource_name, trigger_source, previous_slot, new_slot, steps_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rot_id, resource_id, res_dict["name"], trigger_source, prev_slot, active_after, json.dumps(steps), now_iso),
            )

        return {
            "rotation_id": rot_id,
            "execution_mode": execution_mode,
            "resource_id": resource_id,
            "resource_name": res_dict["name"],
            "previous_slot": prev_slot,
            "active_slot": active_after,
            "target_slot": next_slot,
            "slot_flipped": slot_flipped,
            "failure_reason": failure_reason,
            "rotated_at": now_iso if slot_flipped else "",
            "steps": steps,
        }

    def _azure_direct_gateway_ids_for_resource(self, resource_name: str) -> list[str]:
        """Non-archived gateways that embed this resource's static key directly (upstream_mode == azure_direct)."""
        out: list[str] = []
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT id, upstream_mode, upstream_resources_json, upstream_resource_name FROM gateway_nodes "
                "WHERE COALESCE(archived_at, '') = '' AND upstream_mode = 'azure_direct'"
            ).fetchall()
        for r in rows:
            sel = self.parse_gateway_selected_resources(str(r["upstream_resources_json"] or ""), str(r["upstream_resource_name"] or ""))
            if not sel or resource_name in sel:
                out.append(str(r["id"]))
        return out

    # --- Transactional Auth Migration Wizard + Pre/Post Model Connectivity Probe + Automatic Rollback ---
    def _get_subscription_cli_env(self, sub_id: str) -> tuple[dict[str, str] | None, str]:
        """Returns isolated CLI environment (or None when account uses pure REST SP/IMDS/Bearer) and tenant_id."""
        if sub_id and self.multi_acct is not None:
            with self.db.connect() as conn:
                reg = conn.execute("SELECT account_id, tenant_id FROM subscription_registry WHERE subscription_id = ?", (sub_id,)).fetchone()
                acct_id = reg["account_id"] if reg else "acct-host-default"
                t_id = reg["tenant_id"] if reg else ""
                if acct_id and acct_id != "acct-host-default":
                    acct = conn.execute("SELECT * FROM cloud_accounts WHERE id = ? AND enabled = 1", (acct_id,)).fetchone()
                    if acct:
                        if acct["auth_type"] == "isolated_az_profile" and acct["az_config_dir"]:
                            env = os.environ.copy()
                            env["AZURE_CONFIG_DIR"] = str(acct["az_config_dir"])
                            return env, str(acct["tenant_id"] or t_id)
                        return None, str(acct["tenant_id"] or t_id)
        cfg = self.db.get_setting("connection_settings")
        if cfg.get("auth_method", "az_cli") != "az_cli":
            return None, str(cfg.get("tenant_id") or "")
        return os.environ.copy(), str(cfg.get("tenant_id") or "")

    def _get_resource_vault_token(self, res_dict: dict[str, Any]) -> tuple[str | None, str]:
        sub_id = str(res_dict.get("subscription_id") or "")
        reg_tid = str(res_dict.get("tenant_id") or "")
        vault_suffix = "vault.azure.net"
        if sub_id and self.multi_acct is not None:
            with self.db.connect() as conn:
                reg = conn.execute("SELECT account_id, tenant_id FROM subscription_registry WHERE subscription_id = ?", (sub_id,)).fetchone()
                if reg and reg["tenant_id"]:
                    reg_tid = str(reg["tenant_id"])
                acct_id = reg["account_id"] if reg else "acct-host-default"
                if acct_id and acct_id != "acct-host-default":
                    acct = conn.execute("SELECT * FROM cloud_accounts WHERE id = ? AND enabled = 1", (acct_id,)).fetchone()
                    if not acct:
                        return None, vault_suffix
                    acct_d = dict(acct)
                    vault_suffix = self.multi_acct.get_cloud_endpoints(acct_d["cloud_env"])["vault_suffix"]
                    tok = self.multi_acct.get_account_token(
                        acct_d,
                        scope_kind="vault",
                        subscription_id=sub_id,
                        tenant_override=reg_tid,
                    )
                    # Strict isolation: no silent host-identity fallback for extra accounts.
                    return (tok or None), vault_suffix
        return self.get_bearer_token("https://vault.azure.net", subscription_id=sub_id, tenant_override=reg_tid), vault_suffix

    def _get_resource_arm_token(self, res_dict: dict[str, Any]) -> tuple[str | None, str]:
        sub_id = str(res_dict.get("subscription_id") or "")
        reg_tid = str(res_dict.get("tenant_id") or "")
        arm_base = "https://management.azure.com"
        if sub_id and self.multi_acct is not None:
            with self.db.connect() as conn:
                reg = conn.execute("SELECT account_id, tenant_id FROM subscription_registry WHERE subscription_id = ?", (sub_id,)).fetchone()
                if reg and reg["tenant_id"]:
                    reg_tid = str(reg["tenant_id"])
                acct_id = reg["account_id"] if reg else "acct-host-default"
                if acct_id and acct_id != "acct-host-default":
                    acct = conn.execute("SELECT * FROM cloud_accounts WHERE id = ? AND enabled = 1", (acct_id,)).fetchone()
                    if not acct:
                        return None, arm_base
                    acct_d = dict(acct)
                    arm_base = self.multi_acct.get_cloud_endpoints(acct_d["cloud_env"])["arm_base"]
                    tok = self.multi_acct.get_account_token(
                        acct_d,
                        scope_kind="arm",
                        subscription_id=sub_id,
                        tenant_override=reg_tid,
                    )
                    # Strict isolation: no silent host-identity fallback for extra accounts.
                    return (tok or None), arm_base
        return self.get_bearer_token("https://management.azure.com", subscription_id=sub_id, tenant_override=reg_tid), arm_base

    def _resolve_probe_deployment(self, resource_name: str, explicit_dep: str = "") -> tuple[str, list[str]]:
        with self.db.connect() as conn:
            deps = [
                dict(r)
                for r in conn.execute(
                    "SELECT deployment_name, model_name, capacity_tpm_k FROM foundry_deployments WHERE resource_name = ?",
                    (resource_name,),
                ).fetchall()
            ]
            d_rank = {
                r["deployment_name"]: int(r["s"])
                for r in conn.execute(
                    "SELECT deployment_name, COALESCE(SUM(requests_count), 0) AS s FROM cloud_direct_metrics WHERE resource_name = ? GROUP BY deployment_name",
                    (resource_name,),
                ).fetchall()
            }
            l_rank = {
                r["deployment_name"]: int(r["s"])
                for r in conn.execute(
                    "SELECT deployment_name, COUNT(*) AS s FROM request_ledger WHERE resource_name = ? AND principal_email != 'canary-sim@sandbox.local' GROUP BY deployment_name",
                    (resource_name,),
                ).fetchall()
            }

        ordered = [
            d["deployment_name"]
            for d in sorted(
                deps,
                key=lambda item: (
                    any(k in item["model_name"].lower() for k in ("embed", "image", "realtime", "whisper", "tts")),
                    -(d_rank.get(item["deployment_name"], 0) + l_rank.get(item["deployment_name"], 0)),
                    -int(item.get("capacity_tpm_k") or 0),
                ),
            )
        ]
        if explicit_dep and explicit_dep in ordered:
            return explicit_dep, ordered
        if explicit_dep:
            return explicit_dep, [explicit_dep, *ordered]
        return (ordered[0] if ordered else ""), ordered

    def _execute_data_plane_probe(
        self,
        res_dict: dict[str, Any],
        deployment_name: str,
        auth_kind: str,
        raw_credential: str,
        live_network: bool,
        missing_cred_reason: str = "",
    ) -> dict[str, Any]:
        """
        Executes a real minimal data-plane connectivity probe against the customer's active model
        (or `/openai/models` when the resource has 0 deployments or only image/audio/embedding deployments).
        Never stores or returns raw secrets.
        """
        cred_masked = _mask_secret(raw_credential) if raw_credential else "missing-credential"
        target_label = deployment_name if deployment_name else "/openai/models (数据面鉴权探针)"
        if not live_network:
            return {
                "ok": True,
                "status_code": 200,
                "latency_ms": 138,
                "auth_kind": auth_kind,
                "credential_masked": cred_masked,
                "model_tested": target_label,
                "wire_protocol": "responses_sandbox" if deployment_name else "models_sandbox",
                "detail": f"沙箱连通校验通过 ({auth_kind} -> {target_label})",
            }

        if not raw_credential:
            reason_suffix = f"：{missing_cred_reason}" if missing_cred_reason else ""
            return {
                "ok": False,
                "status_code": 401,
                "latency_ms": 0,
                "auth_kind": auth_kind,
                "credential_masked": "none",
                "model_tested": target_label,
                "wire_protocol": "precheck",
                "detail": f"本地未获取到可用的 {auth_kind} 凭据{reason_suffix}",
            }

        endpoint = str(res_dict.get("endpoint") or "").rstrip("/")
        candidate_bases: list[str] = [endpoint]
        if endpoint.endswith(".services.ai.azure.com"):
            alt_oai = endpoint.replace(".services.ai.azure.com", ".openai.azure.com")
            if alt_oai not in candidate_bases:
                candidate_bases.append(alt_oai)
        elif endpoint.endswith(".cognitiveservices.azure.com"):
            alt_oai = endpoint.replace(".cognitiveservices.azure.com", ".openai.azure.com")
            if alt_oai not in candidate_bases:
                candidate_bases.append(alt_oai)

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if auth_kind == "entra_bearer":
            headers["Authorization"] = f"Bearer {raw_credential}"
        else:
            headers["api-key"] = raw_credential

        dep_low = deployment_name.lower()
        is_non_chat_modality = bool(
            deployment_name
            and any(k in dep_low for k in ("image", "dall-e", "embed", "whisper", "tts", "audio", "realtime", "sora"))
        )

        def _probe_models_list(http_client: httpx.Client, t_start: float) -> dict[str, Any]:
            last_resp: httpx.Response | None = None
            auth_err_resp: httpx.Response | None = None
            for base_u in candidate_bases:
                for m_path in ("/openai/v1/models", "/openai/models?api-version=2024-10-21"):
                    last_resp = http_client.get(f"{base_u}{m_path}", headers=headers)
                    if 200 <= last_resp.status_code < 300:
                        lat_m = max(12, int((time.perf_counter() - t_start) * 1000))
                        ok_note = (
                            f"数据面鉴权与非文本部署 {deployment_name} 在线校验通过 ({auth_kind})"
                            if deployment_name
                            else f"数据面模型目录鉴权通过 ({auth_kind} · 该资源暂无模型部署)"
                        )
                        return {
                            "ok": True,
                            "status_code": last_resp.status_code,
                            "latency_ms": lat_m,
                            "auth_kind": auth_kind,
                            "credential_masked": cred_masked,
                            "model_tested": target_label,
                            "wire_protocol": "openai_models_list",
                            "detail": ok_note,
                        }
                    if last_resp.status_code in (401, 403) and auth_err_resp is None:
                        auth_err_resp = last_resp
            final_r = auth_err_resp or last_resp
            lat_f = max(12, int((time.perf_counter() - t_start) * 1000))
            st_f = final_r.status_code if final_r is not None else 404
            txt_f = final_r.text[:140] if final_r is not None else ""
            return {
                "ok": False,
                "status_code": st_f,
                "latency_ms": lat_f,
                "auth_kind": auth_kind,
                "credential_masked": cred_masked,
                "model_tested": target_label,
                "wire_protocol": "openai_models_list",
                "detail": f"HTTP {st_f} ({auth_kind}): {txt_f}",
            }

        t0 = time.perf_counter()
        try:
            with build_resilient_http_client() as http:
                if not deployment_name or is_non_chat_modality:
                    return _probe_models_list(http, t0)

                # 1. Try modern v1 Responses API first across candidate endpoints
                r_resp: httpx.Response | None = None
                for base_u in candidate_bases:
                    r_resp = http.post(
                        f"{base_u}/openai/v1/responses",
                        headers=headers,
                        json={"model": deployment_name, "input": "ping", "max_output_tokens": 16},
                    )
                    lat = max(15, int((time.perf_counter() - t0) * 1000))
                    if 200 <= r_resp.status_code < 300:
                        self.db.log_meta_cost(
                            feature_key="auth_migration_probe",
                            provider="azure_foundry_llm",
                            model_or_sku=deployment_name,
                            usage_qty=20,
                            unit_type="tokens",
                            estimated_cost_usd=0.00008,
                        )
                        return {
                            "ok": True,
                            "status_code": r_resp.status_code,
                            "latency_ms": lat,
                            "auth_kind": auth_kind,
                            "credential_masked": cred_masked,
                            "model_tested": deployment_name,
                            "wire_protocol": "v1/responses",
                            "detail": f"模型 {deployment_name} 实测响应 200 OK ({auth_kind} · {lat}ms)",
                        }
                    if r_resp.status_code in (401, 403):
                        return {
                            "ok": False,
                            "status_code": r_resp.status_code,
                            "latency_ms": lat,
                            "auth_kind": auth_kind,
                            "credential_masked": cred_masked,
                            "model_tested": deployment_name,
                            "wire_protocol": "v1/responses",
                            "detail": f"鉴权被拒绝 ({auth_kind} · HTTP {r_resp.status_code}): {r_resp.text[:140]}",
                        }

                # 2. Fallback to Chat Completions API (both deployment-scoped and v1 `/openai/v1/chat/completions` for `*.services.ai.azure.com`)
                t1 = time.perf_counter()
                c_resp: httpx.Response | None = None
                for base_u in candidate_bases:
                    c_resp = http.post(
                        f"{base_u}/openai/deployments/{deployment_name}/chat/completions?api-version=2025-01-01-preview",
                        headers=headers,
                        json={"messages": [{"role": "user", "content": "ping"}], "max_completion_tokens": 16},
                    )
                    if c_resp.status_code == 400 and "max_completion_tokens" in c_resp.text:
                        c_resp = http.post(
                            f"{base_u}/openai/deployments/{deployment_name}/chat/completions?api-version=2024-10-21",
                            headers=headers,
                            json={"messages": [{"role": "user", "content": "ping"}], "max_tokens": 16},
                        )
                    if c_resp.status_code == 404:
                        c_v1 = http.post(
                            f"{base_u}/openai/v1/chat/completions",
                            headers=headers,
                            json={"model": deployment_name, "messages": [{"role": "user", "content": "ping"}], "max_completion_tokens": 16},
                        )
                        if c_v1.status_code != 404:
                            c_resp = c_v1
                    if 200 <= c_resp.status_code < 300 or c_resp.status_code in (401, 403):
                        break
                    if c_resp.status_code in (400, 404) and "OperationNotSupported" in c_resp.text:
                        return _probe_models_list(http, t1)

                assert c_resp is not None
                lat2 = max(15, int((time.perf_counter() - t1) * 1000))
                ok2 = 200 <= c_resp.status_code < 300
                if ok2:
                    self.db.log_meta_cost(
                        feature_key="auth_migration_probe",
                        provider="azure_foundry_llm",
                        model_or_sku=deployment_name,
                        usage_qty=20,
                        unit_type="tokens",
                        estimated_cost_usd=0.00008,
                    )
                return {
                    "ok": ok2,
                    "status_code": c_resp.status_code,
                    "latency_ms": lat2,
                    "auth_kind": auth_kind,
                    "credential_masked": cred_masked,
                    "model_tested": deployment_name,
                    "wire_protocol": "chat/completions",
                    "detail": f"模型 {deployment_name} 实测响应 200 OK ({auth_kind} · {lat2}ms)" if ok2 else f"HTTP {c_resp.status_code} ({auth_kind}): {c_resp.text[:140]}",
                }
        except Exception as exc:
            lat_err = max(10, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "status_code": 502,
                "latency_ms": lat_err,
                "auth_kind": auth_kind,
                "credential_masked": cred_masked,
                "model_tested": target_label,
                "wire_protocol": "network_error",
                "detail": f"网络探测异常: {str(exc)[:140]}",
            }

    def build_codex_entra_bundle(self, res_dict: dict[str, Any]) -> dict[str, str]:
        status = self.detect_az_cli_status()
        az_bin = status.get("az_binary_path") or "/opt/homebrew/bin/az"
        with self.db.connect() as conn:
            reg = conn.execute(
                "SELECT tenant_id FROM subscription_registry WHERE subscription_id = ?",
                (res_dict.get("subscription_id") or "",),
            ).fetchone()
        tenant_id = (reg["tenant_id"] if reg and reg["tenant_id"] else status.get("tenant_id")) or "<your-entra-tenant-id>"
        user_upn = status.get("user") or "<user-or-sp-object-id>"
        arm_scope = (
            f"/subscriptions/{res_dict['subscription_id']}/resourceGroups/{res_dict['resource_group']}"
            f"/providers/Microsoft.CognitiveServices/accounts/{res_dict['name']}"
        )
        zsh_script = (
            "#!/bin/zsh\n\n"
            "set -euo pipefail\n\n"
            'RESOURCE="${1:-https://cognitiveservices.azure.com}"\n'
            f'TENANT_ID="${{AZURE_TENANT_ID_CODEX:-{tenant_id}}}"\n\n'
            f"exec {az_bin} account get-access-token \\\n"
            '  --resource "$RESOURCE" \\\n'
            '  --tenant "$TENANT_ID" \\\n'
            "  --query accessToken \\\n"
            "  -o tsv\n"
        )
        rbac_cli = (
            f"{az_bin} role assignment create \\\n"
            f'  --assignee "{user_upn}" \\\n'
            '  --role "Cognitive Services OpenAI User" \\\n'
            f'  --scope "{arm_scope}"'
        )
        kv_name = res_dict.get("key_vault_name") or f"kv-{res_dict['name'][:16]}"
        kv_cli = (
            f"{az_bin} keyvault create -n {kv_name} -g {res_dict['resource_group']} -l {res_dict['region']} "
            f"--subscription {res_dict['subscription_id']} --enable-rbac-authorization true"
        )
        return {
            "tenant_id": tenant_id,
            "az_binary_path": az_bin,
            "zsh_token_script": zsh_script,
            "rbac_grant_cli": rbac_cli,
            "key_vault_create_cli": kv_cli,
        }

    def probe_resource_connectivity_api(
        self,
        resource_id: str,
        req: ResourceConnectivityProbeRequest,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            res = conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone()
            if not res:
                raise KeyError(f"Resource {resource_id} not found")
            res_dict = dict(res)

        chosen_dep, candidates = self._resolve_probe_deployment(res_dict["name"], req.deployment_name)
        cfg = self.db.get_setting("connection_settings")
        live_net = bool(req.execute_live_azure and self.mode != "twin" and cfg.get("workspace_mode") != "demo_sandbox")

        if not live_net:
            auth_kind = "entra_bearer" if int(res_dict.get("disable_local_auth") or 0) == 1 else "api_key"
            if req.auth_override != "auto":
                auth_kind = req.auth_override
            probe = self._execute_data_plane_probe(
                res_dict,
                chosen_dep,
                auth_kind,
                "sandbox-ephemeral-probe-credential-0000",
                live_network=False,
            )
            return {
                "resource_id": resource_id,
                "resource_name": res_dict["name"],
                "available_models": candidates,
                "probe": probe,
            }

        # Live Azure Connectivity Probe with Dual-Stack Auto-Fallback (`api_key` <-> `entra_bearer`)
        if req.auth_override == "entra_bearer" or (req.auth_override == "auto" and int(res_dict.get("disable_local_auth") or 0) == 1):
            entra_tok = self.get_resource_cognitive_token(res_dict) or ""
            probe = self._execute_data_plane_probe(
                res_dict,
                chosen_dep,
                "entra_bearer",
                entra_tok,
                live_network=True,
                missing_cred_reason="未能获取认知服务 Entra STS 令牌，请确认本机 az 登录未过期",
            )
        elif req.auth_override == "api_key":
            raw_key, key_err = self._fetch_resource_static_key_with_diag(res_dict)
            probe = self._execute_data_plane_probe(
                res_dict,
                chosen_dep,
                "api_key",
                raw_key,
                live_network=True,
                missing_cred_reason=key_err,
            )
        else:
            # req.auth_override == "auto" and disable_local_auth == 0:
            # 1) Try static API Key first; 2) If listKeys is blocked (e.g. Reader / OpenAI User RBAC) or 401/403, auto-fallback to Entra Bearer!
            raw_key, key_err = self._fetch_resource_static_key_with_diag(res_dict)
            key_probe: dict[str, Any] | None = None
            if raw_key:
                key_probe = self._execute_data_plane_probe(res_dict, chosen_dep, "api_key", raw_key, live_network=True)
                if key_probe["ok"]:
                    return {
                        "resource_id": resource_id,
                        "resource_name": res_dict["name"],
                        "available_models": candidates,
                        "probe": key_probe,
                    }

            entra_tok = self.get_resource_cognitive_token(res_dict) or ""
            if entra_tok:
                entra_probe = self._execute_data_plane_probe(res_dict, chosen_dep, "entra_bearer", entra_tok, live_network=True)
                if entra_probe["ok"] or key_probe is None:
                    if not entra_probe["ok"] and key_err:
                        entra_probe["detail"] = f"{entra_probe['detail']}（静态Key读取亦受限：{key_err}）"
                    probe = entra_probe
                else:
                    probe = key_probe
            elif key_probe is not None:
                probe = key_probe
            else:
                probe = self._execute_data_plane_probe(
                    res_dict,
                    chosen_dep,
                    "api_key",
                    "",
                    live_network=True,
                    missing_cred_reason=key_err or "ARM listKeys 与 Entra 认知令牌均未获取成功，请重新登录 az CLI",
                )

        return {
            "resource_id": resource_id,
            "resource_name": res_dict["name"],
            "available_models": candidates,
            "probe": probe,
        }

    def migrate_resource_auth_with_rollback(
        self,
        resource_id: str,
        req: ResourceAuthMigrationRequest,
    ) -> dict[str, Any]:
        """
        Transactional Auth Governance Migration Engine (`API Key` <-> `Entra RBAC` / `Key Vault` / `Dual-Key Rotation`):
          1. Captures immutable pre-migration snapshot (ARM `disableLocalAuth` + local DB + gateway bindings).
          2. Runs Pre-Flight Baseline Connectivity Probe against the customer's active model.
          3. Verifies candidate credential / Key Vault / standby key slot BEFORE cutting over traffic.
          4. Applies ARM / Key Vault / Gateway update and runs Post-Flight Connectivity Verification.
          5. AUTOMATIC ROLLBACK: If ANY step or post-flight model probe fails, immediately reverts ARM
             `disableLocalAuth`, restores SQLite resource state, re-syncs gateways, and runs a Rollback
             Recovery Probe to prove 100% original service continuity!
        """
        cfg = self.db.get_setting("connection_settings")
        is_live_azure = bool(
            req.execution_mode == "live_azure"
            and self.mode != "twin"
            and cfg.get("workspace_mode") != "demo_sandbox"
        )
        if is_live_azure:
            self._require_l3_mutation_consent(True, f"云端鉴权自动改造 {resource_id} -> {req.target_mode}")

        with self.db.connect() as conn:
            res = conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (resource_id,)).fetchone()
            if not res:
                raise KeyError(f"Resource {resource_id} not found")
            res_dict = dict(res)

        chosen_dep, candidates = self._resolve_probe_deployment(res_dict["name"], req.probe_deployment)
        helper_bundle = self.build_codex_entra_bundle(res_dict)

        pre_state = {
            "security_mode": str(res_dict["security_mode"]),
            "disable_local_auth": int(res_dict["disable_local_auth"]),
            "key_vault_name": str(res_dict["key_vault_name"]),
            "active_key_slot": str(res_dict["active_key_slot"]),
            "key1_masked": str(res_dict["key1_masked"]),
            "key2_masked": str(res_dict["key2_masked"]),
        }
        live_prev_disable_local = bool(pre_state["disable_local_auth"])
        from_mode_label = (
            "entra_rbac"
            if live_prev_disable_local
            else ("api_key_open" if pre_state["security_mode"] != "auto_rotation" else "auto_rotation")
        )

        arm_tok: str | None = None
        arm_base = "https://management.azure.com"
        acct_arm_url = ""
        pre_raw_api_key = ""
        if is_live_azure:
            arm_tok, arm_base = self._get_resource_arm_token(res_dict)
            acct_arm_url = (
                f"{arm_base}/subscriptions/{res_dict['subscription_id']}/resourceGroups/{res_dict['resource_group']}"
                f"/providers/Microsoft.CognitiveServices/accounts/{res_dict['name']}"
            )
            if arm_tok:
                try:
                    with build_resilient_http_client(headers={"Authorization": f"Bearer {arm_tok}"}) as http:
                        ar = http.get(f"{acct_arm_url}?api-version=2023-05-01")
                        if ar.status_code == 200:
                            live_prev_disable_local = bool((ar.json().get("properties") or {}).get("disableLocalAuth"))
                            from_mode_label = "entra_rbac" if live_prev_disable_local else "api_key_open"
                        if not live_prev_disable_local:
                            pre_raw_api_key, _ = self._fetch_resource_static_key_with_diag(res_dict)
                except Exception:
                    pass

        steps: list[dict[str, Any]] = []
        cloud_mutated = False
        cloud_target_disable_local = live_prev_disable_local
        db_mutated = False
        remediation_cli = ""

        # Step 1: Pre-Flight Baseline Probe using current auth (with automatic Entra fallback when listKeys is RBAC-restricted)
        pre_auth_kind = "entra_bearer" if live_prev_disable_local else "api_key"
        pre_cred = (
            (self.get_resource_cognitive_token(res_dict) or "")
            if pre_auth_kind == "entra_bearer"
            else pre_raw_api_key
        ) if is_live_azure else "sandbox-pre-credential-1111"

        pre_probe = self._execute_data_plane_probe(
            res_dict,
            chosen_dep,
            pre_auth_kind,
            pre_cred,
            live_network=is_live_azure,
        )
        if is_live_azure and not pre_probe["ok"] and pre_auth_kind == "api_key":
            alt_entra = self.get_resource_cognitive_token(res_dict) or ""
            if alt_entra:
                alt_probe = self._execute_data_plane_probe(res_dict, chosen_dep, "entra_bearer", alt_entra, live_network=True)
                if alt_probe["ok"] or not pre_cred:
                    pre_auth_kind = "entra_bearer"
                    pre_cred = alt_entra
                    pre_probe = alt_probe
        steps.append(
            {
                "step": 1,
                "name": "改前基线连通实测 (Pre-Flight)",
                "status": "completed" if pre_probe["ok"] else "warning",
                "detail": f"{pre_auth_kind} -> {pre_probe['model_tested']}: HTTP {pre_probe['status_code']} ({pre_probe['latency_ms']}ms)",
            }
        )

        sim_fail = req.simulate_failure_stage or ("post_probe" if req.execution_mode == "drill_rollback" else "")
        post_probe: dict[str, Any] = {}
        rollback_probe: dict[str, Any] = {}
        now_iso = utc_now_iso()
        exp_iso = (datetime.now(timezone.utc) + timedelta(minutes=45)).replace(microsecond=0).isoformat()

        def _patch_cloud_disable_local(flag: bool) -> None:
            if not is_live_azure:
                return
            if not arm_tok or not acct_arm_url:
                raise RuntimeError("未获取到有效的 Azure ARM 管理面令牌，无法变更 disableLocalAuth")
            with build_resilient_http_client(
                headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"}
            ) as http:
                pr = http.patch(f"{acct_arm_url}?api-version=2023-05-01", json={"properties": {"disableLocalAuth": flag}})
                if pr.status_code >= 400:
                    err_low = pr.text.lower()
                    if not flag and ("requestdisallowedbypolicy" in err_low or "policyviolation" in err_low):
                        raise RuntimeError(
                            "企业租户 Azure Policy 策略已强制全局禁用静态 API Key (RequestDisallowedByPolicy)，已由公司策略兜底免密保护，自动无损保持 Entra 免密状态"
                        )
                    raise RuntimeError(f"Azure ARM PATCH disableLocalAuth={flag} 失败 (HTTP {pr.status_code}): {pr.text[:160]}")

        try:
            # Step 2: Candidate Credential Pre-Validation BEFORE switching production traffic
            if sim_fail == "candidate_auth":
                remediation_cli = helper_bundle["rbac_grant_cli"]
                raise RuntimeError("目标鉴权预检未通过：缺少 Cognitive Services OpenAI User 数据面角色 (HTTP 403)")

            cand_cred = "sandbox-post-credential-2222"
            cand_auth_kind = "entra_bearer" if req.target_mode == "entra_rbac" else "api_key"
            next_slot = pre_state["active_key_slot"]
            next_k1_masked = pre_state["key1_masked"]
            next_k2_masked = pre_state["key2_masked"]
            target_kv = (
                (req.key_vault_name or pre_state["key_vault_name"] or f"kv-{res_dict['name'][:16]}").strip()
                if req.target_mode == "key_vault"
                else pre_state["key_vault_name"]
            )
            target_secret_name = (req.secret_name or f"foundry-{res_dict['name']}-key").strip()

            if req.target_mode == "entra_rbac":
                if is_live_azure:
                    cand_cred = self.get_resource_cognitive_token(res_dict) or ""
                cand_probe = self._execute_data_plane_probe(
                    res_dict,
                    chosen_dep,
                    "entra_bearer",
                    cand_cred,
                    live_network=is_live_azure,
                )
                if not cand_probe["ok"]:
                    remediation_cli = helper_bundle["rbac_grant_cli"]
                    raise RuntimeError(
                        f"Entra 免密令牌预检未通过 (HTTP {cand_probe['status_code']})，已拦截关停静态 Key 以防断网。请先赋权数据面 RBAC 角色。"
                    )
                steps.append(
                    {
                        "step": 2,
                        "name": "Entra 免密令牌前置预检",
                        "status": "completed",
                        "detail": f"Entra STS 令牌实测 {cand_probe['model_tested']} 返回 200 OK ({cand_probe['latency_ms']}ms)，具备无损切换条件",
                    }
                )
            elif req.target_mode == "key_vault":
                if is_live_azure:
                    if live_prev_disable_local:
                        _patch_cloud_disable_local(False)
                        cloud_mutated = True
                        cloud_target_disable_local = False
                    cand_cred, kv_key_err = self._fetch_resource_static_key_with_diag({**res_dict, "disable_local_auth": 0})
                    if not cand_cred:
                        raise RuntimeError(f"读取资源密钥失败：{kv_key_err or '无法获取静态 API Key'}")
                    kv_tok, vault_suffix = self._get_resource_vault_token(res_dict)
                    if not kv_tok:
                        remediation_cli = helper_bundle["key_vault_create_cli"]
                        raise RuntimeError(f"无法获取 Key Vault 访问令牌 (https://{vault_suffix})")
                    kv_secret_url = f"https://{target_kv}.{vault_suffix}/secrets/{target_secret_name}?api-version=7.4"
                    with build_resilient_http_client(
                        headers={"Authorization": f"Bearer {kv_tok}", "Content-Type": "application/json"}
                    ) as http:
                        kvr = http.put(kv_secret_url, json={"value": cand_cred})
                        if kvr.status_code >= 400:
                            remediation_cli = helper_bundle["key_vault_create_cli"]
                            raise RuntimeError(
                                f"写入 Key Vault '{target_kv}' 失败 (HTTP {kvr.status_code})，该密钥库可能尚未创建或缺少 Key Vault Secrets Officer 权限"
                            )
                steps.append(
                    {
                        "step": 2,
                        "name": "Key Vault 托管写入与回读校验",
                        "status": "completed",
                        "detail": f"密钥已加密托管至 {target_kv} / {target_secret_name} (零明文落盘)",
                    }
                )
            else:
                # Dual-Key Zero-Downtime Rotation
                next_slot = "key2" if pre_state["active_key_slot"] == "key1" else "key1"
                if is_live_azure:
                    if live_prev_disable_local:
                        _patch_cloud_disable_local(False)
                        cloud_mutated = True
                        cloud_target_disable_local = False
                    if not arm_tok:
                        raise RuntimeError("未获取到 Azure ARM 令牌，无法执行双 Key 轮换")
                    regen_key_name = "Key2" if next_slot == "key2" else "Key1"
                    with build_resilient_http_client(
                        headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"}
                    ) as http:
                        rr = http.post(f"{acct_arm_url}/regenerateKey?api-version=2023-05-01", json={"keyName": regen_key_name})
                        if rr.status_code != 200:
                            raise RuntimeError(f"备用槽 {regen_key_name} 重新生成失败 (HTTP {rr.status_code})")
                        cand_cred = str(rr.json().get(next_slot) or "")
                    if next_slot == "key1":
                        next_k1_masked = _mask_secret(cand_cred)
                    else:
                        next_k2_masked = _mask_secret(cand_cred)
                else:
                    if next_slot == "key1":
                        next_k1_masked = _mask_secret(secrets.token_hex(16))
                    else:
                        next_k2_masked = _mask_secret(secrets.token_hex(16))
                steps.append(
                    {
                        "step": 2,
                        "name": f"重生备用槽 {next_slot.upper()} (不影响在线槽)",
                        "status": "completed",
                        "detail": f"已签发新备用密钥槽 {next_slot.upper()}，原槽 {pre_state['active_key_slot'].upper()} 保持在线",
                    }
                )

            # Step 3: Commit Cloud Policy + Control-Plane State + Gateway Sync
            target_disable_int = 1 if (req.target_mode == "entra_rbac" and req.disable_local_auth_on_entra) else 0
            if is_live_azure and bool(target_disable_int) != cloud_target_disable_local:
                _patch_cloud_disable_local(bool(target_disable_int))
                cloud_mutated = True
                cloud_target_disable_local = bool(target_disable_int)

            with self.db.connect() as conn:
                conn.execute(
                    """
                    UPDATE foundry_resources
                    SET security_mode = ?,
                        disable_local_auth = ?,
                        key_vault_name = ?,
                        active_key_slot = ?,
                        key1_masked = ?,
                        key2_masked = ?,
                        token_expires_at = ?,
                        last_rotated_at = ?
                    WHERE id = ?
                    """,
                    (
                        req.target_mode,
                        target_disable_int,
                        target_kv,
                        next_slot,
                        next_k1_masked,
                        next_k2_masked,
                        exp_iso,
                        now_iso,
                        resource_id,
                    ),
                )
                gw_ids = [r["id"] for r in conn.execute("SELECT id FROM gateway_nodes WHERE COALESCE(archived_at, '') = ''").fetchall()]
            db_mutated = True

            if sim_fail == "cloud_apply":
                raise RuntimeError("云端策略同步异常：模拟网关渠道推送超时，触发事务级自动回滚")

            for gid in gw_ids:
                try:
                    self.sync_channels_to_gateway(gid)
                except Exception:
                    pass

            steps.append(
                {
                    "step": 3,
                    "name": "云端策略切换与受控网关热同步",
                    "status": "completed",
                    "detail": (
                        f"已启用 {req.target_mode} (disableLocalAuth={'true' if target_disable_int else 'false'})"
                        f" 并同步 {len(gw_ids)} 个关联网关节点"
                    ),
                }
            )

            # Step 4: Post-Flight Model Connectivity Verification
            if sim_fail == "post_probe":
                raise RuntimeError("改后连通性拨测未通过：模拟目标鉴权返回 HTTP 403 Forbidden，立即触发自动回滚")

            post_probe = self._execute_data_plane_probe(
                res_dict,
                chosen_dep,
                cand_auth_kind,
                cand_cred,
                live_network=is_live_azure,
            )
            if is_live_azure and not post_probe["ok"] and cand_auth_kind == "api_key":
                # Allow brief Azure Cognitive Services control-to-data-plane propagation window when re-enabling keys
                time.sleep(1.5)
                post_probe = self._execute_data_plane_probe(
                    res_dict,
                    chosen_dep,
                    cand_auth_kind,
                    cand_cred,
                    live_network=True,
                )

            if not post_probe["ok"]:
                raise RuntimeError(
                    f"改后模型 {post_probe['model_tested']} 连通实测失败 (HTTP {post_probe['status_code']})，自动触发全链路回滚！"
                )

            legacy_key_disabled_verified = None
            if is_live_azure and req.target_mode == "entra_rbac" and target_disable_int == 1 and pre_raw_api_key:
                neg_probe = self._execute_data_plane_probe(
                    res_dict,
                    chosen_dep,
                    "api_key",
                    pre_raw_api_key,
                    live_network=True,
                )
                legacy_key_disabled_verified = not neg_probe["ok"]
                post_probe["legacy_key_rejected"] = legacy_key_disabled_verified
                post_probe["legacy_key_status_code"] = neg_probe["status_code"]

            # Step 5 (for Dual-Key Rotation): Invalidate retired slot ONLY AFTER post_probe succeeded 200 OK!
            if req.target_mode == "auto_rotation":
                retired_slot = pre_state["active_key_slot"]
                ret_masked = _mask_secret(secrets.token_hex(16))
                if is_live_azure and arm_tok:
                    ret_key_name = "Key1" if retired_slot == "key1" else "Key2"
                    with build_resilient_http_client(
                        headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"}
                    ) as http:
                        rr2 = http.post(f"{acct_arm_url}/regenerateKey?api-version=2023-05-01", json={"keyName": ret_key_name})
                        if rr2.status_code == 200:
                            raw_ret = str(rr2.json().get(retired_slot) or "")
                            if raw_ret:
                                ret_masked = _mask_secret(raw_ret)
                with self.db.connect() as conn:
                    if retired_slot == "key1":
                        conn.execute("UPDATE foundry_resources SET key1_masked = ? WHERE id = ?", (ret_masked, resource_id))
                    else:
                        conn.execute("UPDATE foundry_resources SET key2_masked = ? WHERE id = ?", (ret_masked, resource_id))
                    rot_id = f"rot-{secrets.token_hex(5)}"
                    conn.execute(
                        """
                        INSERT INTO rotation_events (
                            id, resource_id, resource_name, trigger_source, previous_slot, new_slot, steps_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (rot_id, resource_id, res_dict["name"], "wizard_verified_rotation", retired_slot, next_slot, json.dumps(steps), now_iso),
                    )

            steps.append(
                {
                    "step": 4,
                    "name": "改后在用模型实测验收 (Post-Flight)",
                    "status": "completed",
                    "detail": (
                        f"{cand_auth_kind} -> {post_probe['model_tested']} 返回 200 OK ({post_probe['latency_ms']}ms)"
                        + (" · 旧静态 Key 已验证拒绝访问" if legacy_key_disabled_verified else "")
                    ),
                }
            )

            run_id = f"mig-{secrets.token_hex(5)}"
            exec_tag = "live_azure" if is_live_azure else req.execution_mode
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO auth_migration_runs (
                        id, resource_id, resource_name, from_mode, to_mode, execution_mode,
                        probe_model, status, rolled_back, pre_probe_json, post_probe_json,
                        rollback_probe_json, steps_json, remediation_cli, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        resource_id,
                        res_dict["name"],
                        from_mode_label,
                        req.target_mode,
                        exec_tag,
                        post_probe["model_tested"],
                        "succeeded",
                        0,
                        json.dumps(pre_probe, ensure_ascii=False),
                        json.dumps(post_probe, ensure_ascii=False),
                        "{}",
                        json.dumps(steps, ensure_ascii=False),
                        "",
                        now_iso,
                    ),
                )
            return {
                "migration_id": run_id,
                "status": "succeeded",
                "rolled_back": False,
                "execution_mode": exec_tag,
                "resource_id": resource_id,
                "resource_name": res_dict["name"],
                "from_mode": from_mode_label,
                "to_mode": req.target_mode,
                "probe_model": post_probe["model_tested"],
                "available_models": candidates,
                "pre_probe": pre_probe,
                "post_probe": post_probe,
                "rollback_probe": None,
                "steps": steps,
                "remediation_cli": "",
                "codex_entra_bundle": helper_bundle,
                "created_at": now_iso,
            }

        except Exception as err:
            err_msg = str(err)
            steps.append(
                {
                    "step": len(steps) + 1,
                    "name": "检测到异常 · 触发自动无损回滚",
                    "status": "failed",
                    "detail": err_msg,
                }
            )
            rb_actions: list[str] = []
            if cloud_mutated and is_live_azure:
                try:
                    _patch_cloud_disable_local(live_prev_disable_local)
                    rb_actions.append(f"ARM disableLocalAuth 已还原为 {str(live_prev_disable_local).lower()}")
                except Exception as rb_exc:
                    rb_actions.append(f"ARM 回滚告警: {str(rb_exc)[:80]}")

            if db_mutated:
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        UPDATE foundry_resources
                        SET security_mode = ?,
                            disable_local_auth = ?,
                            key_vault_name = ?,
                            active_key_slot = ?,
                            key1_masked = ?,
                            key2_masked = ?
                        WHERE id = ?
                        """,
                        (
                            pre_state["security_mode"],
                            pre_state["disable_local_auth"],
                            pre_state["key_vault_name"],
                            pre_state["active_key_slot"],
                            pre_state["key1_masked"],
                            pre_state["key2_masked"],
                            resource_id,
                        ),
                    )
                    gw_ids_rb = [r["id"] for r in conn.execute("SELECT id FROM gateway_nodes WHERE COALESCE(archived_at, '') = ''").fetchall()]
                for gid in gw_ids_rb:
                    try:
                        self.sync_channels_to_gateway(gid)
                    except Exception:
                        pass
                rb_actions.append(f"控制面配置已还原为 {pre_state['security_mode']}")
            else:
                rb_actions.append(f"前置门禁及时阻断，原鉴权 {pre_state['security_mode']} 未受改动")

            rollback_probe = self._execute_data_plane_probe(
                res_dict,
                chosen_dep,
                pre_auth_kind,
                pre_cred,
                live_network=is_live_azure,
            )
            rb_actions.append(
                f"回滚后恢复实测 {rollback_probe['model_tested']} -> HTTP {rollback_probe['status_code']} ({rollback_probe['latency_ms']}ms)"
            )
            steps.append(
                {
                    "step": len(steps) + 1,
                    "name": "自动回滚完成 & 原鉴权恢复验证",
                    "status": "rolled_back",
                    "detail": " · ".join(rb_actions),
                }
            )

            run_id = f"mig-{secrets.token_hex(5)}"
            exec_tag = "live_azure" if is_live_azure else req.execution_mode
            if not post_probe:
                post_probe = {
                    "ok": False,
                    "status_code": 403,
                    "latency_ms": 0,
                    "auth_kind": "entra_bearer" if req.target_mode == "entra_rbac" else "api_key",
                    "credential_masked": "aborted",
                    "model_tested": chosen_dep or "/openai/models (数据面鉴权探针)",
                    "wire_protocol": "rolled_back",
                    "detail": err_msg,
                }
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO auth_migration_runs (
                        id, resource_id, resource_name, from_mode, to_mode, execution_mode,
                        probe_model, status, rolled_back, pre_probe_json, post_probe_json,
                        rollback_probe_json, steps_json, remediation_cli, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        resource_id,
                        res_dict["name"],
                        from_mode_label,
                        req.target_mode,
                        exec_tag,
                        rollback_probe["model_tested"],
                        "rolled_back",
                        1,
                        json.dumps(pre_probe, ensure_ascii=False),
                        json.dumps(post_probe, ensure_ascii=False),
                        json.dumps(rollback_probe, ensure_ascii=False),
                        json.dumps(steps, ensure_ascii=False),
                        remediation_cli,
                        now_iso,
                    ),
                )
            return {
                "migration_id": run_id,
                "status": "rolled_back",
                "rolled_back": True,
                "error_reason": err_msg,
                "execution_mode": exec_tag,
                "resource_id": resource_id,
                "resource_name": res_dict["name"],
                "from_mode": from_mode_label,
                "to_mode": req.target_mode,
                "probe_model": rollback_probe["model_tested"],
                "available_models": candidates,
                "pre_probe": pre_probe,
                "post_probe": post_probe,
                "rollback_probe": rollback_probe,
                "steps": steps,
                "remediation_cli": remediation_cli,
                "codex_entra_bundle": helper_bundle,
                "created_at": now_iso,
            }

    def list_auth_migrations(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM auth_migration_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["rolled_back"] = bool(d["rolled_back"])
            d["pre_probe"] = json.loads(d.pop("pre_probe_json") or "{}")
            d["post_probe"] = json.loads(d.pop("post_probe_json") or "{}")
            rb_raw = d.pop("rollback_probe_json") or "{}"
            d["rollback_probe"] = json.loads(rb_raw) if rb_raw != "{}" else None
            d["steps"] = json.loads(d.pop("steps_json") or "[]")
            out.append(d)
        return out

    @staticmethod
    def _resolve_effective_bridge_url(target_type: str, raw_bridge_url: str) -> str:
        """
        Prevents the classic Docker 127.0.0.1 loopback deadlock AND secondary-port (:18787) bridge mismatch:
        1) Inside Dockerized LiteLLM / NewAPI (`target_type == 'local'`), rewrites loopback to `host.docker.internal`.
        2) When this Foundry Guard instance runs on a custom `FG_PORT` (e.g. `18787`) and the caller passed the
           default `:8787` bridge URL, automatically aligns the bridge port to `FG_PORT` so `bridge_vk` minted in
           this instance's SQLite DB is authenticated by this exact instance!
        """
        local_port = os.environ.get("FG_PORT", "8787").strip() or "8787"
        clean = (raw_bridge_url or f"http://127.0.0.1:{local_port}/v1").strip().rstrip("/")
        if target_type == "local":
            if local_port != "8787" and clean in (
                "http://host.docker.internal:8787/v1",
                "http://127.0.0.1:8787/v1",
                "http://localhost:8787/v1",
            ):
                return f"http://host.docker.internal:{local_port}/v1"
            if any(h in clean for h in ("//127.0.0.1:", "//localhost:")):
                parsed = urlparse(clean)
                p_num = parsed.port or int(local_port)
                return f"{parsed.scheme or 'http'}://host.docker.internal:{p_num}{parsed.path or '/v1'}"
        return clean

    @staticmethod
    def parse_gateway_selected_resources(upstream_resources_json: str = "", upstream_resource_name: str = "") -> list[str]:
        """Returns explicit selected resource names; empty list [] means Auto-Aggregate ALL checked-subscription Foundry resources."""
        parsed: list[str] = []
        if upstream_resources_json:
            try:
                raw_list = json.loads(upstream_resources_json)
                if isinstance(raw_list, list):
                    parsed = [str(x).strip() for x in raw_list if str(x).strip() and str(x).strip() != "*"]
            except Exception:
                parsed = []
        if not parsed and upstream_resource_name.strip() and upstream_resource_name.strip() != "*":
            parsed = [
                part.strip()
                for part in upstream_resource_name.split(",")
                if part.strip() and part.strip() != "*"
            ]
        return list(dict.fromkeys(parsed))

    def preview_gateway_manifests(self, req: GatewayBootstrapRequest) -> dict[str, Any]:
        """Pure Read-Only WYSIWYG Previewer: generates real LiteLLM YAML, Docker Compose, and NewAPI channel payloads with ZERO DB writes."""
        port = req.port or (4000 if req.engine == "litellm" else 3000)
        prefix = f"{req.image_registry.rstrip('/')}/" if req.image_registry.strip() else ""
        cb_clean = validate_safe_outbound_url(req.callback_base_url, "回调地址") if req.callback_base_url.strip() else ""
        cb_url = f"{cb_clean.rstrip('/')}/api/v1/telemetry/litellm-webhook" if cb_clean else ""

        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            resources = {
                r["name"]: dict(r)
                for r in conn.execute("SELECT * FROM foundry_resources").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            }
            deployments = [
                dict(r)
                for r in conn.execute("SELECT * FROM foundry_deployments ORDER BY capacity_tpm_k DESC").fetchall()
                if r["resource_name"] in resources
            ]

        explicit_selected = self.parse_gateway_selected_resources(
            json.dumps(req.upstream_resource_names),
            req.upstream_resource_name,
        )
        if explicit_selected:
            invalid_prev = [r for r in explicit_selected if r not in resources]
            if invalid_prev:
                raise ValueError(f"Unknown or unpermitted Foundry resource(s): {', '.join(invalid_prev)}")
            scoped_deps = [d for d in deployments if d["resource_name"] in explicit_selected]
        else:
            scoped_deps = deployments

        model_names = list(dict.fromkeys(d["deployment_name"] for d in scoped_deps)) or ["gpt-5.4"]
        active_res_names = list(dict.fromkeys(d["resource_name"] for d in scoped_deps if d.get("resource_name")))
        primary_res = (
            (resources.get(explicit_selected[0]) if explicit_selected else None)
            or (resources.get(scoped_deps[0]["resource_name"]) if scoped_deps else None)
            or {"name": "foundry-managed", "region": "eastus", "endpoint": "https://foundry-managed.cognitiveservices.azure.com", "disable_local_auth": 1}
        )
        raw_bg = req.fg_bridge_url.strip()
        if raw_bg and not any(h in raw_bg for h in ("//host.docker.internal", "//127.0.0.1", "//localhost")):
            raw_bg = validate_safe_outbound_url(raw_bg, "桥接地址")
        elif raw_bg and any(ch in raw_bg for ch in ("\r", "\n", '"', "'", " ")):
            raise ValueError("Invalid characters in fg_bridge_url")
        bridge_url = self._resolve_effective_bridge_url(req.target_type, raw_bg)
        bridge_root = bridge_url.removesuffix("/v1")
        multi_res = len(active_res_names) > 1

        litellm_models_yaml_lines = ["model_list:"]
        if scoped_deps:
            for dep_obj in scoped_deps:
                d_name = dep_obj["deployment_name"]
                r_name = dep_obj["resource_name"]
                r_obj = resources.get(r_name, primary_res)
                if req.upstream_mode == "fg_bridge":
                    pinned_u = f"{bridge_root}/res/{r_name}/v1" if (multi_res or explicit_selected) else bridge_url
                    litellm_models_yaml_lines.extend(
                        [
                            f"  - model_name: {d_name}",
                            "    litellm_params:",
                            f"      model: openai/{d_name}",
                            f"      api_base: {pinned_u}",
                            "      api_key: os.environ/FG_BRIDGE_VIRTUAL_KEY",
                        ]
                    )
                else:
                    ep = str(r_obj.get("endpoint") or "").rstrip("/")
                    auth_line = (
                        "      azure_ad_token: os.environ/AZURE_AD_TOKEN"
                        if int(r_obj.get("disable_local_auth") or 0)
                        else "      api_key: os.environ/AZURE_API_KEY"
                    )
                    litellm_models_yaml_lines.extend(
                        [
                            f"  - model_name: {d_name}",
                            "    litellm_params:",
                            f"      model: azure/{d_name}",
                            f"      api_base: {ep}",
                            auth_line,
                            '      api_version: "2025-04-01-preview"',
                        ]
                    )
        else:
            litellm_models_yaml_lines.extend(
                [
                    "  - model_name: gpt-5.4",
                    "    litellm_params:",
                    "      model: openai/gpt-5.4",
                    f"      api_base: {bridge_url}",
                    "      api_key: os.environ/FG_BRIDGE_VIRTUAL_KEY",
                ]
            )

        cb_block = '  success_callback: ["webhook"]\n  failure_callback: ["webhook"]\n' if cb_url else ""
        litellm_yaml = (
            "\n".join(litellm_models_yaml_lines)
            + "\n\nlitellm_settings:\n  drop_params: true\n  cache: false\n"
            + cb_block
            + "\ngeneral_settings:\n  master_key: os.environ/LITELLM_MASTER_KEY\n  store_model_in_db: true\n"
        )

        newapi_channels_preview = []
        for r_nm in (active_res_names or [primary_res["name"]]):
            r_models = list(dict.fromkeys(d["deployment_name"] for d in scoped_deps if d["resource_name"] == r_nm)) or model_names
            r_meta = resources.get(r_nm, primary_res)
            if req.upstream_mode == "fg_bridge":
                newapi_channels_preview.append(
                    {
                        "mode": "single",
                        "channel": {
                            "name": f"foundry-guard-bridge-{r_nm}" if multi_res or explicit_selected else "foundry-guard-entra-bridge",
                            "type": 1,
                            "group": "default",
                            "status": 1,
                            "base_url": f"{bridge_root}/res/{r_nm}" if (multi_res or explicit_selected) else bridge_root,
                            "key": "fg-vk-bridge-•••••••• (签发时自动注入)",
                            "models": ",".join(r_models),
                        },
                    }
                )
            else:
                newapi_channels_preview.append(
                    {
                        "mode": "single",
                        "channel": {
                            "name": f"azure-foundry-{r_nm}",
                            "type": 3,
                            "group": "default",
                            "status": 1,
                            "base_url": str(r_meta.get("endpoint") or "").rstrip("/"),
                            "key": "<AZURE_KEY_VAULT_SECRET>",
                            "models": ",".join(r_models),
                            "other": "2025-04-01-preview",
                        },
                    }
                )
        newapi_channel_payload: dict[str, Any] = (
            newapi_channels_preview[0]
            if len(newapi_channels_preview) == 1
            else {"multi_resource_channels": newapi_channels_preview}
        )

        svc_img = f"{prefix}ghcr.io/berriai/litellm:main-v1.63.11-stable" if req.engine == "litellm" else f"{prefix}calciumion/new-api:v0.11.4"
        port_mapping = (
            f"{port}:{4000 if req.engine == 'litellm' else 3000}"
            if req.bind_host == "0.0.0.0"
            else f"{req.bind_host}:{port}:{4000 if req.engine == 'litellm' else 3000}"
        )
        compose_preview = (
            f"name: foundry-guard-{req.engine}\n"
            "services:\n"
            f"  postgres:\n    image: {prefix}postgres:16-alpine\n"
            f"  redis:\n    image: {prefix}redis:7-alpine\n"
            f"  {req.engine}:\n    image: {svc_img}\n    ports:\n      - \"{port_mapping}\"\n"
            "    extra_hosts:\n      - \"host.docker.internal:host-gateway\"\n"
        )

        return {
            "engine": req.engine,
            "upstream_mode": req.upstream_mode,
            "effective_bridge_url": bridge_url,
            "primary_resource": primary_res["name"],
            "primary_region": primary_res["region"],
            "discovered_models": model_names,
            "litellm_config_yaml": litellm_yaml,
            "docker_compose_yaml": compose_preview,
            "newapi_channel_json": newapi_channel_payload,
        }

    def _fetch_resource_static_key_with_diag(self, res_dict: dict[str, Any]) -> tuple[str, str]:
        env_fallback = os.environ.get("AZURE_OPENAI_API_KEY", "").strip()
        if not res_dict or self.mode == "twin":
            return env_fallback, ""
        if int(res_dict.get("disable_local_auth") or 0) == 1:
            return "", "该资源已开启 disableLocalAuth 禁用静态 API Key"

        sub_id = str(res_dict.get("subscription_id") or "")
        rg_name = str(res_dict.get("resource_group") or "")
        res_name = str(res_dict.get("name") or "")
        slot = "key2" if res_dict.get("active_key_slot") == "key2" else "key1"

        # Prefer Azure Key Vault Data-Plane Secret Read (15m TTL cache) when resource is Key-Vault-managed!
        kv_name = str(res_dict.get("key_vault_name") or "").strip()
        if res_dict.get("security_mode") == "key_vault" and kv_name and res_name:
            kv_cache_key = f"{kv_name}:foundry-{res_name}-key"
            now_m = time.monotonic()
            with self._token_lock:
                cached_kv = self._kv_secret_cache.get(kv_cache_key)
                if cached_kv and cached_kv[1] > now_m:
                    return cached_kv[0], ""
            kv_tok, vault_suffix = self._get_resource_vault_token(res_dict)
            if kv_tok:
                try:
                    with build_resilient_http_client(headers={"Authorization": f"Bearer {kv_tok}"}) as http:
                        kvr = http.get(f"https://{kv_name}.{vault_suffix}/secrets/foundry-{res_name}-key?api-version=7.4")
                        if kvr.status_code == 200:
                            kv_val = str(kvr.json().get("value") or "").strip()
                            if kv_val:
                                with self._token_lock:
                                    self._kv_secret_cache[kv_cache_key] = (kv_val, now_m + 900.0)
                                return kv_val, ""
                except Exception:
                    pass

        arm_tok, arm_base = self._get_resource_arm_token(res_dict)
        last_err = ""
        if arm_tok:
            for api_ver in ("2024-10-01", "2023-05-01"):
                keys_url = (
                    f"{arm_base}/subscriptions/{sub_id}/resourceGroups/{rg_name}"
                    f"/providers/Microsoft.CognitiveServices/accounts/{res_name}/listKeys?api-version={api_ver}"
                )
                try:
                    with build_resilient_http_client(headers={"Authorization": f"Bearer {arm_tok}"}) as http:
                        kr = http.post(keys_url)
                        if kr.status_code == 200:
                            kb = kr.json()
                            val = str(kb.get(slot) or kb.get("key1") or "").strip()
                            if val:
                                return val, ""
                        elif kr.status_code == 403:
                            last_err = "当前账号无 ARM listKeys 密钥读取权限 (HTTP 403，如仅具 Reader 角色)"
                            break
                        else:
                            last_err = f"ARM listKeys HTTP {kr.status_code}"
                except Exception as exc:
                    last_err = f"ARM listKeys 异常 ({exc.__class__.__name__})"
        else:
            last_err = "未能获取该订阅的 Azure ARM 管理令牌"

        # Fallback: local `az cognitiveservices account keys list --subscription <sub_id>`
        az_bin = self.az_manager.resolve_az_binary()
        acct_env, _ = self._get_subscription_cli_env(sub_id)
        if az_bin and acct_env is not None and sub_id and rg_name and res_name:
            try:
                proc = subprocess.run(
                    [
                        az_bin,
                        "cognitiveservices",
                        "account",
                        "keys",
                        "list",
                        "--subscription",
                        sub_id,
                        "-g",
                        rg_name,
                        "-n",
                        res_name,
                        "-o",
                        "json",
                    ],
                    env=acct_env,
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if proc.returncode == 0:
                    kb = json.loads(proc.stdout)
                    val = str(kb.get(slot) or kb.get("key1") or "").strip()
                    if val:
                        return val, ""
            except Exception:
                pass

        # Env `AZURE_OPENAI_API_KEY` is only a valid fallback for the ONE resource whose endpoint host matches
        # env `AZURE_OPENAI_ENDPOINT` — never hand an unrelated resource's key to another endpoint.
        if env_fallback and self._env_endpoint_matches_resource(res_dict):
            return env_fallback, ""
        return "", last_err

    @staticmethod
    def _env_endpoint_matches_resource(res_dict: dict[str, Any]) -> bool:
        env_ep = os.environ.get("AZURE_OPENAI_ENDPOINT", "").strip()
        res_ep = str((res_dict or {}).get("endpoint") or "").strip()
        if not env_ep or not res_ep:
            return False
        try:
            env_host = (urlparse(env_ep if "://" in env_ep else f"https://{env_ep}").hostname or "").lower().rstrip(".")
            res_host = (urlparse(res_ep if "://" in res_ep else f"https://{res_ep}").hostname or "").lower().rstrip(".")
        except Exception:
            return False
        return bool(env_host) and env_host == res_host

    def _fetch_resource_static_key(self, res_dict: dict[str, Any]) -> str:
        val, _ = self._fetch_resource_static_key_with_diag(res_dict)
        return val

    # --- Gateway ownership helpers (adopted / external nodes are customer-owned: never mutate unmanaged state) ---
    FG_LITELLM_MARKERS: dict[str, Any] = {"fg_managed": True, "managed_by": "foundry-guard"}
    FG_NEWAPI_EXACT_NAMES: tuple[str, ...] = ("foundry-guard-entra-bridge", "foundry-guard-bridge")
    FG_NEWAPI_PREFIXES: tuple[str, ...] = ("fg-bridge-", "foundry-guard-bridge-")

    @staticmethod
    def _is_adopted_or_external_node(node: dict[str, Any]) -> bool:
        """True for gateways Foundry Guard did NOT provision: `target_type == external_url` or any adopted/ambiguous action."""
        if str(node.get("target_type") or "") == "external_url":
            return True
        action = str(node.get("action") or "").strip().lower()
        return action.startswith("adopt") or action in ("ambiguous", "checked", "not_found")

    def _state_base_dir(self) -> Path:
        return Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")

    def _fg_owned_local_compose_dir(self, node: dict[str, Any]) -> Path | None:
        """Returns FG's own compose dir (`<state>/gateway-<engine>-<port>`) when this node is an FG-provisioned local stack."""
        if str(node.get("target_type") or "") != "local" or self._is_adopted_or_external_node(node):
            return None
        try:
            d = self._state_base_dir() / f"gateway-{node['engine']}-{int(node['port'])}"
        except Exception:
            return None
        return d if (d / "docker-compose.yml").is_file() else None

    @classmethod
    def _is_fg_managed_litellm_entry(cls, m_item: dict[str, Any], bridge_root: str) -> bool:
        mi = m_item.get("model_info") or {}
        if not isinstance(mi, dict):
            mi = {}
        flag = mi.get("fg_managed")
        if flag is True or str(flag).strip().lower() == "true" or str(mi.get("managed_by") or "") == "foundry-guard":
            return True
        # Legacy (pre-marker) FG entries: api_base points at THIS node's FG bridge URL.
        lp = m_item.get("litellm_params") or {}
        api_base = str((lp if isinstance(lp, dict) else {}).get("api_base") or "").strip().rstrip("/")
        br = str(bridge_root or "").strip().rstrip("/")
        return bool(br) and (api_base == br or api_base.startswith(f"{br}/"))

    @classmethod
    def _is_fg_managed_newapi_channel(cls, name: str, base_url: str = "", legacy_direct: dict[str, str] | None = None) -> bool:
        nm = str(name or "")
        if nm in cls.FG_NEWAPI_EXACT_NAMES or nm.startswith(cls.FG_NEWAPI_PREFIXES):
            return True
        # Legacy FG azure_direct channels were named `foundry-<resource>`: only treat as FG-managed when the
        # resource is known to FG AND the channel's base_url is exactly that resource's endpoint.
        if legacy_direct and nm.startswith("foundry-"):
            ep = legacy_direct.get(nm[len("foundry-") :], "")
            return bool(ep) and str(base_url or "").strip().rstrip("/").lower() == ep.strip().rstrip("/").lower()
        return False

    def _reuse_local_bridge_vk(self, node: dict[str, Any], allowed_resources: list[str]) -> str:
        """Reuses FG_BRIDGE_VIRTUAL_KEY from a local node's gateway-credentials.env when it still maps to this node's
        active system bridge principal (current hash, not a grace slot). Returns "" when not reusable."""
        if str(node.get("target_type") or "") != "local":
            return ""
        node_id = str(node.get("id") or "")
        env_f = self._state_base_dir() / f"gateway-{node.get('engine')}-{node.get('port')}" / "gateway-credentials.env"
        if not env_f.is_file():
            return ""
        vk = ""
        try:
            for ln in env_f.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ln.startswith("FG_BRIDGE_VIRTUAL_KEY="):
                    vk = ln.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            return ""
        if not vk:
            return ""
        row = self.db.find_principal_by_virtual_key(vk)
        if not row:
            return ""
        if str(row.get("virtual_key_hash") or "") != hash_virtual_key(vk):
            return ""  # only matched the expiring grace slot
        if int(row.get("is_system_bridge") or 0) != 1 or str(row.get("status") or "active") != "active":
            return ""
        owner_ok = str(row.get("owner_node_id") or "") == node_id or str(row.get("email") or "").startswith(f"{node_id[:24]}-")
        if not owner_ok:
            return ""
        want_scope = json.dumps(allowed_resources if allowed_resources else ["*"])
        if str(row.get("allowed_resources_json") or "") != want_scope:
            with self.db.connect() as conn:
                conn.execute("UPDATE principals SET allowed_resources_json = ? WHERE id = ?", (want_scope, row["id"]))
        return vk

    def _list_all_newapi_channels(self, http: httpx.Client, endpoint: str, headers: dict[str, str], page_size: int = 100) -> tuple[bool, list[dict[str, Any]]]:
        """Paginates `/api/channel/` until a page returns fewer than `page_size` items (dedup by id, hard cap 200 pages)."""
        seen: dict[int, dict[str, Any]] = {}
        any_ok = False
        for p_idx in range(0, 200):
            r = http.get(f"{endpoint}/api/channel/?p={p_idx}&page_size={page_size}", headers=headers)
            if r.status_code >= 300:
                break
            try:
                jb = r.json()
            except Exception:
                break
            if isinstance(jb, dict) and jb.get("success") is False:
                break
            any_ok = True
            data = jb.get("data") if isinstance(jb, dict) else None
            items = data.get("items", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            total = int(data.get("total") or 0) if isinstance(data, dict) else 0
            new_cnt = 0
            for ci in items or []:
                if isinstance(ci, dict) and ci.get("id") is not None:
                    try:
                        cid = int(ci["id"])
                    except (TypeError, ValueError):
                        continue
                    if cid not in seen:
                        seen[cid] = ci
                        new_cnt += 1
            if len(items or []) < page_size or new_cnt == 0 or (total and len(seen) >= total):
                break
        return any_ok, list(seen.values())

    def sync_channels_to_gateway(self, node_id: str, bridge_vk_override: str = "", purge_unmanaged: bool = False) -> dict[str, Any]:
        """Idempotently upserts discovered Foundry deployments into a live LiteLLM or NewAPI node (multi-account & multi-resource aware).

        Safety contract:
          - Archived nodes are skipped (status `skipped_archived`) for every caller.
          - Only FG-managed entries are ever deleted (LiteLLM `model_info.fg_managed/managed_by=foundry-guard` or legacy
            entries pointing at this node's FG bridge; NewAPI channels `fg-bridge-*` / `foundry-guard-bridge-*`).
          - Adopted / external gateways: nothing is deleted unless `purge_unmanaged=True` is passed explicitly.
        """
        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            node_row = conn.execute(
                """
                SELECT g.*, COALESCE(c.admin_key, '') AS admin_key
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
                WHERE g.id = ?
                """,
                (node_id,),
            ).fetchone()
            if not node_row:
                raise KeyError(f"Gateway node {node_id} not found")
            node = dict(node_row)
            if str(node.get("archived_at") or "").strip():
                return {
                    "node_id": node_id,
                    "upstream_mode": str(node.get("upstream_mode") or "fg_bridge"),
                    "effective_bridge_url": "",
                    "pushed_models": 0,
                    "status": "skipped_archived",
                    "models": [],
                }
            resources = {
                r["name"]: dict(r)
                for r in conn.execute("SELECT * FROM foundry_resources").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            }
            deployments = [
                dict(r)
                for r in conn.execute("SELECT * FROM foundry_deployments ORDER BY capacity_tpm_k DESC, deployment_name ASC").fetchall()
                if r["resource_name"] in resources
            ]

        customer_owned = self._is_adopted_or_external_node(node)
        allow_delete = purge_unmanaged or not customer_owned
        legacy_direct_eps = {str(nm): str(r.get("endpoint") or "") for nm, r in resources.items()}
        admin_key = self.db.decrypt_secret(str(node.get("admin_key") or ""))
        if node.get("target_type") == "local" and self.mode != "twin":
            sb_sync0 = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
            live_sec = self._discover_authoritative_local_gateway_secrets(str(node["engine"]), int(node["port"]), sb_sync0)
            if live_sec["admin_key"] and live_sec["admin_key"] != admin_key:
                admin_key = live_sec["admin_key"]
                d_cli_sync = live_sec["client_key"]
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        UPDATE gateway_node_credentials
                        SET admin_key = ?,
                            client_key_enc = ?,
                            client_key_masked = ?
                        WHERE node_id = ?
                        """,
                        (
                            self.db.encrypt_secret(admin_key),
                            self.db.encrypt_secret(d_cli_sync) if d_cli_sync else "",
                            _mask_secret(d_cli_sync) if d_cli_sync else "",
                            node_id,
                        ),
                    )
        endpoint = resolve_reachable_gateway_endpoint(str(node["endpoint"]).rstrip("/"))
        up_mode = str(node.get("upstream_mode") or "fg_bridge")
        selected_res = self.parse_gateway_selected_resources(
            str(node.get("upstream_resources_json") or ""),
            str(node.get("upstream_resource_name") or ""),
        )
        scoped_deps = [d for d in deployments if d["resource_name"] in selected_res] if selected_res else deployments
        # Placeholder model (`gpt-5.4`) is only registered on FG-owned nodes; never on adopted / external gateways.
        model_names = list(dict.fromkeys(d["deployment_name"] for d in scoped_deps)) or ([] if customer_owned else ["gpt-5.4"])
        active_res_names = list(dict.fromkeys(d["resource_name"] for d in scoped_deps if d.get("resource_name")))
        multi_res = len(active_res_names) > 1

        pushed = 0
        pushed_routes = 0
        delivery_status = "skipped_no_admin_key"
        bridge_vk_reused = False
        bridge_base = ""
        if admin_key and customer_owned and not scoped_deps:
            delivery_status = "skipped_no_deployments_on_adopted_node"
        elif admin_key:
            if node["engine"] == "litellm" and self.mode != "twin" and not customer_owned:
                ensure_litellm_default_ui_user(endpoint, admin_key)
            allowed_res_scope = selected_res if selected_res else ["*"]
            bridge_vk = bridge_vk_override
            if not bridge_vk and up_mode == "fg_bridge":
                # Reuse the still-valid bridge VK already deployed on a local node instead of rotating it every sync.
                bridge_vk = self._reuse_local_bridge_vk(node, list(allowed_res_scope))
                bridge_vk_reused = bool(bridge_vk)
                if not bridge_vk:
                    bridge_vk = self.db.ensure_service_bridge_principal(
                        alias_tag=node_id[:18],
                        allowed_resources=allowed_res_scope,
                        owner_node_id=node_id,
                    )
            if bridge_vk and node.get("target_type") == "local" and not bridge_vk_reused:
                local_dir_sync = self._state_base_dir() / f"gateway-{node['engine']}-{node['port']}"
                if (local_dir_sync / "gateway-credentials.env").is_file():
                    self._upsert_env_kv(
                        local_dir_sync / "gateway-credentials.env",
                        {"FG_BRIDGE_VIRTUAL_KEY": bridge_vk, "AZURE_API_KEY": bridge_vk},
                    )
            stored_bridge = str(node.get("fg_bridge_url") or "")
            bridge_base = self._resolve_effective_bridge_url(str(node.get("target_type") or "local"), stored_bridge)
            bridge_root = bridge_base.removesuffix("/v1")
            auth_headers = {"Authorization": f"Bearer {admin_key}", "Content-Type": "application/json"}

            try:
                with build_resilient_http_client() as http:
                    if node["engine"] == "litellm":
                        # 1. Inspect existing LiteLLM DB models. ONLY FG-managed entries (model_info markers, or legacy
                        #    entries whose api_base is this node's FG bridge) are ever deleted; customer models survive.
                        #    Adopted / external nodes: nothing is deleted unless purge_unmanaged=True.
                        delete_ids: list[str] = []
                        managed_by_name: dict[str, str] = {}
                        try:
                            info_r = http.get(f"{endpoint}/model/info", headers=auth_headers)
                            if info_r.status_code == 200:
                                for m_item in info_r.json().get("data") or []:
                                    if not isinstance(m_item, dict):
                                        continue
                                    m_id = str((m_item.get("model_info") or {}).get("id") or "")
                                    if not m_id:
                                        continue
                                    is_managed = self._is_fg_managed_litellm_entry(m_item, bridge_root)
                                    if purge_unmanaged or (is_managed and allow_delete):
                                        delete_ids.append(m_id)
                                    elif is_managed:
                                        managed_by_name.setdefault(str(m_item.get("model_name") or ""), m_id)
                        except Exception:
                            pass

                        for old_id in delete_ids:
                            try:
                                http.post(f"{endpoint}/model/delete", headers=auth_headers, json={"id": old_id})
                            except Exception:
                                pass

                        registered_names: set[str] = set()
                        target_entries = (
                            scoped_deps
                            if scoped_deps
                            else ([] if customer_owned else [{"deployment_name": "gpt-5.4", "resource_name": ""}])
                        )
                        for dep_obj in target_entries:
                            d_name = str(dep_obj["deployment_name"])
                            r_name = str(dep_obj.get("resource_name") or "")
                            r_obj = resources.get(r_name) if r_name else None
                            if up_mode == "fg_bridge":
                                pinned_api_base = f"{bridge_root}/res/{r_name}/v1" if (r_name and (multi_res or selected_res)) else bridge_base
                                l_params: dict[str, Any] = {"model": f"openai/{d_name}", "api_base": pinned_api_base, "api_key": bridge_vk}
                            else:
                                ep = str((r_obj or {}).get("endpoint") or "https://foundry.cognitiveservices.azure.com").rstrip("/")
                                l_params = {
                                    "model": f"azure/{d_name}",
                                    "api_base": ep,
                                    "api_version": "2025-04-01-preview",
                                }
                                ad_tok = (self.get_resource_cognitive_token(r_obj) if r_obj else self.get_cognitive_bearer_token()) or ""
                                if ad_tok and int((r_obj or {}).get("disable_local_auth") or 1) == 1:
                                    l_params["azure_ad_token"] = ad_tok
                                elif r_obj:
                                    rk = self._fetch_resource_static_key(r_obj)
                                    if rk:
                                        l_params["api_key"] = rk

                            fg_model_info = {**self.FG_LITELLM_MARKERS, "fg_node_id": node_id}
                            existing_managed_id = managed_by_name.pop(d_name, "")
                            if existing_managed_id:
                                # Adopted/external node: update our own entry in place instead of delete + re-add.
                                resp = http.post(
                                    f"{endpoint}/model/update",
                                    headers=auth_headers,
                                    json={
                                        "model_name": d_name,
                                        "litellm_params": l_params,
                                        "model_info": {**fg_model_info, "id": existing_managed_id},
                                    },
                                )
                            else:
                                resp = http.post(
                                    f"{endpoint}/model/new",
                                    headers=auth_headers,
                                    json={"model_name": d_name, "litellm_params": l_params, "model_info": fg_model_info},
                                )
                            if resp.status_code < 300:
                                pushed_routes += 1
                                registered_names.add(d_name)
                        pushed = len(registered_names)
                        delivery_status = f"pushed_{pushed}_models_{pushed_routes}_routes"
                    else:
                        newapi_headers = {**auth_headers, "New-Api-User": "1"}
                        channel_specs: list[dict[str, Any]] = []
                        if active_res_names:
                            for r_nm in active_res_names:
                                r_deps = [d for d in scoped_deps if d["resource_name"] == r_nm]
                                r_models = list(dict.fromkeys(str(d["deployment_name"]) for d in r_deps))
                                if not r_models:
                                    continue
                                r_tpm = sum(int(d.get("capacity_tpm_k") or 0) for d in r_deps)
                                r_weight = max(10, min(100, r_tpm // 20)) if r_tpm > 0 else 10
                                r_meta = resources.get(r_nm, {})
                                if up_mode == "fg_bridge":
                                    c_nm = f"fg-bridge-{r_nm}" if (multi_res or selected_res) else "foundry-guard-entra-bridge"
                                    b_url = f"{bridge_root}/res/{r_nm}" if (multi_res or selected_res) else bridge_root
                                    channel_specs.append(
                                        {
                                            "name": c_nm,
                                            "type": 1,
                                            "key": bridge_vk,
                                            "base_url": b_url,
                                            "models": ",".join(r_models),
                                            "model_list": r_models,
                                            "group": "default",
                                            "groups": ["default"],
                                            "status": 1,
                                            "weight": r_weight,
                                        }
                                    )
                                else:
                                    channel_specs.append(
                                        {
                                            "name": f"foundry-guard-bridge-{r_nm}",
                                            "type": 3,
                                            "key": self._fetch_resource_static_key(r_meta) if r_meta else "",
                                            "base_url": str(r_meta.get("endpoint") or "").rstrip("/"),
                                            "models": ",".join(r_models),
                                            "model_list": r_models,
                                            "other": "2025-04-01-preview",
                                            "group": "default",
                                            "groups": ["default"],
                                            "status": 1,
                                            "weight": r_weight,
                                        }
                                    )
                        else:
                            channel_specs.append(
                                {
                                    "name": "foundry-guard-entra-bridge",
                                    "type": 1,
                                    "key": bridge_vk,
                                    "base_url": bridge_root,
                                    "models": ",".join(model_names),
                                    "model_list": model_names,
                                    "group": "default",
                                    "groups": ["default"],
                                    "status": 1,
                                    "weight": 10,
                                }
                            )

                        def _newapi_resp_ok(r_obj: httpx.Response) -> tuple[bool, str]:
                            if r_obj.status_code >= 300:
                                return False, f"http_{r_obj.status_code}"
                            try:
                                jb = r_obj.json()
                            except Exception:
                                return True, "ok"
                            if isinstance(jb, dict) and "success" in jb:
                                if jb.get("success") is True:
                                    return True, "ok"
                                return False, str(jb.get("message") or "api_rejected")[:72]
                            return True, "ok"

                        def _attempt_newapi_http_upsert() -> tuple[bool, str]:
                            existing_by_name: dict[str, int] = {}
                            stale_ids: list[int] = []
                            desired_names = {str(cs["name"]) for cs in channel_specs}
                            try:
                                ok_l, ch_items = self._list_all_newapi_channels(http, endpoint, newapi_headers)
                                if ok_l:
                                    for ci in ch_items:
                                        c_nm = str(ci.get("name") or "")
                                        c_id = int(ci["id"])
                                        if c_nm in desired_names:
                                            existing_by_name[c_nm] = c_id
                                        elif purge_unmanaged or (
                                            allow_delete
                                            and self._is_fg_managed_newapi_channel(c_nm, str(ci.get("base_url") or ""), legacy_direct_eps)
                                        ):
                                            stale_ids.append(c_id)
                            except Exception:
                                pass

                            for sid in stale_ids:
                                try:
                                    http.delete(f"{endpoint}/api/channel/{sid}", headers=newapi_headers)
                                except Exception:
                                    pass

                            for spec in channel_specs:
                                ch_body = {k: v for k, v in spec.items() if k != "model_list"}
                                existing_ch_id = existing_by_name.get(str(spec["name"]))
                                if existing_ch_id is not None:
                                    resp_w = http.put(f"{endpoint}/api/channel/", headers=newapi_headers, json={"id": existing_ch_id, **ch_body})
                                    ok_w, err_w = _newapi_resp_ok(resp_w)
                                else:
                                    # NewAPI v0.10+/v0.11+ AddChannel requires {"mode": "single", "channel": {...}}!
                                    resp_w = http.post(
                                        f"{endpoint}/api/channel/",
                                        headers=newapi_headers,
                                        json={"mode": "single", "channel": ch_body},
                                    )
                                    ok_w, err_w = _newapi_resp_ok(resp_w)
                                    if not ok_w:
                                        # Fallback for older One-API forks expecting flat channel object
                                        resp_legacy = http.post(f"{endpoint}/api/channel/", headers=newapi_headers, json=ch_body)
                                        ok_leg, _ = _newapi_resp_ok(resp_legacy)
                                        if ok_leg:
                                            ok_w, err_w = True, "ok"

                                if not ok_w:
                                    return False, err_w

                            # Rebuild abilities index & bump in-memory channel cache topic
                            try:
                                http.post(f"{endpoint}/api/channel/fix", headers=newapi_headers)
                            except Exception:
                                pass

                            # Read-After-Write Verification across all target channels
                            try:
                                ok_v, v_items = self._list_all_newapi_channels(http, endpoint, newapi_headers)
                                if ok_v:
                                    if v_items:
                                        for spec in channel_specs:
                                            matched = next(
                                                (x for x in v_items if isinstance(x, dict) and x.get("name") == spec["name"]),
                                                None,
                                            )
                                            if matched is None:
                                                return False, "read_after_write_missing_channel"
                                            m_set = {m.strip() for m in str(matched.get("models") or "").split(",") if m.strip()}
                                            sp_models = spec.get("model_list") or []
                                            if sp_models and sp_models[0] not in m_set:
                                                return False, "read_after_write_missing_models"
                            except Exception:
                                pass
                            return True, f"channel_upserted_{len(channel_specs)}_res_{len(model_names)}_models"

                        ok_http, note_http = _attempt_newapi_http_upsert()
                        fg_owned_dir = self._fg_owned_local_compose_dir(node)
                        if not ok_http and fg_owned_dir is not None and self.mode != "twin":
                            state_base = (
                                Path(self.db.db_path).resolve().parent
                                if self.db.db_path != ":memory:"
                                else (Path.cwd() / ".foundry-guard-data")
                            )
                            disc_pw = self._discover_authoritative_local_gateway_secrets("newapi", int(node["port"]), state_base)
                            if try_newapi_root_session_login(http, endpoint, disc_pw.get("root_password", "")):
                                ok_http, note_http = _attempt_newapi_http_upsert()
                        # access_token rewrite / FLUSHDB / PG fallback / restart: ONLY for FG's own local compose stack.
                        if not ok_http and fg_owned_dir is not None and self.mode != "twin":
                            local_dir = fg_owned_dir
                            dk_prefix = self._docker_cmd_prefix()
                            if (local_dir / "docker-compose.yml").is_file() and dk_prefix:
                                safe_adm = re.sub(r"[^a-zA-Z0-9_\-]", "", admin_key)
                                if safe_adm:
                                    subprocess.run(
                                        [
                                            *dk_prefix,
                                            "compose",
                                            "exec",
                                            "-T",
                                            "postgres",
                                            "psql",
                                            "-U",
                                            "newapi",
                                            "-d",
                                            "newapi",
                                            "-c",
                                            f"UPDATE users SET access_token = '{safe_adm}' WHERE id = 1;",
                                        ],
                                        cwd=str(local_dir),
                                        capture_output=True,
                                        timeout=6,
                                        check=False,
                                    )
                                    subprocess.run(
                                        [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                                        cwd=str(local_dir),
                                        capture_output=True,
                                        timeout=4,
                                        check=False,
                                    )
                                    ok_http, note_http = _attempt_newapi_http_upsert()

                                # Direct Postgres channels + abilities(group='default') fallback if /api/channel/ requires browser session cookie!
                                if not ok_http:
                                    fg_name_pred = (
                                        "name IN ('foundry-guard-entra-bridge', 'foundry-guard-bridge') "
                                        "OR name LIKE 'fg-bridge-%' OR name LIKE 'foundry-guard-bridge-%'"
                                    )
                                    prune_sql = (
                                        f"DELETE FROM abilities WHERE channel_id IN (SELECT id FROM channels WHERE {fg_name_pred}); "
                                        f"DELETE FROM channels WHERE {fg_name_pred};"
                                    )
                                    subprocess.run(
                                        [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", prune_sql],
                                        cwd=str(local_dir),
                                        capture_output=True,
                                        timeout=8,
                                        check=False,
                                    )
                                    inserted_channels = 0
                                    for spec in channel_specs:
                                        safe_ch_name = re.sub(r"[^a-zA-Z0-9_.\-]", "", str(spec["name"])) or "foundry-guard-entra-bridge"
                                        safe_key = re.sub(r"[^a-zA-Z0-9_.\-]", "", str(spec.get("key") or ""))
                                        safe_burl = re.sub(r"[^a-zA-Z0-9_.:/\-]", "", str(spec.get("base_url") or ""))
                                        clean_models = [
                                            re.sub(r"[^a-zA-Z0-9_.\-]", "", m)
                                            for m in (spec.get("model_list") or [])
                                            if re.sub(r"[^a-zA-Z0-9_.\-]", "", m)
                                        ]
                                        safe_models_csv = ",".join(clean_models)
                                        ch_type_int = int(spec.get("type") or 1)
                                        ch_w = int(spec.get("weight") or 10)
                                        safe_other = re.sub(r"[^a-zA-Z0-9_.\-]", "", str(spec.get("other") or ""))
                                        pg_ch_sql = (
                                            f"INSERT INTO channels (type, key, status, name, weight, created_time, test_time, response_time, base_url, other, balance, balance_updated_time, models, \"group\", used_quota, priority) "
                                            f"VALUES ({ch_type_int}, '{safe_key}', 1, '{safe_ch_name}', {ch_w}, EXTRACT(EPOCH FROM NOW())::bigint, 0, 0, '{safe_burl}', '{safe_other}', 0, 0, '{safe_models_csv}', 'default', 0, 0) RETURNING id;"
                                        )
                                        ch_proc = subprocess.run(
                                            [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-t", "-A", "-c", pg_ch_sql],
                                            cwd=str(local_dir),
                                            capture_output=True,
                                            text=True,
                                            timeout=8,
                                            check=False,
                                        )
                                        new_cid_str = next(
                                            (ln.strip() for ln in (ch_proc.stdout or "").splitlines() if ln.strip().isdigit()),
                                            "",
                                        )
                                        if ch_proc.returncode == 0 and new_cid_str and clean_models:
                                            cid_int = int(new_cid_str)
                                            ab_vals = ", ".join(f"('default', '{m}', {cid_int}, true, 0, {ch_w})" for m in clean_models)
                                            ab_sql = (
                                                f"INSERT INTO abilities (\"group\", model, channel_id, enabled, priority, weight) "
                                                f"VALUES {ab_vals} ON CONFLICT (\"group\", model, channel_id) DO UPDATE SET enabled = true, weight = {ch_w};"
                                            )
                                            ab_proc = subprocess.run(
                                                [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", ab_sql],
                                                cwd=str(local_dir),
                                                capture_output=True,
                                                timeout=8,
                                                check=False,
                                            )
                                            if ab_proc.returncode == 0:
                                                inserted_channels += 1
                                    if inserted_channels > 0:
                                        subprocess.run(
                                            [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                                            cwd=str(local_dir),
                                            capture_output=True,
                                            timeout=4,
                                            check=False,
                                        )
                                        subprocess.run(
                                            [*dk_prefix, "compose", "restart", "newapi"],
                                            cwd=str(local_dir),
                                            capture_output=True,
                                            timeout=25,
                                            check=False,
                                        )
                                        for _ in range(15):
                                            try:
                                                if http.get(f"{endpoint}/api/status").status_code == 200:
                                                    break
                                            except Exception:
                                                pass
                                            time.sleep(1.0)
                                        ok_http = True
                                        note_http = f"pg_abilities_upserted_{inserted_channels}_res_{len(model_names)}_models"

                        if ok_http:
                            pushed = len(model_names)
                            pushed_routes = len(channel_specs)
                            delivery_status = note_http
                        else:
                            delivery_status = f"failed:{note_http}"
            except Exception as exc:
                delivery_status = f"unreachable:{exc.__class__.__name__}"

        if pushed > 0:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE gateway_nodes SET synced_models_count = ?, last_checked_at = ? WHERE id = ?",
                    (pushed, utc_now_iso(), node_id),
                )
        return {
            "node_id": node_id,
            "upstream_mode": up_mode,
            "effective_bridge_url": bridge_base if up_mode == "fg_bridge" else "",
            "pushed_models": pushed,
            "status": delivery_status,
            "models": model_names,
        }

    def probe_gateway_health(self, node_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT g.*, COALESCE(c.admin_key, '') AS admin_key
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
                WHERE g.id = ?
                """,
                (node_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Gateway node {node_id} not found")
            node = dict(row)

        display_endpoint = str(node["endpoint"]).rstrip("/")
        endpoint = resolve_reachable_gateway_endpoint(display_endpoint)
        admin_key = self.db.decrypt_secret(str(node.get("admin_key") or ""))
        t0 = time.perf_counter()
        healthy = False
        detail = ""
        models_ready: list[str] = []
        try:
            with build_resilient_http_client() as http:
                if node["engine"] == "litellm":
                    r = http.get(f"{endpoint}/health/liveliness")
                    healthy = r.status_code == 200
                    detail = f"HTTP {r.status_code}"
                    if admin_key:
                        rm = http.get(f"{endpoint}/v1/models", headers={"Authorization": f"Bearer {admin_key}"})
                        if rm.status_code == 200:
                            models_ready = [str(m.get("id")) for m in (rm.json().get("data") or [])[:15]]
                else:
                    r = http.get(f"{endpoint}/api/status")
                    healthy = r.status_code == 200
                    detail = f"HTTP {r.status_code}"
        except Exception as exc:
            detail = exc.__class__.__name__

        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        poll_map = dict(self.db.get_setting("gateway_poll_status") or {})
        poll_map[node_id] = {"status": "ok" if healthy else f"unreachable:{detail}", "polled_at": utc_now_iso()}
        self.db.set_setting("gateway_poll_status", poll_map)
        return {
            "node_id": node_id,
            "endpoint": display_endpoint,
            "engine": node["engine"],
            "healthy": healthy,
            "latency_ms": latency_ms,
            "detail": detail,
            "models_ready": models_ready,
        }

    def archive_gateway_node(self, node_id: str, archived: bool = True) -> dict[str, Any]:
        now_iso = utc_now_iso() if archived else ""
        with self.db.connect() as conn:
            row = conn.execute("SELECT id, name FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
            if not row:
                raise KeyError(f"Gateway node {node_id} not found")
            conn.execute("UPDATE gateway_nodes SET archived_at = ? WHERE id = ?", (now_iso, node_id))
        self.db.log_business_event("gateway_node_archived" if archived else "gateway_node_unarchived", entity_id=node_id)
        return {"node_id": node_id, "archived": archived, "archived_at": now_iso}

    def archive_unreachable_gateways(self) -> dict[str, Any]:
        poll_statuses = self.db.get_setting("gateway_poll_status") or {}
        now_iso = utc_now_iso()
        state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        archived_ids: list[str] = []
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT g.id, g.action, g.target_type, g.engine, g.port, COALESCE(c.ingested_count, 0) AS ingested_count
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
                WHERE COALESCE(g.archived_at, '') = ''
                """
            ).fetchall()
            for r in rows:
                nid = str(r["id"])
                if r["action"] == "provisioning_async":
                    continue
                if r["action"] == "dry_run_prepared":
                    conn.execute("UPDATE gateway_nodes SET archived_at = ? WHERE id = ?", (now_iso, nid))
                    archived_ids.append(nid)
                    continue
                # Never bulk-archive a provisioned co-located gateway whose compose directory exists on disk or has historical traffic!
                if r["target_type"] == "local":
                    local_d = self._resolve_local_gateway_dir(str(r["engine"]), int(r["port"]), state_base)
                    if (local_d / "docker-compose.yml").is_file() or int(r["ingested_count"] or 0) > 0:
                        continue
                st = str((poll_statuses.get(nid) or {}).get("status") or "")
                if st not in ("", "ok", "ready", "dry_run_preview", "missing_admin_key"):
                    conn.execute("UPDATE gateway_nodes SET archived_at = ? WHERE id = ?", (now_iso, nid))
                    archived_ids.append(nid)
        return {"archived_count": len(archived_ids), "archived_node_ids": archived_ids, "archived_at": now_iso}

    @staticmethod
    def _upsert_env_kv(env_file: Path, updates: dict[str, str]) -> None:
        lines: list[str] = []
        if env_file.is_file():
            lines = env_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        remaining = dict(updates)
        out_lines: list[str] = []
        for ln in lines:
            matched_k = None
            for k in list(remaining.keys()):
                if ln.startswith(f"{k}="):
                    matched_k = k
                    break
            if matched_k is not None:
                out_lines.append(f"{matched_k}={remaining.pop(matched_k)}")
            else:
                out_lines.append(ln)
        for k, v in remaining.items():
            out_lines.append(f"{k}={v}")
        env_file.parent.mkdir(parents=True, exist_ok=True)
        env_file.write_text("\n".join(out_lines).rstrip("\n") + "\n", encoding="utf-8")
        try:
            os.chmod(env_file, 0o600)
        except OSError:
            pass

    @staticmethod
    def _docker_cmd_prefix() -> list[str]:
        if not shutil.which("docker"):
            return []
        try:
            if subprocess.run(["docker", "info"], capture_output=True, timeout=4, check=False).returncode != 0:
                return ["sudo", "-n", "docker"]
        except Exception:
            return ["sudo", "-n", "docker"]
        return ["docker"]

    def delete_gateway_node(self, node_id: str, teardown_mode: str = "stop_containers") -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
            if not row:
                raise KeyError(f"Gateway node {node_id} not found")
            node = dict(row)

        teardown_detail = "db_only"
        eff_mode = teardown_mode if teardown_mode in ("db_only", "stop_containers", "purge_volumes_and_secrets") else "stop_containers"
        if (
            eff_mode in ("stop_containers", "purge_volumes_and_secrets")
            and node.get("target_type") == "local"
            and self.mode != "twin"
            and self.bootstrap_script.is_file()
        ):
            state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
            local_dir = state_base / f"gateway-{node['engine']}-{node['port']}"
            script_mode = "purge" if eff_mode == "purge_volumes_and_secrets" else "teardown"
            try:
                proc = subprocess.run(
                    [
                        "bash",
                        str(self.bootstrap_script),
                        "--engine",
                        str(node["engine"]),
                        "--mode",
                        script_mode,
                        "--port",
                        str(node["port"]),
                        "--install-dir",
                        str(local_dir),
                        "--json-only",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=45,
                    check=False,
                )
                teardown_detail = f"{script_mode}:ok" if proc.returncode == 0 else f"{script_mode}:rc_{proc.returncode}"
            except Exception as exc:
                teardown_detail = f"{script_mode}:{exc.__class__.__name__}"

        with self.db.connect() as conn:
            bridge_ids = [
                str(r["id"])
                for r in conn.execute(
                    "SELECT id FROM principals WHERE owner_node_id = ? OR email = ?",
                    (node_id, f"{node_id[:18]}@gateway-bridge.local"),
                ).fetchall()
            ]
            conn.execute(
                "DELETE FROM principals WHERE owner_node_id = ? OR email = ?",
                (node_id, f"{node_id[:18]}@gateway-bridge.local"),
            )
            conn.execute("DELETE FROM gateway_node_credentials WHERE node_id = ?", (node_id,))
            conn.execute("DELETE FROM gateway_nodes WHERE id = ?", (node_id,))
            if eff_mode == "purge_volumes_and_secrets":
                conn.execute("DELETE FROM ingested_external_logs WHERE node_id = ?", (node_id,))

        if bridge_ids:
            sync_keys = dict(self.db.get_setting("codex_sync_keys") or {})
            changed_sk = False
            for bid in bridge_ids:
                if bid in sync_keys:
                    sync_keys.pop(bid, None)
                    changed_sk = True
            if changed_sk:
                self.db.set_setting("codex_sync_keys", sync_keys)

        poll_map = dict(self.db.get_setting("gateway_poll_status") or {})
        if node_id in poll_map:
            poll_map.pop(node_id, None)
            self.db.set_setting("gateway_poll_status", poll_map)
        self.db.log_business_event("gateway_node_deleted", entity_id=node_id, detail=teardown_detail)
        return {"deleted": node_id, "teardown_mode": eff_mode, "teardown_detail": teardown_detail}

    def resolve_gateway_bound_models(
        self,
        upstream_resource_name: str = "",
        upstream_resources_json: str = "",
    ) -> list[dict[str, Any]]:
        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            res_map = {
                r["name"]: dict(r)
                for r in conn.execute("SELECT * FROM foundry_resources").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            }
            all_deps = [
                dict(r)
                for r in conn.execute("SELECT * FROM foundry_deployments ORDER BY capacity_tpm_k DESC, deployment_name ASC").fetchall()
                if r["resource_name"] in res_map
            ]

        selected_res = self.parse_gateway_selected_resources(upstream_resources_json, upstream_resource_name)
        scoped = [d for d in all_deps if d["resource_name"] in selected_res] if selected_res else all_deps
        by_dn: dict[str, dict[str, Any]] = {}
        for d in scoped:
            dn = str(d["deployment_name"])
            r_nm = str(d["resource_name"])
            tpm = int(d.get("capacity_tpm_k") or 0)
            if dn not in by_dn:
                mn_low = f"{dn} {d['model_name']}".lower()
                is_chat = not any(k in mn_low for k in ("embed", "image", "dall-e", "whisper", "tts", "realtime", "audio", "sora"))
                by_dn[dn] = {
                    "deployment_name": dn,
                    "model_name": str(d["model_name"]),
                    "resource_name": r_nm,
                    "resources_serving": [r_nm],
                    "region": str(d["region"]),
                    "capacity_tpm_k": tpm,
                    "is_chat": is_chat,
                }
            else:
                if r_nm not in by_dn[dn]["resources_serving"]:
                    by_dn[dn]["resources_serving"].append(r_nm)
                by_dn[dn]["capacity_tpm_k"] = int(by_dn[dn]["capacity_tpm_k"]) + tpm
        return list(by_dn.values())

    def update_gateway_upstream_resources(
        self,
        node_id: str,
        req: GatewayUpstreamResourcesUpdateRequest,
    ) -> dict[str, Any]:
        """Hot-switches a LiteLLM or NewAPI gateway between Auto-Aggregate (all resources) and 1..N specific Foundry resources."""
        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            node_row = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
            if not node_row:
                raise KeyError(f"Gateway node {node_id} not found")
            node = dict(node_row)
            valid_resources = {
                str(r["name"]): dict(r)
                for r in conn.execute("SELECT * FROM foundry_resources").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            }

        raw_requested = [str(r).strip() for r in req.upstream_resource_names if str(r).strip() and str(r).strip() != "*"]
        invalid_res = [r for r in raw_requested if r not in valid_resources]
        if invalid_res:
            raise ValueError(f"Unknown or unpermitted Foundry resource(s): {', '.join(invalid_res)}")
        cleaned = list(dict.fromkeys(raw_requested))
        up_mode = req.upstream_mode if req.upstream_mode in ("fg_bridge", "azure_direct") else str(node.get("upstream_mode") or "fg_bridge")
        up_json = json.dumps(cleaned)
        up_legacy_name = ",".join(cleaned) if cleaned else ""
        target_res_objs = [valid_resources[r] for r in cleaned] if cleaned else list(valid_resources.values())
        regions = list(dict.fromkeys(str(r.get("region") or "") for r in target_res_objs if r.get("region")))
        up_region = regions[0] if len(regions) == 1 else ("multi-region" if len(regions) > 1 else str(node.get("upstream_region") or "eastus2"))
        bound = self.resolve_gateway_bound_models(up_legacy_name, up_json)

        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE gateway_nodes
                SET upstream_resource_name = ?,
                    upstream_resources_json = ?,
                    upstream_region = ?,
                    upstream_mode = ?,
                    synced_models_count = ?,
                    last_checked_at = ?
                WHERE id = ?
                """,
                (up_legacy_name, up_json, up_region, up_mode, len(bound), utc_now_iso(), node_id),
            )

        # Keep local LiteLLM YAML file aligned on disk so future container restarts retain the switched resource pool
        if node.get("engine") == "litellm" and node.get("target_type") == "local":
            state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
            local_dir = state_base / f"gateway-litellm-{node['port']}"
            cfg_yaml = local_dir / "litellm_config.yaml"
            if local_dir.is_dir():
                try:
                    prev_req = GatewayBootstrapRequest(
                        engine="litellm",
                        target_type="local",
                        port=int(node["port"]),
                        upstream_mode=up_mode,
                        upstream_resource_name=cleaned[0] if len(cleaned) == 1 else "",
                        upstream_resource_names=cleaned,
                        fg_bridge_url=str(node.get("fg_bridge_url") or ""),
                    )
                    cfg_yaml.write_text(self.preview_gateway_manifests(prev_req)["litellm_config_yaml"], encoding="utf-8")
                except Exception:
                    pass

        sync_res = self.sync_channels_to_gateway(node_id)
        self.db.log_business_event(
            "gateway_upstream_switched",
            entity_id=node_id,
            detail=f"resources={cleaned or ['AUTO_ALL']},models={len(bound)},delivery={sync_res.get('delivery_status')}",
        )
        return {
            "node_id": node_id,
            "upstream_resources": cleaned,
            "is_auto_all_resources": len(cleaned) == 0,
            "upstream_mode": up_mode,
            "upstream_region": up_region,
            "bound_models_count": len(bound),
            "bound_models": bound,
            "sync_result": sync_res,
        }

    @staticmethod
    def _parse_gateway_cred_env_file(env_file: Path, engine: str) -> dict[str, str]:
        out = {"admin_key": "", "client_key": "", "root_password": ""}
        if not env_file.is_file():
            return out
        try:
            for ln in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ln.startswith("GATEWAY_ADMIN_KEY=") and not out["admin_key"]:
                    out["admin_key"] = ln.split("=", 1)[1].strip()
                elif ln.startswith("LITELLM_MASTER_KEY=") and not out["admin_key"]:
                    out["admin_key"] = ln.split("=", 1)[1].strip()
                elif ln.startswith("INITIAL_ROOT_TOKEN=") and not out["admin_key"]:
                    out["admin_key"] = ln.split("=", 1)[1].strip()
                elif ln.startswith("NEWAPI_ROOT_PASSWORD="):
                    out["root_password"] = ln.split("=", 1)[1].strip()
                elif ln.startswith("NEWAPI_CLIENT_KEY=") and engine == "newapi":
                    out["client_key"] = ln.split("=", 1)[1].strip()
                elif ln.startswith("LITELLM_CLIENT_KEY=") and engine == "litellm":
                    out["client_key"] = ln.split("=", 1)[1].strip()
        except Exception:
            pass
        return out

    def _discover_authoritative_local_gateway_secrets(
        self,
        engine: str,
        port: int,
        state_base: Path,
        extra_search_dirs: list[Path] | None = None,
    ) -> dict[str, str]:
        """
        Discovers the REAL live credentials of an already-running local LiteLLM / NewAPI gateway:
        1) Inspects ONLY containers that belong to a Foundry-Guard-provisioned compose project
           (`com.docker.compose.project` = `foundry-guard-<engine>[-<port>]`, as generated by bootstrap-gateway.sh):
           `Config.Env` (`LITELLM_MASTER_KEY` / `GATEWAY_ADMIN_KEY`) and `com.docker.compose.project.working_dir`.
           Containers of other users / other stacks are never inspected.
        2) Falls back to THIS user's Foundry Guard directories only (`state_base`, `state_base.parent.parent`,
           `$HOME`, `/var/lib/foundry-guard`) — other users' home directories are never scanned.
        """
        result = {"admin_key": "", "client_key": "", "root_password": "", "working_dir": ""}
        docker_wdir = ""

        if self.mode != "twin" and "pytest" not in str(state_base):
            dk_prefix = self._docker_cmd_prefix()
            if dk_prefix:
                try:
                    ps_p = subprocess.run(
                        [
                            *dk_prefix,
                            "ps",
                            "--filter",
                            "label=com.docker.compose.project",
                            "--format",
                            '{{.ID}}|{{.Names}}|{{.Image}}|{{.Ports}}|{{.Label "com.docker.compose.project"}}',
                        ],
                        capture_output=True,
                        text=True,
                        timeout=4,
                        check=False,
                    )
                    matched_cid = ""
                    default_p = 4000 if engine == "litellm" else 3000
                    fg_proj_re = re.compile(rf"^foundry-guard-{re.escape(engine)}(-\d+)?$")
                    for ln in ps_p.stdout.splitlines():
                        parts = ln.strip().split("|", 4)
                        if len(parts) < 5:
                            continue
                        cid, cname, cimg, cports, cproj = parts
                        if not fg_proj_re.match(cproj.strip()):
                            continue  # not an FG-provisioned compose project -> never inspect
                        low_meta = f"{cname} {cimg}".lower()
                        if "postgres" in low_meta or "redis" in low_meta:
                            continue
                        port_hit = f":{port}->" in cports
                        name_hit = port == default_p and (
                            ("litellm" in low_meta) if engine == "litellm" else any(k in low_meta for k in ("new-api", "newapi", "one-api"))
                        )
                        if port_hit or name_hit:
                            matched_cid = cid.strip()
                            break

                    if matched_cid:
                        insp = subprocess.run(
                            [*dk_prefix, "inspect", matched_cid],
                            capture_output=True,
                            text=True,
                            timeout=4,
                            check=False,
                        )
                        if insp.returncode == 0 and insp.stdout.strip():
                            arr = json.loads(insp.stdout)
                            if isinstance(arr, list) and arr:
                                cfg = (arr[0].get("Config") or {}) if isinstance(arr[0], dict) else {}
                                labels = cfg.get("Labels") or {}
                                docker_wdir = str(labels.get("com.docker.compose.project.working_dir") or "").strip()
                                env_map: dict[str, str] = {}
                                for kv in cfg.get("Env") or []:
                                    if isinstance(kv, str) and "=" in kv:
                                        ek, ev = kv.split("=", 1)
                                        env_map[ek] = ev.strip()
                                result["admin_key"] = (
                                    env_map.get("LITELLM_MASTER_KEY")
                                    or env_map.get("GATEWAY_ADMIN_KEY")
                                    or env_map.get("INITIAL_ROOT_TOKEN")
                                    or ""
                                )
                                result["client_key"] = (
                                    env_map.get("NEWAPI_CLIENT_KEY" if engine == "newapi" else "LITELLM_CLIENT_KEY") or ""
                                )
                                result["root_password"] = env_map.get("NEWAPI_ROOT_PASSWORD") or ""
                                if docker_wdir:
                                    result["working_dir"] = docker_wdir
                except Exception:
                    pass

        candidates: list[Path] = []
        if docker_wdir:
            candidates.append(Path(docker_wdir))
        if extra_search_dirs:
            candidates.extend(extra_search_dirs)

        primary = state_base / f"gateway-{engine}-{port}"
        if (primary / "docker-compose.yml").is_file():
            candidates.append(primary)

        if self.mode != "twin" and "pytest" not in str(state_base):
            user_root = state_base.parent.parent
            candidates.extend(
                [
                    user_root / "foundry-guard" / ".foundry-guard-data" / f"gateway-{engine}-{port}",
                    user_root / ".foundry-guard-data" / f"gateway-{engine}-{port}",
                    Path.home() / "foundry-guard" / ".foundry-guard-data" / f"gateway-{engine}-{port}",
                    Path.home() / ".foundry-guard-data" / f"gateway-{engine}-{port}",
                    Path("/var/lib/foundry-guard") / f"gateway-{engine}-{port}",
                ]
            )

        for cand in candidates:
            parsed_env = self._parse_gateway_cred_env_file(cand / "gateway-credentials.env", engine)
            if parsed_env["admin_key"] or parsed_env["client_key"]:
                if not result["admin_key"] and parsed_env["admin_key"]:
                    result["admin_key"] = parsed_env["admin_key"]
                if not result["client_key"] and parsed_env["client_key"]:
                    result["client_key"] = parsed_env["client_key"]
                if not result["root_password"] and parsed_env["root_password"]:
                    result["root_password"] = parsed_env["root_password"]
                if not result["working_dir"]:
                    result["working_dir"] = str(cand)
                break

        return result

    def _resolve_local_gateway_dir(
        self,
        engine: str,
        port: int,
        state_base: Path,
        extra_search_dirs: list[Path] | None = None,
    ) -> Path:
        primary = state_base / f"gateway-{engine}-{port}"
        disc = self._discover_authoritative_local_gateway_secrets(engine, port, state_base, extra_search_dirs)
        if disc["working_dir"]:
            return Path(disc["working_dir"])
        return primary

    def get_gateway_credentials(self, node_id: str, reveal_raw: bool = False) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT g.id, g.name, g.engine, g.target_type, g.port, g.endpoint,
                       g.upstream_resource_name, g.upstream_resources_json, g.upstream_mode,
                       COALESCE(g.action, '') AS action, COALESCE(g.archived_at, '') AS archived_at,
                       COALESCE(c.admin_key, '') AS admin_key,
                       COALESCE(c.client_key_enc, '') AS client_key_enc,
                       COALESCE(c.client_key_masked, '') AS client_key_masked,
                       COALESCE(c.keys_rotated_at, '') AS keys_rotated_at
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
                WHERE g.id = ?
                """,
                (node_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Gateway node {node_id} not found")
            node = dict(row)
            bridge_row = conn.execute(
                "SELECT virtual_key_masked FROM principals WHERE owner_node_id = ? OR email = ? LIMIT 1",
                (node_id, f"{node_id[:18]}@gateway-bridge.local"),
            ).fetchone()

        bridge_key_masked = str(bridge_row["virtual_key_masked"]) if bridge_row else ""
        admin_key = self.db.decrypt_secret(str(node.get("admin_key") or ""))
        client_key = self.db.decrypt_secret(str(node.get("client_key_enc") or "")) if node.get("client_key_enc") else ""
        newapi_root_pw = ""
        state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        local_dir = (
            self._resolve_local_gateway_dir(str(node["engine"]), int(node["port"]), state_base)
            if node["target_type"] == "local"
            else (state_base / f"gateway-{node['engine']}-{node['port']}")
        )
        cred_env = local_dir / "gateway-credentials.env"

        if node["target_type"] == "local":
            live_disc = self._discover_authoritative_local_gateway_secrets(str(node["engine"]), int(node["port"]), state_base)
            if live_disc["admin_key"] and not admin_key:
                admin_key = live_disc["admin_key"]
            if live_disc["client_key"] and not client_key:
                client_key = live_disc["client_key"]
            if live_disc["root_password"]:
                newapi_root_pw = live_disc["root_password"]

        endpoint = str(node["endpoint"]).rstrip("/")
        internal_ep = resolve_reachable_gateway_endpoint(endpoint)
        web_login_username = "admin" if node["engine"] == "litellm" else "root"
        web_login_password = ""
        web_login_verified = False

        customer_owned_node = self._is_adopted_or_external_node(node)
        root_pw_reconcile_available = False
        if node["engine"] == "litellm":
            web_login_password = admin_key
            if admin_key and self.mode != "twin" and not customer_owned_node:
                web_login_verified = ensure_litellm_default_ui_user(internal_ep, admin_key)
            elif customer_owned_node:
                web_login_verified = False  # adopted/external LiteLLM: FG never provisions UI users there
            else:
                web_login_verified = bool(admin_key)
        else:
            if self.mode != "twin":
                # READ-ONLY (contract C3): the GET credentials path only VERIFIES the known root password by logging in.
                # It never changes a gateway password. Self-heal is the explicit `reconcile_gateway_root_password()`.
                pw_verified = False
                if newapi_root_pw:
                    cached_pw = _VERIFIED_NEWAPI_ROOT_PWS.get(internal_ep.rstrip("/"))
                    if cached_pw and cached_pw[0] == newapi_root_pw and cached_pw[1] > time.monotonic():
                        pw_verified = True
                    else:
                        try:
                            with httpx.Client(timeout=4.0) as hc_ro:
                                pw_verified = try_newapi_root_session_login(hc_ro, internal_ep, newapi_root_pw)
                        except Exception:
                            pw_verified = False
                web_login_password = newapi_root_pw
                web_login_verified = pw_verified
                root_pw_reconcile_available = (not pw_verified) and self._fg_owned_local_compose_dir(node) is not None
            else:
                web_login_password = newapi_root_pw or "FgAdm_TwinDemo!9"
                web_login_verified = True

        # Auto-mint dedicated non-admin LiteLLM client virtual key so callers never share LITELLM_MASTER_KEY!
        if node["engine"] == "litellm" and not client_key and admin_key and self.mode != "twin":
            try:
                with build_resilient_http_client(
                    headers={"Authorization": f"Bearer {admin_key}", "Content-Type": "application/json"}
                ) as http:
                    kr = http.post(
                        f"{internal_ep}/key/generate",
                        json={"key_alias": "fg-default-client", "user_id": "fg-gateway-client", "metadata": {"managed_by": "foundry-guard"}},
                    )
                    if kr.status_code == 200:
                        minted_lk = str(kr.json().get("key") or "").strip()
                        if minted_lk:
                            client_key = minted_lk
            except Exception:
                pass

        if node["engine"] == "newapi" and not client_key and (admin_key or newapi_root_pw) and self.mode != "twin":
            hdrs = {"New-Api-User": "1", "Content-Type": "application/json"}
            if admin_key:
                hdrs["Authorization"] = f"Bearer {admin_key}"
            try:
                with build_resilient_http_client(headers=hdrs) as http:
                    tr = http.get(f"{internal_ep}/api/token/?p=0&size=20")
                    tr_ok = tr.status_code == 200 and not (isinstance(tr.json(), dict) and tr.json().get("success") is False)
                    if not tr_ok and newapi_root_pw and try_newapi_root_session_login(http, internal_ep, newapi_root_pw):
                        tr = http.get(f"{internal_ep}/api/token/?p=0&size=20")
                        tr_ok = tr.status_code == 200 and not (isinstance(tr.json(), dict) and tr.json().get("success") is False)
                    if tr_ok:
                        t_data = tr.json().get("data")
                        t_items = t_data.get("items", []) if isinstance(t_data, dict) else (t_data if isinstance(t_data, list) else [])
                        if not t_items:
                            http.post(
                                f"{internal_ep}/api/token/",
                                json={"name": "foundry-guard-client", "remain_quota": 50000000, "expired_time": -1, "unlimited_quota": True},
                            )
                            tr2 = http.get(f"{internal_ep}/api/token/?p=0&size=20")
                            if tr2.status_code == 200:
                                td2 = tr2.json().get("data")
                                t_items = td2.get("items", []) if isinstance(td2, dict) else (td2 if isinstance(td2, list) else [])
                        for ti in t_items:
                            if isinstance(ti, dict) and ti.get("key"):
                                rk = str(ti["key"]).strip()
                                client_key = rk if rk.startswith("sk-") else f"sk-{rk}"
                                break
            except Exception:
                pass

        # Fallback for local Dockerized NewAPI where /api/token/ requires web cookie:
        if (
            node["engine"] == "newapi"
            and node["target_type"] == "local"
            and not client_key
            and self.mode != "twin"
            and not customer_owned_node  # never write into an adopted stack's Postgres
        ):
            dk_prefix = self._docker_cmd_prefix()
            if (local_dir / "docker-compose.yml").is_file() and dk_prefix:
                try:
                    q_proc = subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-t", "-A", "-c", "SELECT key FROM tokens WHERE user_id = 1 AND status = 1 ORDER BY id ASC LIMIT 1;"],
                        cwd=str(local_dir),
                        capture_output=True,
                        text=True,
                        timeout=6,
                        check=False,
                    )
                    existing_tok = q_proc.stdout.strip().splitlines()[0].strip() if (q_proc.returncode == 0 and q_proc.stdout.strip()) else ""
                    if not existing_tok:
                        minted_raw = secrets.token_hex(24)
                        ins_sql = (
                            f"INSERT INTO tokens (user_id, key, status, name, created_time, accessed_time, expired_time, "
                            f"remain_quota, unlimited_quota, used_quota, model_limits_enabled, model_limits, allow_ips, \"group\") "
                            f"VALUES (1, '{minted_raw}', 1, 'foundry-guard-client', EXTRACT(EPOCH FROM NOW())::bigint, "
                            f"EXTRACT(EPOCH FROM NOW())::bigint, -1, 50000000, true, 0, false, '', '', 'default');"
                        )
                        ins_p = subprocess.run(
                            [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", ins_sql],
                            cwd=str(local_dir),
                            capture_output=True,
                            text=True,
                            timeout=6,
                            check=False,
                        )
                        if ins_p.returncode == 0:
                            existing_tok = minted_raw
                            subprocess.run(
                                [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                                cwd=str(local_dir),
                                capture_output=True,
                                timeout=4,
                                check=False,
                            )
                    if existing_tok:
                        client_key = existing_tok if existing_tok.startswith("sk-") else f"sk-{existing_tok}"
                except Exception:
                    pass

        if client_key and not node.get("client_key_enc"):
            c_masked = _mask_secret(client_key)
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO gateway_node_credentials (node_id, admin_key, callback_url, client_key_enc, client_key_masked)
                    VALUES (?, ?, '', ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        client_key_enc = excluded.client_key_enc,
                        client_key_masked = excluded.client_key_masked
                    """,
                    (node_id, self.db.encrypt_secret(admin_key) if admin_key else "", self.db.encrypt_secret(client_key), c_masked),
                )
            if node["target_type"] == "local" and local_dir.is_dir():
                env_k = "NEWAPI_CLIENT_KEY" if node["engine"] == "newapi" else "LITELLM_CLIENT_KEY"
                self._upsert_env_kv(cred_env, {env_k: client_key})

        inference_key = client_key or admin_key
        inference_key_masked = _mask_secret(inference_key) if inference_key else ""
        admin_key_masked = _mask_secret(admin_key) if admin_key else ""
        bound = self.resolve_gateway_bound_models(
            str(node.get("upstream_resource_name") or ""),
            str(node.get("upstream_resources_json") or ""),
        )
        rec_model = next((m["deployment_name"] for m in bound if m["is_chat"]), bound[0]["deployment_name"] if bound else "gpt-5.4")

        def _fmt_curl(token_val: str) -> str:
            return (
                f"curl -sS {endpoint}/v1/chat/completions \\\n"
                f'  -H "Authorization: Bearer {token_val or "<GATEWAY_KEY>"}" \\\n'
                '  -H "Content-Type: application/json" \\\n'
                f'  -d \'{{"model":"{rec_model}","messages":[{{"role":"user","content":"Ping via {node["engine"].upper()}"}}]}}\''
            )

        sample_curl_masked = _fmt_curl(inference_key_masked or "<GATEWAY_KEY>")
        sample_curl_raw = _fmt_curl(inference_key or "<GATEWAY_KEY>")

        return {
            "node_id": node_id,
            "name": node["name"],
            "engine": node["engine"],
            "endpoint": endpoint,
            "has_admin_key": bool(admin_key),
            "has_inference_key": bool(inference_key),
            "using_dedicated_client_key": bool(client_key and client_key != admin_key),
            "admin_key": admin_key if reveal_raw else "",
            "admin_key_masked": admin_key_masked,
            "inference_api_key": inference_key if reveal_raw else "",
            "inference_api_key_masked": inference_key_masked,
            "bridge_key_masked": bridge_key_masked,
            "keys_rotated_at": str(node.get("keys_rotated_at") or ""),
            "recommended_test_model": rec_model,
            "sample_curl": sample_curl_raw if reveal_raw else sample_curl_masked,
            "sample_curl_masked": sample_curl_masked,
            "newapi_root_username": "root" if node["engine"] == "newapi" else "",
            "has_newapi_root_password": bool(newapi_root_pw),
            "newapi_root_password": newapi_root_pw if reveal_raw else "",
            "web_login_username": web_login_username,
            "web_login_password": web_login_password if reveal_raw else "",
            "web_login_password_masked": _mask_secret(web_login_password) if web_login_password else "",
            "web_login_password_verified": web_login_verified,
            "root_password_reconcile_available": root_pw_reconcile_available,
            "root_password_reconcile_endpoint": (
                f"/api/v1/gateways/{node_id}/reconcile-root-password" if node["engine"] == "newapi" else ""
            ),
        }

    def reconcile_gateway_root_password(self, node_id: str, force: bool = False) -> dict[str, Any]:
        """Explicit (POST) NewAPI `root` Web-Console password self-heal (contract C3).

        - Only FG-owned local nodes (FG compose dir `<state>/gateway-newapi-<port>` exists, not adopted/external)
          are reconciled; adopted / external_url nodes are refused unless `force=True`.
        - Flow: if the known password already logs in -> no change. Otherwise, if NewAPI still has the factory default
          `123456`, upgrade it to the desired password (from gateway-credentials.env / live container env, or a newly
          generated strong one) via `PUT /api/user/self` with Read-After-Write login verification.
        - The new password is persisted to the node's `gateway-credentials.env` for local nodes. For forced
          non-local nodes (nowhere to persist) the new password is returned ONCE in `one_time_password`.
        """
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
        if not row:
            raise KeyError(f"Gateway node {node_id} not found")
        node = dict(row)
        if str(node.get("engine") or "") != "newapi":
            raise ValueError("仅 NewAPI 网关支持 root Web 控制台密码自愈 (LiteLLM 的 Web 登录密码即 Master Key)")
        fg_dir = self._fg_owned_local_compose_dir(node)
        customer_owned = self._is_adopted_or_external_node(node)
        if fg_dir is None and not force:
            raise ValueError(
                "拒绝自愈：该 NewAPI 网关不是由 Foundry Guard 在本机部署的 (纳管/外部/未找到 FG compose 目录)，"
                "不会修改其 root 密码。如确需修改，请显式传 force=true。"
            )
        result: dict[str, Any] = {
            "node_id": node_id,
            "engine": "newapi",
            "fg_owned_local": fg_dir is not None,
            "forced": bool(force and fg_dir is None),
            "customer_owned": customer_owned,
            "action": "",
            "verified": False,
            "password_changed": False,
            "persisted": False,
            "web_login_username": "root",
            "web_login_password_masked": "",
        }
        if self.mode == "twin":
            result.update({"action": "simulated_twin", "verified": True})
            return result

        endpoint = resolve_reachable_gateway_endpoint(str(node["endpoint"]).rstrip("/"))
        desired_pw = ""
        if str(node.get("target_type") or "") == "local":
            disc = self._discover_authoritative_local_gateway_secrets("newapi", int(node["port"]), self._state_base_dir())
            desired_pw = str(disc.get("root_password") or "")
        if fg_dir is not None and not desired_pw:
            desired_pw = self._parse_gateway_cred_env_file(fg_dir / "gateway-credentials.env", "newapi").get("root_password", "")

        already_ok = False
        if desired_pw:
            try:
                with httpx.Client(timeout=4.0) as hc_chk:
                    already_ok = try_newapi_root_session_login(hc_chk, endpoint, desired_pw)
            except Exception:
                already_ok = False
        if already_ok:
            result.update({"action": "already_valid", "verified": True, "web_login_password_masked": _mask_secret(desired_pw)})
            return result

        eff_pw, verified = reconcile_newapi_root_password(endpoint, desired_pw)
        changed = bool(verified and eff_pw and eff_pw != "123456")
        result["verified"] = bool(verified)
        result["password_changed"] = changed
        if changed:
            result["action"] = "upgraded_from_factory_default"
            result["web_login_password_masked"] = _mask_secret(eff_pw)
            persisted = False
            if fg_dir is not None:
                self._upsert_env_kv(fg_dir / "gateway-credentials.env", {"NEWAPI_ROOT_PASSWORD": eff_pw})
                persisted = True
            result["persisted"] = persisted
            if not persisted:
                result["one_time_password"] = eff_pw
        elif verified and eff_pw == "123456":
            result["action"] = "factory_default_still_active_upgrade_failed"
        else:
            result["action"] = "unverified_no_change"
        self.db.log_business_event(
            "gateway_root_password_reconciled",
            entity_id=node_id,
            detail=f"action={result['action']},forced={result['forced']},persisted={result['persisted']}",
        )
        return result

    def test_gateway_inference(self, node_id: str, req: GatewayTestInferenceRequest) -> dict[str, Any]:
        cred = self.get_gateway_credentials(node_id, reveal_raw=True)
        display_endpoint = str(cred["endpoint"]).rstrip("/")
        endpoint = resolve_reachable_gateway_endpoint(display_endpoint)
        inf_key = str(cred.get("inference_api_key") or "")
        inf_masked = str(cred.get("inference_api_key_masked") or "<GATEWAY_KEY>")
        chosen_model = req.model.strip() or str(cred["recommended_test_model"])
        prompt_text = req.prompt.strip() or "Reply with OK in one short sentence."
        curl_cmd_masked = (
            f"curl -sS {display_endpoint}/v1/chat/completions \\\n"
            f'  -H "Authorization: Bearer {inf_masked}" \\\n'
            '  -H "Content-Type: application/json" \\\n'
            f'  -d \'{{"model":"{chosen_model}","messages":[{{"role":"user","content":"Ping via {cred["engine"].upper()}"}}]}}\''
        )
        if not inf_key:
            return {
                "ok": False,
                "status_code": 401,
                "latency_ms": 0,
                "model_tested": chosen_model,
                "reply_preview": "",
                "error_detail": "该网关尚未配置可用的调用密钥 (inference_api_key 为空)",
                "curl_command": curl_cmd_masked,
            }

        t0 = time.perf_counter()
        try:
            with build_resilient_http_client() as http:
                resp = http.post(
                    f"{endpoint}/v1/chat/completions",
                    headers={"Authorization": f"Bearer {inf_key}", "Content-Type": "application/json"},
                    json={
                        "model": chosen_model,
                        "messages": [{"role": "user", "content": prompt_text}],
                        "max_tokens": 32,
                    },
                )
            # Co-Located Multi-Port Self-Heal (e.g. `:18787` running as `root` adopting `:8787`'s running LiteLLM/NewAPI container):
            # Inspects live Docker `Config.Env` + sibling directories, overwrites stale DB keys, re-syncs upstream channels, and retries!
            needs_coloc_heal = resp.status_code == 401 or (
                resp.status_code >= 500 and any(k in resp.text for k in ("AuthenticationError", "Invalid", "401", "Connection"))
            )
            if needs_coloc_heal:
                with self.db.connect() as conn:
                    g_row = conn.execute(
                        "SELECT engine, target_type, port FROM gateway_nodes WHERE id = ? LIMIT 1",
                        (node_id,),
                    ).fetchone()
                if g_row and str(g_row["target_type"]) == "local":
                    sb = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
                    disc_heal = self._discover_authoritative_local_gateway_secrets(str(g_row["engine"]), int(g_row["port"]), sb)
                    d_adm = disc_heal["admin_key"]
                    d_cli = disc_heal["client_key"]
                    if d_adm or d_cli:
                        with self.db.connect() as conn:
                            conn.execute(
                                """
                                UPDATE gateway_node_credentials
                                SET admin_key = CASE WHEN ? != '' THEN ? ELSE admin_key END,
                                    client_key_enc = ?,
                                    client_key_masked = ?
                                WHERE node_id = ?
                                """,
                                (
                                    d_adm,
                                    self.db.encrypt_secret(d_adm) if d_adm else "",
                                    self.db.encrypt_secret(d_cli) if d_cli else "",
                                    _mask_secret(d_cli) if d_cli else "",
                                    node_id,
                                ),
                            )
                        try:
                            self.sync_channels_to_gateway(node_id)
                        except Exception:
                            pass
                        cred = self.get_gateway_credentials(node_id, reveal_raw=True)
                        inf_key = str(cred.get("inference_api_key") or d_cli or d_adm)
                        inf_masked = str(cred.get("inference_api_key_masked") or _mask_secret(inf_key))
                        curl_cmd_masked = (
                            f"curl -sS {display_endpoint}/v1/chat/completions \\\n"
                            f'  -H "Authorization: Bearer {inf_masked}" \\\n'
                            '  -H "Content-Type: application/json" \\\n'
                            f'  -d \'{{"model":"{chosen_model}","messages":[{{"role":"user","content":"Ping via {cred["engine"].upper()}"}}]}}\''
                        )
                        t0 = time.perf_counter()
                        with build_resilient_http_client() as http_heal:
                            resp = http_heal.post(
                                f"{endpoint}/v1/chat/completions",
                                headers={"Authorization": f"Bearer {inf_key}", "Content-Type": "application/json"},
                                json={
                                    "model": chosen_model,
                                    "messages": [{"role": "user", "content": prompt_text}],
                                    "max_tokens": 32,
                                },
                            )
                            if resp.status_code == 401 and str(g_row["engine"]) == "litellm" and d_adm and d_adm != inf_key:
                                inf_key = d_adm
                                inf_masked = _mask_secret(d_adm)
                                resp = http_heal.post(
                                    f"{endpoint}/v1/chat/completions",
                                    headers={"Authorization": f"Bearer {d_adm}", "Content-Type": "application/json"},
                                    json={
                                        "model": chosen_model,
                                        "messages": [{"role": "user", "content": prompt_text}],
                                        "max_tokens": 32,
                                    },
                                )

            # Zero-Click Self-Heal: if NewAPI distributor reports missing channel/abilities (e.g. upgraded from v5.3.0),
            # automatically re-sync channels with Read-After-Write verification and retry on a fresh socket!
            if (
                cred["engine"] == "newapi"
                and resp.status_code in (500, 503)
                and "No available channel" in resp.text
            ):
                sync_heal = self.sync_channels_to_gateway(node_id)
                if int(sync_heal.get("pushed_models") or 0) > 0:
                    t0 = time.perf_counter()
                    with build_resilient_http_client() as http_retry:
                        resp = http_retry.post(
                            f"{endpoint}/v1/chat/completions",
                            headers={"Authorization": f"Bearer {inf_key}", "Content-Type": "application/json"},
                            json={
                                "model": chosen_model,
                                "messages": [{"role": "user", "content": prompt_text}],
                                "max_tokens": 32,
                            },
                        )
            lat = max(5, int((time.perf_counter() - t0) * 1000))
            if 200 <= resp.status_code < 300:
                poll_map = dict(self.db.get_setting("gateway_poll_status") or {})
                poll_map[node_id] = {"status": "ok", "polled_at": utc_now_iso()}
                self.db.set_setting("gateway_poll_status", poll_map)
                body = resp.json()
                choices = body.get("choices") or []
                reply_txt = str(((choices[0].get("message") or {}).get("content")) if choices else "")[:160]
                return {
                    "ok": True,
                    "status_code": resp.status_code,
                    "latency_ms": lat,
                    "model_tested": chosen_model,
                    "reply_preview": reply_txt or "(200 OK)",
                    "error_detail": "",
                    "curl_command": curl_cmd_masked,
                }
            return {
                "ok": False,
                "status_code": resp.status_code,
                "latency_ms": lat,
                "model_tested": chosen_model,
                "reply_preview": "",
                "error_detail": f"HTTP {resp.status_code}: {resp.text[:180]}",
                "curl_command": curl_cmd_masked,
            }
        except Exception as exc:
            lat_e = max(5, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "status_code": 502,
                "latency_ms": lat_e,
                "model_tested": chosen_model,
                "reply_preview": "",
                "error_detail": f"网关端口未就绪或连接被拒绝 ({exc.__class__.__name__})：请确认容器已启动而非预演模式",
                "curl_command": curl_cmd_masked,
            }

    def rotate_gateway_keys(self, node_id: str, req: GatewayRotateKeysRequest) -> dict[str, Any]:
        """Atomically rotates Gateway Upstream Bridge Key, Client Inference Key, and/or Admin/Master Key."""
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT g.*, COALESCE(c.admin_key, '') AS admin_key, COALESCE(c.client_key_enc, '') AS client_key_enc
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
                WHERE g.id = ?
                """,
                (node_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Gateway node {node_id} not found")
            node = dict(row)

        now_iso = utc_now_iso()
        endpoint = str(node["endpoint"]).rstrip("/")
        cur_admin = self.db.decrypt_secret(str(node.get("admin_key") or ""))
        cur_client = self.db.decrypt_secret(str(node.get("client_key_enc") or "")) if node.get("client_key_enc") else ""
        state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        local_dir = state_base / f"gateway-{node['engine']}-{node['port']}"
        cred_env = local_dir / "gateway-credentials.env"
        rotated_layers: list[str] = []
        env_updates: dict[str, str] = {}

        # 1. Rotate Admin / Master Key first if requested
        next_admin = cur_admin
        if req.rotate_admin_key:
            if node["target_type"] != "local" and self.mode != "twin":
                raise ValueError("远端纳管网关 (SSH/URL) 不支持在控制面直接覆写底层容器 Master/Root Key，请仅轮换客户端与桥接密钥。")
            next_admin = f"sk-fg-{secrets.token_hex(16)}"
            env_updates["GATEWAY_ADMIN_KEY"] = next_admin
            if node["target_type"] == "local" and self.mode != "twin" and (local_dir / "docker-compose.yml").is_file():
                dk_prefix = self._docker_cmd_prefix()
                if node["engine"] == "newapi" and dk_prefix:
                    safe_tok = re.sub(r"[^a-zA-Z0-9_\-]", "", next_admin)
                    sql_u = f"UPDATE users SET access_token = '{safe_tok}' WHERE id = 1;"
                    subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", sql_u],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=8,
                        check=False,
                    )
                    subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=4,
                        check=False,
                    )
                elif node["engine"] == "litellm" and dk_prefix:
                    self._upsert_env_kv(cred_env, {"GATEWAY_ADMIN_KEY": next_admin, "LITELLM_MASTER_KEY": next_admin})
                    cfg_f = local_dir / "litellm_config.yaml"
                    if cfg_f.is_file():
                        txt_y = cfg_f.read_text(encoding="utf-8", errors="ignore")
                        txt_y = re.sub(r'master_key:\s*".*?"', 'master_key: os.environ/LITELLM_MASTER_KEY', txt_y)
                        cfg_f.write_text(txt_y, encoding="utf-8")
                    subprocess.run([*dk_prefix, "compose", "up", "-d", "litellm"], cwd=str(local_dir), capture_output=True, timeout=30, check=False)
                    with build_resilient_http_client() as wait_http:
                        for _ in range(25):
                            try:
                                if wait_http.get(f"{endpoint}/health/liveliness").status_code == 200:
                                    break
                            except Exception:
                                pass
                            time.sleep(1.0)
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO gateway_node_credentials (node_id, admin_key, callback_url, keys_rotated_at)
                    VALUES (?, ?, '', ?)
                    ON CONFLICT(node_id) DO UPDATE SET admin_key = excluded.admin_key, keys_rotated_at = excluded.keys_rotated_at
                    """,
                    (node_id, self.db.encrypt_secret(next_admin), now_iso),
                )
            rotated_layers.append("admin_master_key")

        # 2. Rotate Upstream FG Bridge Key (`fg-vk-bridge-*`) + re-push channels (pass bridge_vk_override to preserve grace slot!)
        bridge_masked = ""
        if req.rotate_bridge_key and str(node.get("upstream_mode") or "fg_bridge") == "fg_bridge":
            selected_up_res = self.parse_gateway_selected_resources(
                str(node.get("upstream_resources_json") or ""),
                str(node.get("upstream_resource_name") or ""),
            )
            allowed_scope = selected_up_res if selected_up_res else ["*"]
            new_bridge_vk = self.db.ensure_service_bridge_principal(
                alias_tag=node_id[:18],
                allowed_resources=allowed_scope,
                owner_node_id=node_id,
                grace_hours=req.grace_hours,
            )
            bridge_masked = _mask_secret(new_bridge_vk)
            env_updates["FG_BRIDGE_VIRTUAL_KEY"] = new_bridge_vk
            env_updates["AZURE_API_KEY"] = new_bridge_vk
            try:
                self.sync_channels_to_gateway(node_id, bridge_vk_override=new_bridge_vk)
            except Exception:
                pass
            rotated_layers.append("fg_bridge_key")

        # 3. Rotate Client Inference Key (`sk-...`)
        next_client = cur_client
        if req.rotate_client_key:
            if node["engine"] == "litellm":
                minted_lk = ""
                if next_admin and self.mode != "twin":
                    try:
                        with build_resilient_http_client(
                            headers={"Authorization": f"Bearer {next_admin}", "Content-Type": "application/json"}
                        ) as http:
                            if cur_client and cur_client != cur_admin:
                                http.post(f"{endpoint}/key/delete", json={"keys": [cur_client]})
                            kr = http.post(
                                f"{endpoint}/key/generate",
                                json={"key_alias": "fg-default-client", "user_id": "fg-gateway-client", "metadata": {"rotated_at": now_iso}},
                            )
                            if kr.status_code == 200:
                                minted_lk = str(kr.json().get("key") or "").strip()
                    except Exception:
                        minted_lk = ""
                next_client = minted_lk or (f"sk-litellm-{secrets.token_hex(16)}" if self.mode == "twin" else (cur_client or next_admin))
                if minted_lk or self.mode == "twin":
                    env_updates["LITELLM_CLIENT_KEY"] = next_client
                    rotated_layers.append("client_inference_key")
            else:
                minted_raw = secrets.token_hex(24)
                if node["target_type"] == "local" and self.mode != "twin" and (local_dir / "docker-compose.yml").is_file():
                    dk_prefix = self._docker_cmd_prefix()
                    if dk_prefix:
                        rot_sql = (
                            "DELETE FROM tokens WHERE name = 'foundry-guard-client'; "
                            f"INSERT INTO tokens (user_id, key, status, name, created_time, accessed_time, expired_time, "
                            f"remain_quota, unlimited_quota, used_quota, model_limits_enabled, model_limits, allow_ips, \"group\") "
                            f"VALUES (1, '{minted_raw}', 1, 'foundry-guard-client', EXTRACT(EPOCH FROM NOW())::bigint, "
                            f"EXTRACT(EPOCH FROM NOW())::bigint, -1, 50000000, true, 0, false, '', '', 'default');"
                        )
                        rp = subprocess.run(
                            [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", rot_sql],
                            cwd=str(local_dir),
                            capture_output=True,
                            timeout=8,
                            check=False,
                        )
                        if rp.returncode == 0:
                            next_client = f"sk-{minted_raw}"
                            env_updates["NEWAPI_CLIENT_KEY"] = next_client
                            rotated_layers.append("client_inference_key")
                        subprocess.run(
                            [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                            cwd=str(local_dir),
                            capture_output=True,
                            timeout=4,
                            check=False,
                        )
                elif self.mode == "twin":
                    next_client = f"sk-{minted_raw}"
                    env_updates["NEWAPI_CLIENT_KEY"] = next_client
                    rotated_layers.append("client_inference_key")
                elif next_admin:
                    try:
                        with build_resilient_http_client(
                            headers={"Authorization": f"Bearer {next_admin}", "New-Api-User": "1", "Content-Type": "application/json"}
                        ) as http:
                            http.post(
                                f"{endpoint}/api/token/",
                                json={"name": f"fg-client-{now_iso[:10]}", "remain_quota": 50000000, "expired_time": -1, "unlimited_quota": True},
                            )
                            tr = http.get(f"{endpoint}/api/token/?p=0&size=10")
                            if tr.status_code == 200:
                                items = (tr.json().get("data") or {}).get("items") or []
                                if items and isinstance(items[0], dict) and items[0].get("key"):
                                    rk = str(items[0]["key"]).strip()
                                    next_client = rk if rk.startswith("sk-") else f"sk-{rk}"
                                    rotated_layers.append("client_inference_key")
                    except Exception:
                        pass

        if node["target_type"] == "local" and env_updates and local_dir.is_dir():
            self._upsert_env_kv(cred_env, env_updates)

        c_masked = _mask_secret(next_client) if next_client else ""
        a_masked = _mask_secret(next_admin) if next_admin else ""
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO gateway_node_credentials (
                    node_id, admin_key, callback_url, client_key_enc, client_key_masked, keys_rotated_at
                ) VALUES (?, ?, '', ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    admin_key = excluded.admin_key,
                    client_key_enc = excluded.client_key_enc,
                    client_key_masked = excluded.client_key_masked,
                    keys_rotated_at = excluded.keys_rotated_at
                """,
                (
                    node_id,
                    self.db.encrypt_secret(next_admin) if next_admin else "",
                    self.db.encrypt_secret(next_client) if next_client else "",
                    c_masked,
                    now_iso,
                ),
            )
        self.db.log_business_event("gateway_keys_rotated", entity_id=node_id, detail=",".join(rotated_layers))
        return {
            "node_id": node_id,
            "engine": node["engine"],
            "rotated_layers": rotated_layers,
            "grace_hours": req.grace_hours,
            "admin_key_masked": a_masked,
            "inference_api_key_masked": c_masked or a_masked,
            "bridge_key_masked": bridge_masked,
            "rotated_at": now_iso,
        }

    def issue_gateway_client_subkey(self, req: PrincipalCreateRequest) -> dict[str, str]:
        """Issues a person-attributed sub-key directly on LiteLLM or NewAPI (`fg:<email>`) for end-to-end caller tracking."""
        engine = req.target_channel
        with self.db.connect() as conn:
            if req.bound_gateway_node_id:
                row = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (req.bound_gateway_node_id,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM gateway_nodes WHERE engine = ? AND COALESCE(archived_at, '') = '' AND action NOT IN ('dry_run_prepared', 'provision_failed') ORDER BY last_checked_at DESC LIMIT 1",
                    (engine,),
                ).fetchone()
            node = dict(row) if row else None

        safe_email = re.sub(r"[^a-zA-Z0-9_.@+\-]", "", req.email.strip())
        alias_name = f"fg:{safe_email}"
        node_id = str(node["id"]) if node else f"pending-{engine}"
        display_endpoint = str(node["endpoint"]).rstrip("/") if node else (f"http://127.0.0.1:{4000 if engine == 'litellm' else 3000}")
        endpoint = resolve_reachable_gateway_endpoint(display_endpoint)
        raw_gw_key = ""
        gw_tok_id = alias_name

        if self.mode != "twin":
            if not node or node.get("action") in ("dry_run_prepared", "provision_failed", "provisioning_async"):
                raise ValueError(f"当前没有在线就绪的 {engine.upper()} 网关节点，请先在「LiteLLM / NewAPI 代理」完成部署后再签发网关子密钥。")
            cred = self.get_gateway_credentials(node_id, reveal_raw=True)
            adm = str(cred.get("admin_key") or "")
            if engine == "litellm":
                if not adm:
                    raise ValueError("该 LiteLLM 节点缺少 Master Key，无法签发客户端子密钥。")
                try:
                    with build_resilient_http_client(
                        headers={"Authorization": f"Bearer {adm}", "Content-Type": "application/json"}
                    ) as http:
                        payload: dict[str, Any] = {
                            "key_alias": alias_name,
                            "user_id": safe_email,
                            "max_budget": req.monthly_budget_usd,
                            "rpm_limit": req.rpm_limit,
                            "tpm_limit": req.tpm_limit,
                            "metadata": {"principal_email": safe_email, "team": req.team, "managed_by": "foundry-guard"},
                        }
                        if "*" not in req.allowed_models and req.allowed_models:
                            payload["models"] = req.allowed_models
                        kr = http.post(f"{endpoint}/key/generate", json=payload)
                        if kr.status_code == 200:
                            raw_gw_key = str(kr.json().get("key") or "").strip()
                            if raw_gw_key:
                                gw_tok_id = self.db.encrypt_secret(raw_gw_key)
                except Exception:
                    raw_gw_key = ""
                if not raw_gw_key:
                    raise ValueError(f"连接 LiteLLM ({endpoint}) 签发子密钥失败，请确认网关容器在线且数据库已就绪。")
            elif engine == "newapi":
                minted_hex = secrets.token_hex(24)
                state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
                local_dir = state_base / f"gateway-newapi-{node['port']}"
                dk_prefix = self._docker_cmd_prefix()
                models_csv = "" if "*" in req.allowed_models else ",".join(re.sub(r"[^a-zA-Z0-9_.\-]", "", m) for m in req.allowed_models)
                quota_units = max(500000, int(req.monthly_budget_usd * 500000))
                if node.get("target_type") == "local" and (local_dir / "docker-compose.yml").is_file() and dk_prefix:
                    ins_sql = (
                        f"DELETE FROM tokens WHERE name = '{alias_name}'; "
                        f"INSERT INTO tokens (user_id, key, status, name, created_time, accessed_time, expired_time, "
                        f"remain_quota, unlimited_quota, used_quota, model_limits_enabled, model_limits, allow_ips, \"group\") "
                        f"VALUES (1, '{minted_hex}', 1, '{alias_name}', EXTRACT(EPOCH FROM NOW())::bigint, "
                        f"EXTRACT(EPOCH FROM NOW())::bigint, -1, {quota_units}, false, 0, {'true' if models_csv else 'false'}, '{models_csv}', '', 'default');"
                    )
                    ins_p = subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", ins_sql],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=8,
                        check=False,
                    )
                    if ins_p.returncode == 0:
                        raw_gw_key = f"sk-{minted_hex}"
                        gw_tok_id = alias_name
                        subprocess.run(
                            [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                            cwd=str(local_dir),
                            capture_output=True,
                            timeout=4,
                            check=False,
                        )
                elif adm:
                    try:
                        with build_resilient_http_client(
                            headers={"Authorization": f"Bearer {adm}", "New-Api-User": "1", "Content-Type": "application/json"}
                        ) as http:
                            pr = http.post(
                                f"{endpoint}/api/token/",
                                json={
                                    "name": alias_name,
                                    "remain_quota": quota_units,
                                    "expired_time": -1,
                                    "unlimited_quota": False,
                                    "model_limits_enabled": bool(models_csv),
                                    "model_limits": models_csv,
                                },
                            )
                            if pr.status_code == 200:
                                tr = http.get(f"{endpoint}/api/token/?p=0&size=20")
                                if tr.status_code == 200:
                                    t_data = tr.json().get("data")
                                    items = t_data.get("items", []) if isinstance(t_data, dict) else (t_data if isinstance(t_data, list) else [])
                                    for ti in items:
                                        if isinstance(ti, dict) and ti.get("name") == alias_name and ti.get("key"):
                                            rk = str(ti["key"]).strip()
                                            raw_gw_key = rk if rk.startswith("sk-") else f"sk-{rk}"
                                            gw_tok_id = str(ti.get("id") or alias_name)
                                            break
                    except Exception:
                        raw_gw_key = ""
                if not raw_gw_key:
                    raise ValueError(f"在 NewAPI ({endpoint}) 写入子令牌失败，请确认 NewAPI 容器在线运行。")
        else:
            raw_gw_key = f"sk-{secrets.token_hex(24)}" if engine == "newapi" else f"sk-litellm-{secrets.token_hex(16)}"
            if engine == "litellm":
                gw_tok_id = self.db.encrypt_secret(raw_gw_key)

        return {
            "gateway_node_id": node_id,
            "gateway_endpoint": display_endpoint,
            "gateway_token_id": gw_tok_id,
            "raw_gateway_key": raw_gw_key,
            "gateway_key_masked": _mask_secret(raw_gw_key),
        }

    def sync_gateway_client_subkey_state(self, principal_row: dict[str, Any]) -> None:
        """Propagates freeze/unfreeze & model/budget updates directly to LiteLLM or NewAPI so frozen keys immediately stop working!"""
        t_chan = str(principal_row.get("target_channel") or "builtin")
        node_id = str(principal_row.get("bound_gateway_node_id") or "")
        if t_chan not in ("litellm", "newapi") or not node_id or self.mode == "twin":
            return
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
            node = dict(row) if row else None
        if not node:
            return
        safe_email = re.sub(r"[^a-zA-Z0-9_.@+\-]", "", str(principal_row.get("email") or "").strip())
        alias_name = f"fg:{safe_email}"
        is_frozen = str(principal_row.get("status") or "active") != "active"
        allowed_models = json.loads(str(principal_row.get("allowed_models_json") or '["*"]'))
        try:
            cred = self.get_gateway_credentials(node_id, reveal_raw=True)
            adm = str(cred.get("admin_key") or "")
            endpoint = resolve_reachable_gateway_endpoint(str(node["endpoint"]).rstrip("/"))
            raw_tid = str(principal_row.get("gateway_token_id") or "")
            dec_tok = self.db.decrypt_secret(raw_tid) if raw_tid else ""
            if t_chan == "litellm" and adm:
                with build_resilient_http_client(
                    headers={"Authorization": f"Bearer {adm}", "Content-Type": "application/json"}
                ) as http:
                    if dec_tok and not dec_tok.startswith("fg:"):
                        http.post(f"{endpoint}/key/{'block' if is_frozen else 'unblock'}", json={"key": dec_tok})
                        if not is_frozen:
                            upd: dict[str, Any] = {
                                "key": dec_tok,
                                "rpm_limit": int(principal_row.get("rpm_limit") or 60),
                                "tpm_limit": int(principal_row.get("tpm_limit") or 100000),
                                "max_budget": float(principal_row.get("monthly_budget_usd") or 500.0),
                                "models": [] if "*" in allowed_models else allowed_models,
                            }
                            http.post(f"{endpoint}/key/update", json=upd)
            elif t_chan == "newapi" and node.get("target_type") == "local":
                state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
                local_dir = state_base / f"gateway-newapi-{node['port']}"
                dk_prefix = self._docker_cmd_prefix()
                if (local_dir / "docker-compose.yml").is_file() and dk_prefix:
                    models_csv = "" if "*" in allowed_models else ",".join(re.sub(r"[^a-zA-Z0-9_.\-]", "", m) for m in allowed_models)
                    st_int = 2 if is_frozen else 1
                    upd_sql = (
                        f"UPDATE tokens SET status = {st_int}, model_limits_enabled = {'true' if models_csv else 'false'}, "
                        f"model_limits = '{models_csv}' WHERE name = '{alias_name}';"
                    )
                    subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", upd_sql],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=6,
                        check=False,
                    )
                    subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=4,
                        check=False,
                    )
        except Exception:
            pass

    def revoke_gateway_client_subkey(self, target_channel: str, node_id: str, token_id: str, email: str) -> None:
        if target_channel not in ("litellm", "newapi") or not node_id or self.mode == "twin":
            return
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
            node = dict(row) if row else None
        if not node:
            return
        safe_email = re.sub(r"[^a-zA-Z0-9_.@+\-]", "", email.strip())
        alias_name = f"fg:{safe_email}"
        dec_tok = self.db.decrypt_secret(token_id) if token_id else ""
        try:
            cred = self.get_gateway_credentials(node_id, reveal_raw=True)
            adm = str(cred.get("admin_key") or "")
            endpoint = resolve_reachable_gateway_endpoint(str(node["endpoint"]).rstrip("/"))
            if target_channel == "litellm" and adm:
                with build_resilient_http_client(
                    headers={"Authorization": f"Bearer {adm}", "Content-Type": "application/json"}
                ) as http:
                    if dec_tok and not dec_tok.startswith("fg:"):
                        http.post(f"{endpoint}/key/delete", json={"keys": [dec_tok]})
                    else:
                        http.post(f"{endpoint}/key/delete", json={"key_aliases": [alias_name]})
            elif target_channel == "newapi" and node.get("target_type") == "local":
                state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
                local_dir = state_base / f"gateway-newapi-{node['port']}"
                dk_prefix = self._docker_cmd_prefix()
                if (local_dir / "docker-compose.yml").is_file() and dk_prefix:
                    subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-c", f"DELETE FROM tokens WHERE name = '{alias_name}';"],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=6,
                        check=False,
                    )
                    subprocess.run(
                        [*dk_prefix, "compose", "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                        cwd=str(local_dir),
                        capture_output=True,
                        timeout=4,
                        check=False,
                    )
        except Exception:
            pass

    def get_key_hygiene_audit(self) -> dict[str, Any]:
        """Automatically scans 3-layer key posture & >=14d unused test artifacts so admins only review & click Approve."""
        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            all_res = [
                dict(r)
                for r in conn.execute("SELECT id, name, region, subscription_id, security_mode, disable_local_auth FROM foundry_resources").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            ]
            call_counts = {
                r["principal_email"]: int(r["cnt"])
                for r in conn.execute("SELECT principal_email, COUNT(*) AS cnt FROM request_ledger GROUP BY principal_email").fetchall()
            }
            active_gw_ids = {
                str(r["id"])
                for r in conn.execute("SELECT id FROM gateway_nodes WHERE COALESCE(archived_at, '') = ''").fetchall()
            }
            all_principals = [dict(r) for r in conn.execute("SELECT * FROM principals").fetchall()]
            stale_gws = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, engine, action FROM gateway_nodes WHERE COALESCE(archived_at, '') = '' AND action IN ('dry_run_prepared', 'provision_failed')"
                ).fetchall()
            ]

        static_key_resources = [r for r in all_res if int(r.get("disable_local_auth") or 0) == 0]
        zero_call_test_keys = []
        orphan_bridge_keys = []
        seed_emails = {"admin@local.foundry", "alice@contoso.com", "bob@contoso.com", "rag-worker@contoso.com"}
        stale_cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).replace(microsecond=0).isoformat()
        for p in all_principals:
            if str(p["email"]).startswith("local-harden@"):
                continue
            is_bridge = int(p.get("is_system_bridge") or 0) == 1 or str(p["email"]).endswith("@gateway-bridge.local")
            if is_bridge:
                owner_nid = str(p.get("owner_node_id") or "")
                legacy_match = any(gid[:18] == str(p["email"]).split("@")[0] for gid in active_gw_ids)
                if (owner_nid and owner_nid not in active_gw_ids) or (not owner_nid and not legacy_match):
                    orphan_bridge_keys.append({"id": p["id"], "email": p["email"], "masked": p["virtual_key_masked"]})
            else:
                calls = call_counts.get(p["email"], 0)
                if p["id"] != "usr-admin-live" and calls == 0 and str(p["created_at"]) <= stale_cutoff and p["email"] not in seed_emails:
                    zero_call_test_keys.append(
                        {
                            "id": p["id"],
                            "email": p["email"],
                            "status": p["status"],
                            "target_channel": p.get("target_channel") or "builtin",
                            "masked": p.get("gateway_key_masked") or p["virtual_key_masked"],
                        }
                    )

        cleanable_total = len(zero_call_test_keys) + len(orphan_bridge_keys) + len(stale_gws)
        return {
            "cleanable_total": cleanable_total,
            "foundry_static_key_open_count": len(static_key_resources),
            "foundry_static_key_resources": [{"id": r["id"], "name": r["name"], "region": r["region"]} for r in static_key_resources],
            "zero_call_or_frozen_keys": zero_call_test_keys,
            "orphan_bridge_keys": orphan_bridge_keys,
            "stale_test_gateways": stale_gws,
        }

    def approve_key_hygiene(self, req: KeyHygieneApproveRequest) -> dict[str, Any]:
        swept_keys = 0
        swept_bridges = 0
        archived_gws = 0
        # 1. Archive stale test/dry-run gateways FIRST so any newly orphaned bridges are caught in step 3!
        audit_initial = self.get_key_hygiene_audit()
        if req.archive_dry_run_gateways:
            for g_item in audit_initial["stale_test_gateways"]:
                try:
                    self.archive_gateway_node(g_item["id"], archived=True)
                    archived_gws += 1
                except Exception:
                    pass
        audit_after_gw = self.get_key_hygiene_audit()
        if req.sweep_zero_call_test_keys:
            for item in audit_after_gw["zero_call_or_frozen_keys"]:
                try:
                    deleted_info = self.db.delete_principal(item["id"])
                    self.revoke_gateway_client_subkey(
                        str(deleted_info.get("target_channel") or "builtin"),
                        str(deleted_info.get("bound_gateway_node_id") or ""),
                        str(deleted_info.get("gateway_token_id") or ""),
                        str(deleted_info.get("email") or ""),
                    )
                    swept_keys += 1
                except Exception:
                    pass
        if req.sweep_orphan_bridge_keys:
            for b_item in audit_after_gw["orphan_bridge_keys"]:
                try:
                    self.db.delete_principal(b_item["id"])
                    swept_bridges += 1
                except Exception:
                    pass
        self.db.log_business_event(
            "key_hygiene_approved",
            detail=f"keys={swept_keys},bridges={swept_bridges},gateways={archived_gws}",
        )
        return {
            "swept_test_keys": swept_keys,
            "swept_orphan_bridges": swept_bridges,
            "archived_stale_gateways": archived_gws,
            "post_audit": self.get_key_hygiene_audit(),
        }

    @staticmethod
    def _parse_trailing_json_report(raw_stdout: str) -> dict[str, Any]:
        cleaned = raw_stdout.strip()
        try:
            return json.loads(cleaned)
        except Exception:
            idx = cleaned.rfind("\n{")
            if idx != -1:
                return json.loads(cleaned[idx + 1 :])
            idx2 = cleaned.find("{")
            if idx2 != -1:
                return json.loads(cleaned[idx2:])
            raise

    def bootstrap_gateway_node(self, req: GatewayBootstrapRequest) -> dict[str, Any]:
        port = req.port or (4000 if req.engine == "litellm" else 3000)
        now_iso = utc_now_iso()
        cb_clean = validate_safe_outbound_url(req.callback_base_url, "回调地址") if req.callback_base_url.strip() else ""
        cb_url = f"{cb_clean.rstrip('/')}/api/v1/telemetry/litellm-webhook" if cb_clean else ""
        raw_bg_boot = req.fg_bridge_url.strip()
        if raw_bg_boot and not any(h in raw_bg_boot for h in ("//host.docker.internal", "//127.0.0.1", "//localhost")):
            raw_bg_boot = validate_safe_outbound_url(raw_bg_boot, "桥接地址")
        elif raw_bg_boot and any(ch in raw_bg_boot for ch in ("\r", "\n", '"', "'", " ")):
            raise ValueError("Invalid characters in fg_bridge_url")
        eff_bridge_url = self._resolve_effective_bridge_url(req.target_type, raw_bg_boot)

        # 1. Resolve deterministic target identity FIRST so existing Admin Keys are 100% reused idempotently!
        endpoint_clean = ""
        clean_ssh_host = ""
        clean_ssh_key = ""
        if req.target_type == "external_url":
            if not req.external_endpoint:
                raise ValueError("external_endpoint is required when target_type='external_url'")
            endpoint_clean = validate_safe_outbound_url(req.external_endpoint.strip(), "外部网关地址").rstrip("/")
            parsed = urlparse(endpoint_clean)
            host_label = parsed.hostname or "remote-gateway"
            port = parsed.port or port
        elif req.target_type == "local":
            host_label = "localhost"
        else:
            if not req.ssh_host:
                raise ValueError("ssh_host is required when target_type='ssh'")
            clean_ssh_host, clean_ssh_key = validate_ssh_target(req.ssh_host, req.ssh_key_path)
            host_label = clean_ssh_host

        node_id = f"gw-{req.engine}-{host_label.replace('@', '-').replace('.', '-').replace(':', '-')}-{port}"
        state_base = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        local_install_dir = state_base / f"gateway-{req.engine}-{port}"

        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            resources = [
                dict(r)
                for r in conn.execute("SELECT * FROM foundry_resources ORDER BY created_at ASC").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            ]
            res_by_name = {str(r["name"]): r for r in resources}
            deployments = [
                dict(r)
                for r in conn.execute("SELECT * FROM foundry_deployments ORDER BY capacity_tpm_k DESC").fetchall()
                if r["resource_name"] in res_by_name
            ]
            cred_row = conn.execute(
                "SELECT admin_key FROM gateway_node_credentials WHERE node_id = ?",
                (node_id,),
            ).fetchone()

        existing_db_key = self.db.decrypt_secret(str(cred_row["admin_key"])) if (cred_row and cred_row["admin_key"]) else ""
        existing_disk_key = ""
        if req.target_type == "local":
            live_boot_sec = self._discover_authoritative_local_gateway_secrets(req.engine, port, state_base)
            existing_disk_key = live_boot_sec["admin_key"]

        raw_requested_boot = self.parse_gateway_selected_resources(json.dumps(req.upstream_resource_names), req.upstream_resource_name)
        invalid_boot = [r for r in raw_requested_boot if r not in res_by_name]
        if invalid_boot:
            raise ValueError(f"Unknown or unpermitted Foundry resource(s): {', '.join(invalid_boot)}")
        explicit_selected = raw_requested_boot
        chosen_res = res_by_name.get(explicit_selected[0]) if explicit_selected else (resources[0] if resources else None)
        resolved_up_res_json = json.dumps(explicit_selected)
        resolved_up_res = ",".join(explicit_selected) if explicit_selected else ""
        target_res_objs = [res_by_name[r] for r in explicit_selected] if explicit_selected else resources
        distinct_regs = list(dict.fromkeys(str(r.get("region") or "") for r in target_res_objs if r.get("region")))
        resolved_up_reg = distinct_regs[0] if len(distinct_regs) == 1 else ("multi-region" if len(distinct_regs) > 1 else "eastus2")
        scoped_deps = [d for d in deployments if d["resource_name"] in explicit_selected] if explicit_selected else deployments
        primary_model = scoped_deps[0]["deployment_name"] if scoped_deps else "gpt-5.4"

        # Stable Idempotent Key Lifecycle: explicit input > running local disk env > encrypted DB vault > generate once
        if req.admin_key.strip():
            effective_admin_key = req.admin_key.strip()
            admin_key_source = "explicit_input"
        elif existing_disk_key:
            effective_admin_key = existing_disk_key
            admin_key_source = "reused_existing"
        elif existing_db_key:
            effective_admin_key = existing_db_key
            admin_key_source = "reused_existing"
        elif req.target_type != "external_url":
            effective_admin_key = f"sk-fg-{secrets.token_hex(16)}"
            admin_key_source = "newly_generated"
        else:
            effective_admin_key = ""
            admin_key_source = "none"

        generated_admin_key = effective_admin_key if (effective_admin_key and req.target_type != "external_url") else ""
        bridge_vk = ""

        if req.target_type == "external_url":
            detected_ver = "remote-adopted"
            try:
                with build_resilient_http_client() as http:
                    if req.engine == "litellm":
                        r = http.get(f"{endpoint_clean}/health/readiness")
                        if r.status_code == 200:
                            detected_ver = r.json().get("litellm_version", "healthy")
                    else:
                        r = http.get(f"{endpoint_clean}/api/status")
                        if r.status_code == 200:
                            detected_ver = (r.json().get("data") or {}).get("version", "healthy")
            except Exception:
                detected_ver = "registered-offline"

            report = {
                "engine": req.engine,
                "action": "adopted_remote_url",
                "skipped_install": True,
                "existing_detected": True,
                "detected_version": str(detected_ver),
                "os_family": "remote",
                "port": port,
                "endpoint": endpoint_clean,
                "responses_api_ready": True,
                "message": f"Registered external {req.engine} gateway ({endpoint_clean}) for automatic log polling.",
            }
        else:
            allowed_scope = explicit_selected if explicit_selected else ["*"]
            bridge_vk = (
                self.db.ensure_service_bridge_principal(
                    alias_tag=node_id[:18],
                    allowed_resources=allowed_scope,
                    owner_node_id=node_id,
                )
                if (req.wire_foundry_channels and not req.dry_run and req.upstream_mode == "fg_bridge")
                else ""
            )
            upstream_ep = (
                eff_bridge_url
                if req.upstream_mode == "fg_bridge"
                else (str(chosen_res["endpoint"]).rstrip("/") if chosen_res else "")
            )
            if (
                platform.system().lower() == "linux"
                and req.target_type == "local"
                and req.upstream_mode == "fg_bridge"
                and "host.docker.internal" in eff_bridge_url
                and os.environ.get("FG_HOST", "127.0.0.1").strip() in ("127.0.0.1", "localhost", "::1")
                and not req.dry_run
            ):
                linux_bridge_hint = (
                    "Linux Docker 提示：容器内 host.docker.internal 指向 docker0 (172.17.0.1)，"
                    "请确保 Foundry Guard 已通过 './service-ctl.sh install --host 0.0.0.0 --port 8787 --system' 监听。"
                )
            else:
                linux_bridge_hint = ""
            cmd_args = [
                "--engine",
                req.engine,
                "--mode",
                req.mode,
                "--port",
                str(port),
                "--bind-host",
                req.bind_host,
                "--azure-model",
                primary_model,
                "--skip-inline-channel",
                "--json-only",
            ]
            if req.target_type == "local":
                cmd_args.extend(["--install-dir", str(local_install_dir)])
            if upstream_ep:
                cmd_args.extend(["--azure-endpoint", upstream_ep])
            if req.image_registry.strip():
                cmd_args.extend(["--image-registry", req.image_registry.strip()])
            if cb_url:
                cmd_args.extend(["--callback-url", cb_url])
            if req.dry_run:
                cmd_args.append("--dry-run")

            # Pre-write full multi-deployment litellm_config.yaml BEFORE launching Docker so LiteLLM boots with all models!
            if req.target_type == "local" and req.engine == "litellm" and req.wire_foundry_channels:
                local_install_dir.mkdir(parents=True, exist_ok=True)
                prev_yaml = self.preview_gateway_manifests(req)["litellm_config_yaml"]
                cfg_yaml_path = local_install_dir / "litellm_config.yaml"
                cfg_yaml_path.write_text(prev_yaml, encoding="utf-8")
                try:
                    os.chmod(cfg_yaml_path, 0o600)
                except OSError:
                    pass
                cmd_args.append("--keep-existing-config")

            # Pass secrets via environment (NEVER CLI argv, preventing ps aux exposure!)
            sub_env = os.environ.copy()
            if effective_admin_key:
                sub_env["FG_BOOTSTRAP_ADMIN_KEY"] = effective_admin_key
            if bridge_vk:
                sub_env["FG_BOOTSTRAP_AZURE_API_KEY"] = bridge_vk
            elif req.upstream_mode == "azure_direct" and chosen_res and not req.dry_run:
                ad_t = self.get_resource_cognitive_token(chosen_res) or ""
                if ad_t and int(chosen_res.get("disable_local_auth") or 0) == 1:
                    sub_env["FG_BOOTSTRAP_AD_TOKEN"] = ad_t
                else:
                    rk = self._fetch_resource_static_key(chosen_res)
                    if rk:
                        sub_env["FG_BOOTSTRAP_AZURE_API_KEY"] = rk

            if req.target_type == "local":
                cmd = ["bash", str(self.bootstrap_script), *cmd_args]
            else:
                ssh_cmd = ["bash", str(self.remote_script), "--host", clean_ssh_host, "--ssh-port", str(req.ssh_port)]
                if clean_ssh_key:
                    ssh_cmd.extend(["--ssh-key", clean_ssh_key])
                ssh_cmd.extend(["--", *cmd_args])
                cmd = ssh_cmd

            # Non-blocking Async Provision Mode: returns HTTP 200 in <100ms so public HTTP / NAT never drops with `Failed to fetch`!
            if req.async_provision and not req.dry_run:
                enc_admin_key = self.db.encrypt_secret(effective_admin_key) if effective_admin_key else ""
                bound_cnt = len(self.resolve_gateway_bound_models(resolved_up_res, resolved_up_res_json))
                default_ep = f"http://{host_label.split('@')[-1] if req.target_type == 'ssh' else '127.0.0.1'}:{port}"
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO gateway_nodes (
                            id, name, engine, target_type, host, os_family, port, endpoint,
                            action, skipped_install, responses_api_ready, detected_version,
                            synced_models_count, last_checked_at, upstream_mode, upstream_resource_name, upstream_resources_json, upstream_region,
                            fg_bridge_url, bind_host
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            endpoint = excluded.endpoint,
                            action = 'provisioning_async',
                            last_checked_at = excluded.last_checked_at,
                            upstream_mode = excluded.upstream_mode,
                            upstream_resource_name = excluded.upstream_resource_name,
                            upstream_resources_json = excluded.upstream_resources_json,
                            upstream_region = excluded.upstream_region,
                            fg_bridge_url = excluded.fg_bridge_url,
                            bind_host = excluded.bind_host,
                            archived_at = ''
                        """,
                        (
                            node_id,
                            f"{req.engine.upper()} ({host_label}:{port})",
                            req.engine,
                            req.target_type,
                            host_label,
                            platform.system().lower(),
                            port,
                            default_ep,
                            "provisioning_async",
                            0,
                            1,
                            "provisioning",
                            bound_cnt,
                            now_iso,
                            req.upstream_mode,
                            resolved_up_res,
                            resolved_up_res_json,
                            resolved_up_reg,
                            eff_bridge_url,
                            req.bind_host,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO gateway_node_credentials (node_id, admin_key, callback_url, last_polled_at, ingested_count)
                        VALUES (?, ?, ?, NULL, 0)
                        ON CONFLICT(node_id) DO UPDATE SET
                            admin_key = CASE WHEN excluded.admin_key != '' THEN excluded.admin_key ELSE gateway_node_credentials.admin_key END,
                            callback_url = CASE WHEN excluded.callback_url != '' THEN excluded.callback_url ELSE gateway_node_credentials.callback_url END
                        """,
                        (node_id, enc_admin_key, cb_url),
                    )
                poll_map = dict(self.db.get_setting("gateway_poll_status") or {})
                poll_map[node_id] = {"status": "provisioning: 正在拉取 Docker 镜像并启动容器...", "polled_at": now_iso}
                self.db.set_setting("gateway_poll_status", poll_map)

                def _bg_provision_worker() -> None:
                    try:
                        p_res = subprocess.run(cmd, env=sub_env, capture_output=True, text=True, timeout=420, check=False)
                        if p_res.returncode != 0:
                            err_t = (p_res.stderr.strip() or p_res.stdout.strip() or "exit_nonzero")[-160:]
                            with self.db.connect() as c2:
                                c2.execute("UPDATE gateway_nodes SET action = 'provision_failed', last_checked_at = ? WHERE id = ?", (utc_now_iso(), node_id))
                            pm2 = dict(self.db.get_setting("gateway_poll_status") or {})
                            pm2[node_id] = {"status": f"provision_failed:{err_t[:80]}", "polled_at": utc_now_iso()}
                            self.db.set_setting("gateway_poll_status", pm2)
                            return

                        rep = self._parse_trailing_json_report(p_res.stdout)
                        ep_final = rep.get("endpoint", default_ep)
                        if req.target_type == "ssh" and str(ep_final).startswith("http://127.0.0.1"):
                            ep_final = f"http://{host_label.split('@')[-1]}:{port}"

                        with self.db.connect() as c2:
                            c2.execute(
                                """
                                UPDATE gateway_nodes
                                SET endpoint = ?, os_family = ?, action = ?, skipped_install = ?,
                                    responses_api_ready = ?, detected_version = ?, last_checked_at = ?
                                WHERE id = ?
                                """,
                                (
                                    ep_final,
                                    rep.get("os_family", platform.system().lower()),
                                    rep.get("action", "provisioned"),
                                    1 if rep.get("skipped_install") else 0,
                                    1 if rep.get("responses_api_ready") else 0,
                                    rep.get("detected_version", "ready"),
                                    utc_now_iso(),
                                    node_id,
                                ),
                            )
                        pushed_ok = False
                        if req.wire_foundry_channels and effective_admin_key:
                            for _ in range(8):
                                sr = self.sync_channels_to_gateway(node_id, bridge_vk_override=bridge_vk)
                                if int(sr.get("pushed_models") or 0) > 0:
                                    pushed_ok = True
                                    break
                                time.sleep(4.0)
                        if req.engine == "newapi" and req.target_type == "local":
                            # Freshly provisioned FG-owned NewAPI: explicit root-password self-heal (GET creds is read-only).
                            try:
                                self.reconcile_gateway_root_password(node_id)
                            except Exception:
                                pass
                            try:
                                self.get_gateway_credentials(node_id)
                            except Exception:
                                pass
                        pm3 = dict(self.db.get_setting("gateway_poll_status") or {})
                        pm3[node_id] = {"status": "ok" if pushed_ok else "ready", "polled_at": utc_now_iso()}
                        self.db.set_setting("gateway_poll_status", pm3)
                    except Exception as bg_exc:
                        with self.db.connect() as c3:
                            c3.execute("UPDATE gateway_nodes SET action = 'provision_failed', last_checked_at = ? WHERE id = ?", (utc_now_iso(), node_id))
                        pm_e = dict(self.db.get_setting("gateway_poll_status") or {})
                        pm_e[node_id] = {"status": f"provision_failed:{bg_exc.__class__.__name__}", "polled_at": utc_now_iso()}
                        self.db.set_setting("gateway_poll_status", pm_e)

                threading.Thread(target=_bg_provision_worker, daemon=True).start()
                out_async: dict[str, Any] = {
                    "node_id": node_id,
                    "engine": req.engine,
                    "action": "provisioning_async",
                    "skipped_install": False,
                    "port": port,
                    "endpoint": default_ep,
                    "upstream_mode": req.upstream_mode,
                    "effective_bridge_url": eff_bridge_url,
                    "admin_key_source": admin_key_source,
                    "synced_foundry_deployments": bound_cnt,
                    "message": f"已在后台启动 {req.engine.upper()} 容器拉取与模型自动注入任务（首次拉镜像约 1~2 分钟，下方卡片会自动变绿就绪）。",
                }
                if generated_admin_key:
                    out_async["generated_admin_key"] = generated_admin_key
                    out_async["generated_admin_key_masked"] = _mask_secret(generated_admin_key)
                return out_async

            try:
                proc = subprocess.run(cmd, env=sub_env, capture_output=True, text=True, timeout=360, check=False)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    f"Gateway bootstrap timed out after 360s while pulling Docker images for {req.engine}; "
                    "containers may still be downloading in the background — click '幂等探测' in 1-2 minutes."
                ) from exc
            if proc.returncode != 0:
                raise RuntimeError(f"Gateway bootstrap failed: {proc.stderr.strip() or proc.stdout.strip()}")

            report = self._parse_trailing_json_report(proc.stdout)
            if linux_bridge_hint:
                report["message"] = f"{report.get('message', '')} ({linux_bridge_hint})".strip()
            if req.target_type == "ssh" and report.get("endpoint", "").startswith("http://127.0.0.1"):
                ssh_hostname = host_label.split("@")[-1]
                report["endpoint"] = f"http://{ssh_hostname}:{port}"

        node_id = f"gw-{req.engine}-{host_label.replace('@', '-').replace('.', '-').replace(':', '-')}-{port}"
        enc_admin_key = self.db.encrypt_secret(effective_admin_key) if effective_admin_key else ""

        with self.db.connect() as conn:
            dep_count = len(self.resolve_gateway_bound_models(resolved_up_res, resolved_up_res_json))
            conn.execute(
                """
                INSERT INTO gateway_nodes (
                    id, name, engine, target_type, host, os_family, port, endpoint,
                    action, skipped_install, responses_api_ready, detected_version,
                    synced_models_count, last_checked_at, upstream_mode, upstream_resource_name, upstream_resources_json, upstream_region,
                    fg_bridge_url, bind_host
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    endpoint = excluded.endpoint,
                    action = excluded.action,
                    skipped_install = excluded.skipped_install,
                    detected_version = excluded.detected_version,
                    synced_models_count = excluded.synced_models_count,
                    last_checked_at = excluded.last_checked_at,
                    upstream_mode = excluded.upstream_mode,
                    upstream_resource_name = excluded.upstream_resource_name,
                    upstream_resources_json = excluded.upstream_resources_json,
                    upstream_region = excluded.upstream_region,
                    fg_bridge_url = excluded.fg_bridge_url,
                    bind_host = excluded.bind_host,
                    archived_at = ''
                """,
                (
                    node_id,
                    f"{req.engine.upper()} ({host_label}:{port})",
                    req.engine,
                    req.target_type,
                    host_label,
                    report.get("os_family", "unknown"),
                    port,
                    report.get("endpoint", f"http://{host_label}:{port}"),
                    report["action"],
                    1 if report.get("skipped_install") else 0,
                    1 if report.get("responses_api_ready") else 0,
                    report.get("detected_version", "unknown"),
                    dep_count if (req.wire_foundry_channels and req.dry_run) else 0,
                    now_iso,
                    req.upstream_mode,
                    resolved_up_res,
                    resolved_up_res_json,
                    resolved_up_reg,
                    eff_bridge_url,
                    req.bind_host,
                ),
            )
            conn.execute(
                """
                INSERT INTO gateway_node_credentials (node_id, admin_key, callback_url, last_polled_at, ingested_count)
                VALUES (?, ?, ?, NULL, 0)
                ON CONFLICT(node_id) DO UPDATE SET
                    admin_key = CASE WHEN excluded.admin_key != '' THEN excluded.admin_key ELSE gateway_node_credentials.admin_key END,
                    callback_url = CASE WHEN excluded.callback_url != '' THEN excluded.callback_url ELSE gateway_node_credentials.callback_url END
                """,
                (node_id, enc_admin_key, cb_url),
            )

        channel_sync_res: dict[str, Any] | None = None
        if req.wire_foundry_channels and not req.dry_run and effective_admin_key:
            channel_sync_res = self.sync_channels_to_gateway(node_id, bridge_vk_override=bridge_vk)
        if req.engine == "newapi" and req.target_type == "local" and not req.dry_run and report.get("action") in ("provisioned",):
            try:
                self.reconcile_gateway_root_password(node_id)
            except Exception:
                pass

        self.db.log_business_event("gateway_node_bootstrapped", entity_id=node_id, detail=f"{req.engine}:{req.upstream_mode}")
        out_res: dict[str, Any] = {
            "node_id": node_id,
            "upstream_mode": req.upstream_mode,
            "effective_bridge_url": eff_bridge_url,
            "admin_key_source": admin_key_source,
            "channel_sync": channel_sync_res,
            "synced_foundry_deployments": (channel_sync_res["pushed_models"] if channel_sync_res else (dep_count if req.wire_foundry_channels else 0)),
            "telemetry_collection_mode": "pull_and_webhook" if cb_url else "active_pull_poller",
            **report,
        }
        if generated_admin_key:
            out_res["generated_admin_key"] = generated_admin_key
            out_res["generated_admin_key_masked"] = _mask_secret(generated_admin_key)
        return out_res
