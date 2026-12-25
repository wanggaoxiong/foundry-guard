from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import difflib
import hmac
import importlib.util
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .ai_sentinel import PlatformAISentinelEngine
from .alerts_and_guardrails import AlertAndGuardrailEngine
from .appliance_delivery import CustomerApplianceDeliveryEngine
from .az_cli_manager import AzCliManager
from .benchmark_and_arena import BenchmarkAndFinOpsEngine
from .cf_access import access_configured, access_email_matches
from .crypto_and_redaction import mask_webhook_url, redact_sensitive_text
from .database import Database, hash_virtual_key, utc_now_iso
from .deployment_truth import DeploymentTruthEngine
from .finops_reconciliation import build_finops_reconciliation
from .github_copilot_governance import GitHubCopilotGovernanceEngine
from .harness_and_onboarding import POLICY_TEMPLATES, EcosystemHarnessAndOnboardingEngine
from .ledger_and_topology import UnifiedLedgerAndTopologyEngine
from .local_radar_and_vault import LocalRadarAndConfigVault
from .multi_account_and_consent import MultiAccountAndConsentEngine
from .omni_collectors import OmniTelemetryCollector
from .pricing_and_telemetry import TelemetryEngine
from .proxy_and_ratelimit import GovernedInferenceProxy
from .schemas import (
    AlertRetentionPolicyUpdate,
    AlertRuleUpdateRequest,
    ApplianceKitLeaseRequest,
    AuthLoginRequest,
    AzCliInstallRequest,
    BenchmarkRunRequest,
    BlueprintExecuteRequest,
    BurstGrantCreateRequest,
    BurstGrantDecisionRequest,
    CloudAccountCreateRequest,
    CloudAccountPatchRequest,
    CodexFleetConfigUpdate,
    ConnectionSettingsUpdate,
    ConsentPolicyUpdateRequest,
    CopilotRemoteSyncRequest,
    CostSimulationRequest,
    DeploymentActionRequest,
    DeploymentCreateRequest,
    DeploymentScaleRequest,
    DeviceCommandAckRequest,
    DeviceCommandCreateRequest,
    DeviceHeartbeatRequest,
    GatewayBootstrapRequest,
    GatewayDomainConfigRequest,
    GatewayRootPasswordReconcileRequest,
    GatewayRotateKeysRequest,
    GatewayTestInferenceRequest,
    GatewayUpstreamResourcesUpdateRequest,
    GitHubCopilotConfigUpdate,
    GovernanceStageUpdateRequest,
    HarnessInstallPlanRequest,
    HarnessSyncConfigRequest,
    KeyHygieneApproveRequest,
    LocalHardenRequest,
    LocalScanRequest,
    MeBootstrapRegenRequest,
    MeClientPostureUploadRequest,
    MeLoginRequest,
    MeSecurityCheckupRequest,
    NotificationChannelConfig,
    OnboardingAckRequest,
    OnboardingLeaseRequest,
    OnboardingLinkCreateRequest,
    OnboardingRedeemRequest,
    PricingUpsertRequest,
    PrincipalCreateRequest,
    PrincipalOffboardRequest,
    PrincipalPatchRequest,
    PrincipalRotateKeyRequest,
    ResourceAuthMigrationRequest,
    ResourceConnectivityProbeRequest,
    SecurityModeUpdateRequest,
    SentinelAnalyzeRequest,
    SentinelCountermeasureRequest,
    SentinelPolicyUpdateRequest,
    SentinelSimulateAttackRequest,
    TeamQuotaUpsertRequest,
    TelemetryBusinessEventRequest,
    TelemetryIngestRequest,
    VaultRollbackRequest,
    VoiceCommandRequest,
)
from .security_and_azure import AzureFoundryControlEngine
from .voice_copilot import FoundryVoiceCopilot


@dataclass
class WorkspaceBundle:
    db: Database
    telemetry: TelemetryEngine
    multi_acct: MultiAccountAndConsentEngine
    azure_ctl: AzureFoundryControlEngine
    alerts: AlertAndGuardrailEngine
    voice: FoundryVoiceCopilot
    proxy: GovernedInferenceProxy
    benchmark: BenchmarkAndFinOpsEngine
    collector: OmniTelemetryCollector
    gh_copilot: GitHubCopilotGovernanceEngine
    ledger_hub: UnifiedLedgerAndTopologyEngine
    ecosystem: EcosystemHarnessAndOnboardingEngine
    sentinel: PlatformAISentinelEngine
    deploy_truth: DeploymentTruthEngine
    appliance: CustomerApplianceDeliveryEngine


def _build_bundle(db: Database, az_mgr: AzCliManager, local_vault: LocalRadarAndConfigVault, state_dir: Path) -> WorkspaceBundle:
    telemetry = TelemetryEngine(db)
    multi_acct = MultiAccountAndConsentEngine(db=db, az_manager=az_mgr, state_dir=state_dir)
    azure_ctl = AzureFoundryControlEngine(db, az_manager=az_mgr, multi_acct=multi_acct)
    alerts = AlertAndGuardrailEngine(db, azure_ctl)
    voice = FoundryVoiceCopilot(db, azure_ctl, telemetry, alerts)
    sentinel = PlatformAISentinelEngine(db, telemetry)
    ecosystem = EcosystemHarnessAndOnboardingEngine(db, azure_ctl, telemetry, local_vault)
    deploy_truth = DeploymentTruthEngine(db=db, state_dir=state_dir)
    appliance = CustomerApplianceDeliveryEngine(db=db, deploy_truth=deploy_truth, state_dir=state_dir)
    proxy = GovernedInferenceProxy(
        db,
        telemetry,
        alerts,
        token_provider=azure_ctl.get_cognitive_bearer_token,
        azure_ctl=azure_ctl,
        sentinel=sentinel,
    )
    benchmark = BenchmarkAndFinOpsEngine(db, telemetry, local_vault, token_provider=azure_ctl.get_cognitive_bearer_token)
    collector = OmniTelemetryCollector(db, azure_ctl, telemetry, alerts)
    gh_copilot = GitHubCopilotGovernanceEngine(db, azure_ctl)
    ledger_hub = UnifiedLedgerAndTopologyEngine(db, telemetry, azure_ctl, gh_copilot)
    return WorkspaceBundle(
        db=db,
        telemetry=telemetry,
        multi_acct=multi_acct,
        azure_ctl=azure_ctl,
        alerts=alerts,
        voice=voice,
        proxy=proxy,
        benchmark=benchmark,
        collector=collector,
        gh_copilot=gh_copilot,
        ledger_hub=ledger_hub,
        ecosystem=ecosystem,
        sentinel=sentinel,
        deploy_truth=deploy_truth,
        appliance=appliance,
    )


def create_app(db_path: str | None = None) -> FastAPI:
    is_twin = os.environ.get("FG_AZURE_MODE", "auto") == "twin"
    base_db_str = db_path or os.environ.get("FG_DB_PATH", str(Path.cwd() / ".foundry-guard-data" / "foundry_guard_live.db"))
    state_dir = Path(base_db_str).resolve().parent if base_db_str != ":memory:" else (Path.cwd() / ".foundry-guard-data")
    state_dir.mkdir(parents=True, exist_ok=True)

    az_mgr = AzCliManager(state_dir=state_dir)
    local_vault = LocalRadarAndConfigVault(vault_root=state_dir / "config-vault")

    if is_twin or base_db_str == ":memory:":
        single_db = Database(db_path=base_db_str, seed_demo=True)
        live_bundle = _build_bundle(single_db, az_mgr, local_vault, state_dir)
        demo_bundle = live_bundle
        active_mode = {"mode": "demo_sandbox"}
    else:
        live_path = str(state_dir / "foundry_guard_live.db")
        demo_path = str(state_dir / "foundry_guard_demo.db")
        live_bundle = _build_bundle(Database(db_path=live_path, seed_demo=False), az_mgr, local_vault, state_dir)
        demo_bundle = _build_bundle(Database(db_path=demo_path, seed_demo=True), az_mgr, local_vault, state_dir)
        if os.environ.get("IGNORE_RUNTIME_SETTINGS") == "1":
            active_mode = {"mode": "azure_live"}
        else:
            saved_cfg = live_bundle.db.get_setting("connection_settings")
            initial_mode = saved_cfg.get("workspace_mode", "azure_live")
            active_mode = {"mode": initial_mode}

    def ctx() -> WorkspaceBundle:
        return demo_bundle if active_mode["mode"] == "demo_sandbox" else live_bundle

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        live_bundle.collector.start_background_loop(interval_seconds=120)
        try:
            yield
        finally:
            live_bundle.collector.stop_background_loop()
            await live_bundle.proxy.aclose()
            if demo_bundle is not live_bundle:
                await demo_bundle.proxy.aclose()
            live_bundle.db.checkpoint_and_optimize()
            if demo_bundle is not live_bundle:
                demo_bundle.db.checkpoint_and_optimize()

    app = FastAPI(
        title="Foundry Guard Control & Governance API",
        version=__version__,
        description="Production Security Governance, 3-Path Omni Telemetry, Local Config Vault, Voice Copilot & Gateway Bootstrapper for Azure Foundry",
        lifespan=lifespan,
    )
    app.state.live_bundle = live_bundle
    app.state.demo_bundle = demo_bundle

    default_cors = "http://127.0.0.1:8787,http://localhost:8787,http://127.0.0.1:18787,http://localhost:18787,http://127.0.0.1:5173,http://localhost:5173"
    origins = [o.strip() for o in os.environ.get("FG_CORS_ORIGINS", default_cors).split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Fail-Closed Console Auth: automatically enabled on any non-loopback bind unless explicitly overridden
    bind_host = os.environ.get("FG_HOST", "127.0.0.1").strip()
    is_non_loopback = bind_host not in ("127.0.0.1", "localhost", "::1") and os.environ.get("FG_ALLOW_UNAUTH_LAN", "false").lower() != "true"
    require_console_auth = os.environ.get("FG_REQUIRE_CONSOLE_AUTH", "false").lower() == "true" or is_non_loopback
    admin_passcode = (os.environ.get("FG_ADMIN_PASSCODE") or os.environ.get("FG_ADMIN_TOKEN") or "").strip()
    webhook_secret = os.environ.get("FG_WEBHOOK_SECRET", "").strip()
    if require_console_auth and not admin_passcode and os.environ.get("FG_AUTO_INIT_PASSCODE", "false").lower() == "true":
        auto_env_file = Path(live_bundle.db.db_path).resolve().parent / "foundry-guard.env"
        if auto_env_file.is_file():
            for line in auto_env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("FG_ADMIN_PASSCODE="):
                    admin_passcode = line.split("=", 1)[1].strip()
                elif line.startswith("FG_WEBHOOK_SECRET=") and not webhook_secret:
                    webhook_secret = line.split("=", 1)[1].strip()
        if not admin_passcode:
            admin_passcode = f"fgadm-{secrets.token_hex(12)}"
            webhook_secret = webhook_secret or f"fgwh-{secrets.token_hex(12)}"
            try:
                auto_env_file.write_text(
                    f"FG_ADMIN_PASSCODE={admin_passcode}\nFG_WEBHOOK_SECRET={webhook_secret}\n",
                    encoding="utf-8",
                )
                os.chmod(auto_env_file, 0o600)
                print(f"[foundry-guard] Auto-initialized FG_ADMIN_PASSCODE={admin_passcode} in {auto_env_file}", flush=True)
            except OSError:
                pass
    git_sha = os.environ.get("FG_GIT_SHA", "")[:12]

    login_failures: dict[str, list[float]] = {}
    login_lock = threading.Lock()

    @app.middleware("http")
    async def console_auth_and_trace_middleware(request: Request, call_next: Any) -> Any:
        t0 = time.perf_counter()
        trace_id = request.headers.get("X-Trace-Id") or f"tr-{secrets.token_hex(5)}"
        path = request.url.path

        if path == "/api/v1/telemetry/litellm-webhook":
            enforce_wh = bool(webhook_secret) or (is_non_loopback and os.environ.get("FG_ALLOW_UNAUTH_WEBHOOK", "false").lower() != "true")
            if enforce_wh:
                provided_wh = request.headers.get("X-Webhook-Secret", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
                if not webhook_secret or not hmac.compare_digest(provided_wh, webhook_secret):
                    return JSONResponse(status_code=401, content={"detail": "Valid X-Webhook-Secret required"})
            resp = await call_next(request)
            resp.headers["X-Trace-Id"] = trace_id
            return resp

        is_employee_or_canary_api = (
            path
            in (
                "/api/v1/discovery/manifest",
                "/api/v1/onboarding/verify",
                "/api/v1/onboarding/redeem",
                "/api/v1/onboarding/bootstrap.sh",
                "/api/v1/onboarding/bootstrap.ps1",
                "/api/v1/onboarding/lease",
                "/api/v1/onboarding/ack",
                "/api/v1/public/appliance-install.sh",
                "/api/v1/public/appliance-kit.tar.gz",
                "/api/v1/public/github-copilot-sync.sh",
                "/api/v1/public/github-copilot-sync.ps1",
                "/api/v1/public/github-copilot-sync",
                "/api/v1/debug/secrets",
            )
            or path.startswith("/api/v1/me/")
        )
        if require_console_auth and path.startswith("/api/v1/") and not path.startswith(("/api/v1/health", "/api/v1/auth/")) and not is_employee_or_canary_api:
            tok = request.headers.get("X-FG-Session", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
            if not tok:
                return JSONResponse(status_code=401, content={"detail": "Console authentication required", "code": "auth_required"})
            tok_hash = hash_virtual_key(tok)
            now_iso = utc_now_iso()
            # Always query shared auth_sessions in live_bundle.db so switching Live <-> Demo never invalidates sessions!
            with live_bundle.db.connect() as conn:
                sess = conn.execute(
                    "SELECT email, role, expires_at FROM auth_sessions WHERE token_hash = ?",
                    (tok_hash,),
                ).fetchone()
            if not sess or str(sess["expires_at"] or "") <= now_iso:
                return JSONResponse(status_code=401, content={"detail": "Invalid or expired console session", "code": "session_expired"})
            is_sensitive_get = (
                (path == "/api/v1/codex/profile" and request.query_params.get("preview_only", "false").lower() != "true")
                or (path.startswith("/api/v1/gateways/") and path.endswith("/credentials"))
                or (path.startswith("/api/v1/principals/") and path.endswith("/copy-key"))
                or path.startswith("/api/v1/admin/me-preview/")
                or path
                in (
                    "/api/v1/security/key-hygiene",
                    "/api/v1/onboarding/links",
                    "/api/v1/jml/roster",
                    "/api/v1/sentinel/overview",
                    "/api/v1/system/appliance-kit-meta",
                    "/api/v1/system/appliance-kit.tar.gz",
                )
            )
            if (request.method in ("POST", "PUT", "PATCH", "DELETE") or is_sensitive_get) and sess["role"] != "admin":
                return JSONResponse(status_code=403, content={"detail": "Admin role required for mutating or credential-export operations", "code": "forbidden_role"})

        resp = await call_next(request)
        resp.headers["X-Trace-Id"] = trace_id
        if path.startswith("/api/v1/") and request.method != "GET":
            elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            try:
                live_bundle.db.log_system_trace(
                    trace_id=trace_id,
                    endpoint=path,
                    method=request.method,
                    status_code=resp.status_code,
                    latency_ms=elapsed_ms,
                    engine_tier="control_plane",
                    git_sha=git_sha,
                )
            except Exception:
                pass
        return resp

    # --- 0. Console Session Auth & Settings / Onboarding Center ---
    def _resolve_console_session(request: Request) -> dict[str, Any] | None:
        """Returns the valid (non-expired) console session row as dict, or None."""
        tok = request.headers.get("X-FG-Session", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
        tok = tok.strip()
        if not tok:
            return None
        with live_bundle.db.connect() as conn:
            sess = conn.execute(
                "SELECT email, role, expires_at FROM auth_sessions WHERE token_hash = ? AND expires_at > ?",
                (hash_virtual_key(tok), utc_now_iso()),
            ).fetchone()
        return dict(sess) if sess else None

    def _access_identity_mismatch_response(message: str) -> JSONResponse:
        return JSONResponse(
            status_code=403,
            content={"detail": message, "code": "access_identity_mismatch"},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/health")
    def health(request: Request) -> dict[str, Any]:
        b = ctx()
        with b.db.connect() as conn:
            qc = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
        # Minimal liveness payload (consumed by docker healthcheck, guardian sidecar, fg-deploy/service-ctl, CI smoke):
        # only `status` / `db_integrity` are parsed by those probes.
        minimal = {
            "status": "ok" if qc == "ok" else "degraded",
            "db_integrity": qc,
            "version": __version__,
            "git_sha": b.deploy_truth._boot_git_sha,
            "require_console_auth": require_console_auth,
        }
        if require_console_auth and _resolve_console_session(request) is None:
            return minimal
        full: dict[str, Any] = {
            **minimal,
            "workspace_mode": active_mode["mode"],
            "azure": b.azure_ctl.detect_az_cli_status(),
            "timestamp": utc_now_iso(),
        }
        if hasattr(b.db, "get_schema_status"):
            try:
                full["schema"] = b.db.get_schema_status()
            except Exception as exc:
                full["schema"] = {"error": exc.__class__.__name__}
        return full

    @app.get("/api/v1/auth/session")
    def get_auth_session(request: Request) -> dict[str, Any]:
        sess = _resolve_console_session(request)
        if sess:
            return {"authenticated": True, "require_login": require_console_auth, **sess}
        if require_console_auth:
            # Never reveal the host az identity (email / tenant) to unauthenticated callers.
            return {"authenticated": False, "require_login": True, "email": "", "role": "guest"}
        az_info = ctx().azure_ctl.detect_az_cli_status()
        return {
            "authenticated": True,
            "require_login": False,
            "email": az_info.get("user") or "admin@local.foundry",
            "role": "admin",
        }

    @app.post("/api/v1/auth/login")
    def login_console(req: AuthLoginRequest, request: Request) -> dict[str, Any]:
        peer_ip = request.client.host if request.client else "127.0.0.1"
        now_m = time.monotonic()
        with login_lock:
            recent_fails = [ts for ts in login_failures.get(peer_ip, []) if now_m - ts < 300.0]
            login_failures[peer_ip] = recent_fails
            if len(recent_fails) >= 10:
                raise HTTPException(status_code=429, detail="登录尝试过于频繁，请 5 分钟后再试。")

        if require_console_auth and not admin_passcode:
            raise HTTPException(
                status_code=503,
                detail="已启用控制台鉴权保护，但服务端尚未设置 FG_ADMIN_PASSCODE 环境变量，拒绝空口令登录。",
            )
        # Role is decided by the SERVER from which passcode matched; any client-supplied `role` is ignored.
        provided = (req.passcode or "").encode("utf-8")
        member_passcode = (os.environ.get("FG_MEMBER_PASSCODE") or "").strip()
        is_admin_match = bool(admin_passcode) and hmac.compare_digest(provided, admin_passcode.encode("utf-8"))
        is_member_match = bool(member_passcode) and hmac.compare_digest(provided, member_passcode.encode("utf-8"))
        if is_admin_match:
            granted_role = "admin"
        elif is_member_match:
            granted_role = "member"
        elif not admin_passcode and not require_console_auth:
            # Loopback-only dev mode without any passcode configured: single local operator.
            granted_role = "admin"
        else:
            with login_lock:
                login_failures.setdefault(peer_ip, []).append(now_m)
            raise HTTPException(status_code=401, detail="访问口令不正确")
        with login_lock:
            login_failures.pop(peer_ip, None)
        raw_session = f"fgs_{secrets.token_hex(16)}"
        exp = (datetime.now(timezone.utc) + timedelta(hours=12)).replace(microsecond=0).isoformat()
        with live_bundle.db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO auth_sessions (token_hash, email, role, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (hash_virtual_key(raw_session), req.email, granted_role, utc_now_iso(), exp),
            )
        return {"session_token": raw_session, "email": req.email, "role": granted_role, "expires_at": exp}

    @app.post("/api/v1/auth/logout")
    def logout_console(request: Request) -> dict[str, Any]:
        tok = request.headers.get("X-FG-Session", "") or request.headers.get("Authorization", "").replace("Bearer ", "")
        if tok:
            with live_bundle.db.connect() as conn:
                conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (hash_virtual_key(tok),))
        return {"status": "logged_out"}

    @app.get("/api/v1/settings/connection")
    def get_connection_settings() -> dict[str, Any]:
        cfg = dict(live_bundle.db.get_setting("connection_settings"))
        has_secret = bool(cfg.get("client_secret"))
        has_bearer = bool(cfg.get("bearer_token"))
        if has_secret:
            cfg["client_secret"] = "••••••••"
        if has_bearer:
            cfg["bearer_token"] = "••••••••"
        cfg["has_client_secret"] = has_secret
        cfg["has_bearer_token"] = has_bearer
        cfg["workspace_mode"] = active_mode["mode"]
        return {
            "settings": cfg,
            "az_cli": az_mgr.probe_environment(),
            "azure_status": ctx().azure_ctl.detect_az_cli_status(),
        }

    @app.put("/api/v1/settings/connection")
    def update_connection_settings(req: ConnectionSettingsUpdate) -> dict[str, Any]:
        prev = live_bundle.db.get_setting("connection_settings")
        merged = req.model_dump(exclude={"clear_client_secret", "clear_bearer_token"})
        if req.clear_client_secret:
            merged["client_secret"] = ""
        elif merged["client_secret"] in ("", "••••••••") and prev.get("client_secret"):
            merged["client_secret"] = prev["client_secret"]
        if req.clear_bearer_token:
            merged["bearer_token"] = ""
        elif merged["bearer_token"] in ("", "••••••••") and prev.get("bearer_token"):
            merged["bearer_token"] = prev["bearer_token"]

        active_mode["mode"] = req.workspace_mode
        live_bundle.db.set_setting("connection_settings", merged)
        # Strict Live/Demo Isolation: NEVER copy live client_secret or bearer_token into demo_bundle.db!
        if demo_bundle is not live_bundle:
            demo_prev = demo_bundle.db.get_setting("connection_settings")
            demo_bundle.db.set_setting("connection_settings", {**demo_prev, "workspace_mode": req.workspace_mode})
        live_bundle.azure_ctl.invalidate_caches()
        allowed_subs_now = live_bundle.db.get_effective_allowed_subscription_ids()
        if allowed_subs_now is not None:
            live_bundle.db.prune_unselected_subscription_assets(allowed_subs_now)

        if req.workspace_mode == "azure_live" and not is_twin:
            # Bound synchronous wait to 6s so public-IP / NAT idle TCP timers NEVER drop PUT /settings/connection (`Failed to fetch`) on large subscriptions!
            sync_done = threading.Event()

            def _bounded_bg_sync() -> None:
                try:
                    live_bundle.azure_ctl.sync_azure_inventory(force_refresh=True)
                finally:
                    sync_done.set()

            threading.Thread(target=_bounded_bg_sync, daemon=True).start()
            sync_done.wait(timeout=6.0)

        return get_connection_settings()

    @app.put("/api/v1/settings/mode")
    def quick_switch_workspace_mode(payload: dict[str, Any]) -> dict[str, Any]:
        next_m = str(payload.get("mode", "azure_live"))
        if next_m not in ("azure_live", "demo_sandbox"):
            raise HTTPException(status_code=400, detail="Invalid mode")
        active_mode["mode"] = next_m
        prev = live_bundle.db.get_setting("connection_settings")
        live_bundle.db.set_setting("connection_settings", {**prev, "workspace_mode": next_m})
        if demo_bundle is not live_bundle:
            demo_prev = demo_bundle.db.get_setting("connection_settings")
            demo_bundle.db.set_setting("connection_settings", {**demo_prev, "workspace_mode": next_m})
        return {"workspace_mode": active_mode["mode"]}

    @app.get("/api/v1/settings/subscriptions")
    def get_azure_subscriptions(refresh: bool = False) -> dict[str, Any]:
        subs = live_bundle.azure_ctl.list_subscriptions(force=refresh)
        cfg = live_bundle.db.get_setting("connection_settings")
        return {
            "items": subs,
            "selected_subscriptions": cfg.get("selected_subscriptions", []),
            "subscriptions_explicitly_configured": bool(cfg.get("subscriptions_explicitly_configured", False)),
        }

    @app.get("/api/v1/settings/az-cli/status")
    def get_az_cli_status() -> dict[str, Any]:
        return az_mgr.probe_environment()

    @app.post("/api/v1/settings/az-cli/install")
    def install_az_cli(req: AzCliInstallRequest) -> dict[str, Any]:
        return az_mgr.start_install(method=req.method, dry_run=req.dry_run)

    @app.post("/api/v1/settings/az-cli/device-login")
    def start_az_device_login() -> dict[str, Any]:
        try:
            return az_mgr.start_device_code_login()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/settings/az-cli/browser-login")
    def start_az_browser_login(tenant_id: str = "") -> dict[str, Any]:
        try:
            return az_mgr.start_interactive_browser_login(tenant_id=tenant_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/github-copilot")
    def get_github_copilot_governance(refresh: bool = False, preferred_gh_user: str = "") -> dict[str, Any]:
        return ctx().gh_copilot.get_summary(
            workspace_mode=active_mode["mode"],
            force_refresh=refresh,
            preferred_gh_user_override=preferred_gh_user,
        )

    @app.put("/api/v1/github-copilot")
    def update_github_copilot_governance(req: GitHubCopilotConfigUpdate) -> dict[str, Any]:
        ctx().gh_copilot.update_config(req)
        return ctx().gh_copilot.get_summary(workspace_mode=active_mode["mode"])

    @app.post("/api/v1/github-copilot/mint-sync-command")
    def mint_github_copilot_sync_command_api(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        fwd_proto = (request.headers.get("X-Forwarded-Proto") or request.url.scheme or "http").split(",")[0].strip()
        fwd_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc or "127.0.0.1:8787").split(",")[0].strip()
        origin = f"{fwd_proto}://{fwd_host}"
        try:
            return live_bundle.gh_copilot.mint_remote_sync_command(origin)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/public/github-copilot-sync.sh")
    def public_github_copilot_sync_sh_api(request: Request, ticket: str = Query(..., min_length=12)) -> PlainTextResponse:
        fwd_proto = (request.headers.get("X-Forwarded-Proto") or request.url.scheme or "http").split(",")[0].strip()
        fwd_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc or "127.0.0.1:8787").split(",")[0].strip()
        origin = f"{fwd_proto}://{fwd_host}"
        try:
            txt = live_bundle.gh_copilot.render_remote_sync_bash(ticket, origin)
            return PlainTextResponse(content=txt, headers={"Cache-Control": "no-store"})
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/v1/public/github-copilot-sync.ps1")
    def public_github_copilot_sync_ps1_api(request: Request, ticket: str = Query(..., min_length=12)) -> PlainTextResponse:
        fwd_proto = (request.headers.get("X-Forwarded-Proto") or request.url.scheme or "http").split(",")[0].strip()
        fwd_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc or "127.0.0.1:8787").split(",")[0].strip()
        origin = f"{fwd_proto}://{fwd_host}"
        try:
            txt = live_bundle.gh_copilot.render_remote_sync_ps1(ticket, origin)
            return PlainTextResponse(content=txt, headers={"Cache-Control": "no-store"})
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/v1/public/github-copilot-sync")
    def public_github_copilot_sync_ingest_api(req: CopilotRemoteSyncRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return live_bundle.gh_copilot.ingest_remote_sync(req)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/topology/live")
    def get_live_architecture_topology(
        window_hours: int = Query(default=24, ge=1, le=8760),
        account_id: str | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        return ctx().ledger_hub.get_live_topology(
            workspace_mode=active_mode["mode"],
            window_hours=window_hours,
            account_id=account_id,
            subscription_id=subscription_id,
        )

    @app.get("/api/v1/system/daemon")
    def get_system_daemon_status() -> dict[str, Any]:
        return ctx().collector.get_daemon_status()

    @app.get("/api/v1/system/logs")
    def get_system_daemon_logs(lines: int = Query(default=80, ge=10, le=500)) -> dict[str, Any]:
        log_file = state_dir / "logs" / "server.log"
        if not log_file.exists():
            return {"log_file": str(log_file), "exists": False, "lines": ["[foundry-guard] 当前无独立后台日志文件（若通过 ./service-ctl.sh 启动将自动记录于此）"]}
        raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        scrubbed = [redact_sensitive_text(ln) for ln in raw_lines[-lines:]]
        return {"log_file": str(log_file), "exists": True, "lines": scrubbed}

    # --- Governance Stage (Stage 1 Observe / Stage 2 Guardrail / Stage 3 Enforce + Currency) & 4-Layer Telemetry ---
    @app.get("/api/v1/governance/stage")
    def get_governance_stage() -> dict[str, Any]:
        return ctx().db.get_setting("governance_stage")

    @app.put("/api/v1/governance/stage")
    def update_governance_stage(req: GovernanceStageUpdateRequest) -> dict[str, Any]:
        payload = {**req.model_dump(), "updated_at": utc_now_iso()}
        ctx().db.set_setting("governance_stage", payload)
        ctx().db.log_business_event("governance_stage_updated", detail=f"{req.rollout_stage} ({req.display_currency})")
        return payload

    @app.get("/api/v1/telemetry/four-layer")
    def get_four_layer_telemetry() -> dict[str, Any]:
        return ctx().db.get_four_layer_telemetry_summary()

    @app.post("/api/v1/telemetry/business-event")
    def record_business_event(req: TelemetryBusinessEventRequest) -> dict[str, Any]:
        ctx().db.log_business_event(req.event_name, actor_role=req.actor_role, entity_id=req.entity_id, detail=req.detail)
        return {"status": "recorded"}

    # --- Multi-Account / Multi-Tenant Connector Pool & Architecture Consent Endpoints ---
    @app.get("/api/v1/accounts")
    def list_cloud_accounts() -> dict[str, Any]:
        return {"items": ctx().multi_acct.list_accounts()}

    @app.post("/api/v1/accounts")
    def create_cloud_account(req: CloudAccountCreateRequest) -> dict[str, Any]:
        created = ctx().multi_acct.create_account(req)
        ctx().azure_ctl.invalidate_caches()
        return created

    @app.patch("/api/v1/accounts/{account_id}")
    def patch_cloud_account(account_id: str, req: CloudAccountPatchRequest) -> dict[str, Any]:
        try:
            updated = ctx().multi_acct.patch_account(account_id, req)
            ctx().azure_ctl.invalidate_caches()
            return updated
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/v1/accounts/{account_id}")
    def delete_cloud_account(account_id: str) -> dict[str, Any]:
        try:
            res = ctx().multi_acct.delete_account(account_id)
            ctx().azure_ctl.invalidate_caches()
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/accounts/{account_id}/device-login")
    def start_account_isolated_login(account_id: str) -> dict[str, Any]:
        try:
            return ctx().multi_acct.start_isolated_device_login(account_id)
        except (KeyError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/architecture")
    def get_architecture_and_cost() -> dict[str, Any]:
        return ctx().multi_acct.get_architecture_and_cost_blueprint()

    @app.put("/api/v1/architecture/consent")
    def update_architecture_consent(req: ConsentPolicyUpdateRequest) -> dict[str, Any]:
        ctx().multi_acct.update_consent_policy(req)
        ctx().db.log_business_event("consent_policy_updated", actor_id=req.confirmed_by)
        return ctx().multi_acct.get_architecture_and_cost_blueprint()

    # --- 1. Dual-Domain Pulse Overview, Benchmark Arena & 4D Telemetry ---
    @app.get("/api/v1/pulse")
    def get_pulse(
        path_filter: str = Query(default="all", pattern="^(all|direct|builtin|litellm|newapi|external)$"),
        window_hours: int = Query(default=24, ge=1, le=8760),
        step_minutes: int | None = Query(default=None, ge=1, le=43200),
        account_id: str | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        b = ctx()
        inv = None
        target_lb = max(24, min(2160, window_hours))
        if active_mode["mode"] == "azure_live" and not is_twin:
            inv = b.azure_ctl.sync_azure_inventory(
                force_refresh=False,
                account_id=account_id,
                subscription_id=subscription_id,
            )
            if b.collector._last_monitor_sync_mono == 0.0 or b.collector._synced_lookback_hours < target_lb:
                threading.Thread(
                    target=b.collector.sync_azure_monitor_metrics,
                    kwargs={"force": False, "lookback_hours": target_lb},
                    daemon=True,
                ).start()
        return {
            "workspace_mode": active_mode["mode"],
            "cache_meta": inv["cache_meta"] if inv else {"ttl_seconds": 300, "age_seconds": 0, "syncing_in_background": False},
            "monitor_synced_lookback_hours": b.collector._synced_lookback_hours,
            "monitor_sync_in_progress": b.collector._lock.locked(),
            "daemon": b.collector.get_daemon_status(),
            **b.telemetry.get_pulse_summary(
                path_filter=path_filter,
                account_id=account_id,
                subscription_id=subscription_id,
                window_hours=window_hours,
                step_minutes=step_minutes,
            ),
        }

    @app.post("/api/v1/telemetry/sync-cloud-monitor")
    def trigger_cloud_monitor_sync(window_hours: int = Query(default=24, ge=1, le=8760)) -> dict[str, Any]:
        b = ctx()
        if active_mode["mode"] == "azure_live" and not is_twin:
            b.azure_ctl.sync_azure_inventory(force_refresh=False)
        res = b.collector.sync_azure_monitor_metrics(force=True, lookback_hours=max(24, min(2160, window_hours)))
        return {
            **res,
            "three_path_sources": b.telemetry.get_pulse_summary(window_hours=window_hours)["three_path_sources"],
        }

    @app.post("/api/v1/telemetry/litellm-webhook")
    async def receive_litellm_webhook(request: Request) -> dict[str, Any]:
        payload = await request.json()
        return ctx().collector.ingest_litellm_webhook(payload, node_id="litellm-webhook")

    @app.get("/api/v1/pulse/local-edge")
    def get_local_edge_pulse(refresh: bool = False) -> dict[str, Any]:
        return ctx().benchmark.get_local_edge_metrics(force=refresh)

    @app.get("/api/v1/benchmark/overview")
    def get_benchmark_overview() -> dict[str, Any]:
        b = ctx()
        with b.db.connect() as conn:
            runs = [
                {**dict(r), "results": json.loads(r["results_json"])}
                for r in conn.execute("SELECT * FROM benchmark_runs ORDER BY created_at DESC LIMIT 8").fetchall()
            ]
        default_sim = b.benchmark.simulate_equal_condition_costs(CostSimulationRequest())
        return {
            "passive_live_metrics": b.benchmark.get_passive_performance_summary(),
            "recent_runs": runs,
            "default_cost_simulation": default_sim,
            "scenario_presets": default_sim.get("presets", []),
        }

    @app.post("/api/v1/benchmark/run")
    def execute_model_benchmark(req: BenchmarkRunRequest) -> dict[str, Any]:
        try:
            return ctx().benchmark.run_benchmark(req)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/v1/benchmark/cost-sim")
    def execute_cost_simulation(req: CostSimulationRequest) -> dict[str, Any]:
        return ctx().benchmark.simulate_equal_condition_costs(req)

    @app.get("/api/v1/pricing")
    def list_model_pricing() -> dict[str, Any]:
        with ctx().db.connect() as conn:
            items = [dict(r) for r in conn.execute("SELECT * FROM model_pricing ORDER BY model_name").fetchall()]
        return {"items": items}

    @app.put("/api/v1/pricing")
    def upsert_model_pricing(req: PricingUpsertRequest) -> dict[str, Any]:
        b = ctx()
        custom_cfg = b.db.get_setting("custom_priced_models") or {"models": []}
        models_set = set(custom_cfg.get("models", []))
        models_set.add(req.model_name)
        b.db.set_setting("custom_priced_models", {"models": sorted(models_set)})

        prev_info = b.telemetry.get_model_rates_info(req.model_name)
        eff_cliff = req.context_cliff_tokens if req.context_cliff_tokens is not None else int(prev_info.get("context_cliff_tokens") or 0)
        eff_lmult = req.long_context_multiplier if req.long_context_multiplier is not None else float(prev_info.get("long_context_multiplier") or 1.0)
        eff_cwl = (
            req.cache_write_long_per_1m
            if req.cache_write_long_per_1m is not None
            else float(prev_info.get("cache_write_long_per_1m") or 0.0)
        )
        eff_out_lmult = (
            req.long_context_output_multiplier
            if req.long_context_output_multiplier is not None
            else float(prev_info.get("long_context_output_multiplier") or 0.0)
        )

        with b.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO model_pricing (
                    model_name, input_per_1m, cache_read_per_1m, cache_write_per_1m, output_per_1m,
                    context_cliff_tokens, long_context_multiplier, cache_write_long_per_1m, long_context_output_multiplier
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(model_name) DO UPDATE SET
                    input_per_1m = excluded.input_per_1m,
                    cache_read_per_1m = excluded.cache_read_per_1m,
                    cache_write_per_1m = excluded.cache_write_per_1m,
                    output_per_1m = excluded.output_per_1m,
                    context_cliff_tokens = excluded.context_cliff_tokens,
                    long_context_multiplier = excluded.long_context_multiplier,
                    cache_write_long_per_1m = excluded.cache_write_long_per_1m,
                    long_context_output_multiplier = excluded.long_context_output_multiplier
                """,
                (
                    req.model_name,
                    req.input_per_1m,
                    req.cache_read_per_1m,
                    req.cache_write_per_1m,
                    req.output_per_1m,
                    eff_cliff,
                    eff_lmult,
                    eff_cwl,
                    eff_out_lmult,
                ),
            )
            rows_to_recalc = conn.execute(
                "SELECT id, uncached_input_tokens, cache_read_tokens, cache_write_tokens, cache_write_long_tokens, output_tokens, service_tier FROM request_ledger WHERE model_name = ? AND status_code < 400",
                (req.model_name,),
            ).fetchall()
            for lr in rows_to_recalc:
                c_new = b.telemetry.calculate_cost(
                    req.model_name,
                    {
                        "uncached_input_tokens": int(lr["uncached_input_tokens"]),
                        "cache_read_tokens": int(lr["cache_read_tokens"]),
                        "cache_write_tokens": int(lr["cache_write_tokens"]),
                        "cache_write_long_tokens": int(lr["cache_write_long_tokens"] or 0),
                        "output_tokens": int(lr["output_tokens"]),
                    },
                    service_tier=str(lr["service_tier"] or "default"),
                )
                conn.execute(
                    "UPDATE request_ledger SET cost_usd = ?, baseline_cost_usd = ?, cache_savings_usd = ? WHERE id = ?",
                    (c_new["cost_usd"], c_new["baseline_cost_usd"], c_new["cache_savings_usd"], lr["id"]),
                )
            direct_to_recalc = conn.execute(
                "SELECT bucket_id, requests_count, prompt_tokens, cache_read_tokens, cache_write_tokens, cache_write_long_tokens, output_tokens FROM cloud_direct_metrics WHERE model_name = ?",
                (req.model_name,),
            ).fetchall()
            tier_lookup = {
                r["bucket_id"]: (str(r["service_tier"] or "default"), int(r["max_prompt_tokens"] or 0))
                for r in conn.execute("SELECT bucket_id, service_tier, max_prompt_tokens FROM cloud_direct_bucket_tiers").fetchall()
            }
            for dr in direct_to_recalc:
                # prompt_tokens INCLUDES reads + both write tiers (see omni_collectors); old rows read cw/cwl as 0
                d_cw = int(dr["cache_write_tokens"] or 0)
                d_cwl = int(dr["cache_write_long_tokens"] or 0)
                u_in = max(0, int(dr["prompt_tokens"]) - int(dr["cache_read_tokens"]) - d_cw - d_cwl)
                eff_c = max(1, int(dr["requests_count"]))
                d_tier, d_max_p = tier_lookup.get(dr["bucket_id"], ("default", 0))
                c_new = b.telemetry.calculate_cost(
                    req.model_name,
                    {
                        "uncached_input_tokens": u_in,
                        "cache_read_tokens": int(dr["cache_read_tokens"]),
                        "cache_write_tokens": d_cw,
                        "cache_write_long_tokens": d_cwl,
                        "output_tokens": int(dr["output_tokens"]),
                    },
                    service_tier=d_tier,
                    avg_prompt_per_call=int(dr["prompt_tokens"]) / eff_c,
                    max_prompt_per_call=d_max_p if d_max_p > 0 else None,
                    calls_count=eff_c,
                )
                conn.execute(
                    "UPDATE cloud_direct_metrics SET estimated_cost_usd = ? WHERE bucket_id = ?",
                    (c_new["cost_usd"], dr["bucket_id"]),
                )
        return {
            **req.model_dump(),
            "context_cliff_tokens": eff_cliff,
            "long_context_multiplier": eff_lmult,
            "cache_write_long_per_1m": eff_cwl,
            "long_context_output_multiplier": eff_out_lmult,
            "rate_source": "custom",
        }

    @app.get("/api/v1/ledger")
    def list_ledger(
        limit: int = Query(default=50, ge=1, le=500),
        principal_email: str | None = None,
        region: str | None = None,
        model_name: str | None = None,
    ) -> dict[str, Any]:
        b = ctx()
        clauses: list[str] = []
        params: list[Any] = []
        if principal_email:
            clauses.append("principal_email = ?")
            params.append(principal_email)
        if region:
            clauses.append("region = ?")
            params.append(region)
        if model_name:
            clauses.append("model_name = ?")
            params.append(model_name)

        d_clauses: list[str] = []
        d_params: list[Any] = []
        if region:
            d_clauses.append("region = ?")
            d_params.append(region)
        if model_name:
            d_clauses.append("model_name = ?")
            d_params.append(model_name)

        with b.db.connect() as conn:
            allowed_subs = b.db.get_effective_allowed_subscription_ids()
            if allowed_subs is not None:
                if allowed_subs:
                    s_ph = ",".join("?" for _ in allowed_subs)
                    allowed_res_list = [
                        str(r["name"])
                        for r in conn.execute(
                            f"SELECT name FROM foundry_resources WHERE subscription_id IN ({s_ph})",
                            sorted(allowed_subs),
                        ).fetchall()
                    ]
                else:
                    allowed_res_list = []

                if allowed_res_list:
                    r_ph = ",".join("?" for _ in allowed_res_list)
                    clauses.append(f"resource_name IN ({r_ph})")
                    params.extend(allowed_res_list)
                    d_clauses.append(f"resource_name IN ({r_ph})")
                    d_params.extend(allowed_res_list)
                else:
                    clauses.append("1 = 0")
                    d_clauses.append("1 = 0")

            where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            d_where = ("WHERE " + " AND ".join(d_clauses)) if d_clauses else ""

            raw_items = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM request_ledger {where_sql} ORDER BY timestamp DESC, rowid DESC LIMIT ?",
                    [*params, limit],
                ).fetchall()
            ]
            raw_direct = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM cloud_direct_metrics {d_where} ORDER BY bucket_timestamp DESC LIMIT ?",
                    [*d_params, limit],
                ).fetchall()
            ]
            pricing = {
                r["model_name"]: dict(r)
                for r in conn.execute("SELECT * FROM model_pricing").fetchall()
            }
            ledger_tier_map = {
                r["bucket_id"]: (str(r["service_tier"] or "default"), int(r["max_prompt_tokens"] or 0))
                for r in conn.execute("SELECT bucket_id, service_tier, max_prompt_tokens FROM cloud_direct_bucket_tiers").fetchall()
            }

        items = [{**it, "prompt_preview": redact_sensitive_text(str(it.get("prompt_preview") or ""))} for it in raw_items]
        direct_buckets = []
        for dr in raw_direct:
            d_cw = int(dr.get("cache_write_tokens") or 0)
            d_cwl = int(dr.get("cache_write_long_tokens") or 0)
            u_in = max(0, int(dr["prompt_tokens"]) - int(dr["cache_read_tokens"]) - d_cw - d_cwl)
            eff_c = max(1, int(dr["requests_count"]))
            d_tier, d_max_p = ledger_tier_map.get(dr["bucket_id"], ("default", 0))
            c_calc = b.telemetry.calculate_cost(
                dr["model_name"],
                {
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": int(dr["cache_read_tokens"]),
                    "cache_write_tokens": d_cw,
                    "cache_write_long_tokens": d_cwl,
                    "output_tokens": int(dr["output_tokens"]),
                },
                service_tier=d_tier,
                avg_prompt_per_call=int(dr["prompt_tokens"]) / eff_c,
                max_prompt_per_call=d_max_p if d_max_p > 0 else None,
                calls_count=eff_c,
            )
            direct_buckets.append(
                {**dr, "uncached_input_tokens": u_in, "cache_write_tokens": d_cw, "cache_write_long_tokens": d_cwl, **c_calc}
            )
        return {"items": items, "direct_buckets": direct_buckets, "pricing": pricing}

    def _sanitize_csv_cell(val: Any) -> str:
        s = str(val if val is not None else "").replace('"', '""')
        if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
            s = f"'{s}"
        return f'"{s}"'

    @app.get("/api/v1/ledger/analytics")
    def get_ledger_five_dim_analytics(
        window_hours: int = Query(default=168, ge=1, le=8760),
        include_simulated: bool = True,
        region: str = "",
        model_name: str = "",
        account_id: str | None = None,
        subscription_id: str | None = None,
        utc_offset_minutes: int | None = None,
    ) -> dict[str, Any]:
        return ctx().ledger_hub.get_unified_ledger_analytics(
            window_hours=window_hours,
            include_simulated=include_simulated,
            region_filter=region,
            model_filter=model_name,
            account_id=account_id,
            subscription_id=subscription_id,
            utc_offset_minutes=utc_offset_minutes,
            workspace_mode=active_mode["mode"],
        )

    @app.get("/api/v1/ledger/export.csv")
    def export_ledger_csv(
        window_hours: int = Query(default=168, ge=1, le=720),
        include_simulated: bool = True,
        region: str = "",
        model_name: str = "",
        account_id: str | None = None,
        subscription_id: str | None = None,
        utc_offset_minutes: int | None = None,
    ) -> StreamingResponse:
        data = ctx().ledger_hub.get_unified_ledger_analytics(
            window_hours=window_hours,
            include_simulated=include_simulated,
            region_filter=region,
            model_filter=model_name,
            account_id=account_id,
            subscription_id=subscription_id,
            utc_offset_minutes=utc_offset_minutes,
            stream_limit=10000,
            workspace_mode=active_mode["mode"],
        )
        headers_row = [
            "timestamp",
            "channel",
            "actor_label",
            "region",
            "resource_name",
            "model_name",
            "calls",
            "long_context_calls",
            "uncached_input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "cache_write_long_tokens",
            "output_tokens",
            "total_tokens",
            "cost_usd",
            "cache_savings_usd",
        ]

        def _csv_gen() -> Any:
            yield "\ufeff" + ",".join(headers_row) + "\r\n"
            for r in data.get("unified_stream", []):
                yield ",".join(_sanitize_csv_cell(r.get(col, "")) for col in headers_row) + "\r\n"

        return StreamingResponse(
            _csv_gen(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="foundry-guard-4d-ledger-{window_hours}h.csv"'},
        )

    @app.get("/api/v1/finops/reconciliation")
    def get_finops_reconciliation_api(days: int = Query(default=30, ge=1, le=90)) -> dict[str, Any]:
        """FG price-table ESTIMATE (request_ledger) vs Azure Cost Management ACTUAL, per resource/day."""
        b = ctx()
        return build_finops_reconciliation(b.db, b.azure_ctl, days=days)

    @app.post("/api/v1/ledger/cleanup-simulated")
    @app.delete("/api/v1/ledger/cleanup-simulated")
    def cleanup_simulated_drill_records() -> dict[str, Any]:
        return ctx().ledger_hub.cleanup_simulated_drills()

    @app.post("/api/v1/telemetry/ingest")
    def ingest_telemetry(req: TelemetryIngestRequest) -> dict[str, Any]:
        b = ctx()
        with b.db.connect() as conn:
            p = conn.execute("SELECT * FROM principals WHERE email = ?", (req.principal_email,)).fetchone()
        team = p["team"] if p else "External / Unmapped"
        record = b.telemetry.record_invocation(
            principal_email=req.principal_email,
            team=team,
            client_ip=req.client_ip,
            geo_location=req.geo_location,
            user_agent=req.user_agent,
            auth_mode=req.auth_mode,
            region=req.region,
            resource_name=req.resource_name,
            deployment_name=req.deployment_name,
            model_name=req.model_name,
            wire_api=req.wire_api,
            status_code=req.status_code,
            ttft_ms=req.ttft_ms,
            latency_ms=req.latency_ms,
            service_tier=req.service_tier,
            usage=req.usage,
            prompt_preview=redact_sensitive_text(req.prompt_preview),
        )
        triggered_alerts = b.alerts.evaluate_post_invocation(record)
        return {"invocation": record, "triggered_alerts": triggered_alerts}

    @app.post("/api/v1/ledger/simulate")
    def simulate_governance_scenario(scenario: str = Query(default="normal", pattern="^(normal|theft)$")) -> dict[str, Any]:
        """Isolated Canary Simulation: NEVER freezes or mutates real production employee accounts!"""
        b = ctx()
        canary_email = "canary-sim@sandbox.local"
        canary_team = "Security Drill Canary"
        with b.db.connect() as conn:
            dep = conn.execute("SELECT * FROM foundry_deployments LIMIT 1").fetchone()
        reg = dep["region"] if dep else "eastus"
        res_n = dep["resource_name"] if dep else "foundry-canary"
        dep_n = dep["deployment_name"] if dep else "gpt-6.2-sol"
        mod_n = dep["model_name"] if dep else "gpt-6.2-sol"

        if scenario == "normal":
            rec = b.telemetry.record_invocation(
                principal_email=canary_email,
                team=canary_team,
                client_ip="103.21.244.18",
                geo_location="Singapore · SG",
                user_agent="codex-cli/2.0",
                auth_mode="entra_rbac",
                region=reg,
                resource_name=res_n,
                deployment_name=dep_n,
                model_name=mod_n,
                wire_api="responses",
                status_code=200,
                ttft_ms=185,
                latency_ms=890,
                usage={"input_tokens": 18000, "input_tokens_details": {"cached_tokens": 14500}, "output_tokens": 640},
                prompt_preview="[Verified /v1/responses 4D Cache Telemetry Probe]",
            )
            return {"scenario": "normal", "invocations": [rec], "alerts": b.alerts.evaluate_post_invocation(rec)}

        alerts_out = []
        invs = []
        for ip, geo in [("103.21.11.8", "Singapore · SG"), ("185.44.91.2", "Frankfurt · DE"), ("45.90.12.77", "São Paulo · BR")]:
            rec = b.telemetry.record_invocation(
                principal_email=canary_email,
                team=canary_team,
                client_ip=ip,
                geo_location=geo,
                user_agent="curl/8.7.1-anomalous-geo",
                auth_mode="key_vault",
                region=reg,
                resource_name=res_n,
                deployment_name=dep_n,
                model_name=mod_n,
                wire_api="responses",
                status_code=200,
                ttft_ms=210,
                latency_ms=740,
                usage={"input_tokens": 9000, "output_tokens": 500},
                prompt_preview="[Multi-Geo Burst Anomaly Probe]",
            )
            invs.append(rec)
            alerts_out.extend(b.alerts.evaluate_post_invocation(rec))
        return {"scenario": "theft", "invocations": invs, "alerts": alerts_out}

    # --- 2. Azure Foundry Studio, Full-Tree Sync, Quotas & Security Modes ---
    @app.get("/api/v1/foundry/inventory")
    def get_foundry_inventory(
        refresh: bool = False,
        account_id: str | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        b = ctx()
        inv = b.azure_ctl.sync_azure_inventory(
            force_refresh=refresh,
            account_id=account_id,
            subscription_id=subscription_id,
        )
        with b.db.connect() as conn:
            rotations = [
                {**dict(r), "steps": json.loads(r["steps_json"])}
                for r in conn.execute("SELECT * FROM rotation_events ORDER BY created_at DESC LIMIT 10").fetchall()
            ]
        return {
            "workspace_mode": active_mode["mode"],
            "accounts": b.multi_acct.list_accounts(),
            **inv,
            "quotas": b.azure_ctl.get_quota_matrix(account_id=account_id, subscription_id=subscription_id),
            "recent_rotations": rotations,
            "recent_auth_migrations": b.azure_ctl.list_auth_migrations(limit=15),
        }

    @app.post("/api/v1/foundry/sync")
    def trigger_live_foundry_sync() -> dict[str, Any]:
        return get_foundry_inventory(refresh=True)

    @app.post("/api/v1/foundry/deployments")
    def create_deployment(req: DeploymentCreateRequest) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.create_foundry_deployment(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/v1/foundry/deployments/{deployment_id}")
    def scale_deployment(deployment_id: str, req: DeploymentScaleRequest) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.scale_deployment(deployment_id, req.capacity_tpm_k, execute_live_azure=req.execute_live_azure)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/v1/foundry/resources/{resource_id}/security-mode")
    def update_resource_security_mode(resource_id: str, req: SecurityModeUpdateRequest) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.update_security_mode(resource_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/enable-diagnostics")
    def enable_resource_diagnostics(resource_id: str) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.enable_diagnostic_logging(resource_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/refresh-sts-token")
    def refresh_resource_sts_token(resource_id: str) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.refresh_entra_sts_token(resource_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/rotate-keys")
    def rotate_resource_keys(resource_id: str, execute_live_azure: bool = False) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.rotate_dual_keys_zero_downtime(
                resource_id,
                trigger_source="dashboard_admin",
                execute_live_azure=execute_live_azure,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/probe-connectivity")
    def probe_resource_connectivity(resource_id: str, req: ResourceConnectivityProbeRequest) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.probe_resource_connectivity_api(resource_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/migrate-auth")
    def migrate_resource_auth(resource_id: str, req: ResourceAuthMigrationRequest) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.migrate_resource_auth_with_rollback(resource_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/foundry/auth-migrations")
    def list_resource_auth_migrations(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
        return {"items": ctx().azure_ctl.list_auth_migrations(limit=limit)}

    # --- 3. Fine-Grained Principals & Zero-Plaintext SHA-256 Virtual Keys + 3-Layer Key Hub ---
    @app.get("/api/v1/security/key-hygiene")
    def get_key_hygiene_audit_api() -> dict[str, Any]:
        return ctx().azure_ctl.get_key_hygiene_audit()

    @app.post("/api/v1/security/key-hygiene/approve")
    def approve_key_hygiene_api(req: KeyHygieneApproveRequest) -> dict[str, Any]:
        return ctx().azure_ctl.approve_key_hygiene(req)

    @app.get("/api/v1/principals")
    def list_principals(include_bridges: bool = False) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        utc_today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        utc_month = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        now_iso = now_dt.replace(microsecond=0).isoformat()

        with ctx().db.connect() as conn:
            spend_day_map = {
                r["principal_email"]: float(r["s"])
                for r in conn.execute(
                    "SELECT principal_email, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? GROUP BY principal_email",
                    (utc_today,),
                ).fetchall()
            }
            spend_month_map = {
                r["principal_email"]: float(r["s"])
                for r in conn.execute(
                    "SELECT principal_email, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? GROUP BY principal_email",
                    (utc_month,),
                ).fetchall()
            }
            calls_total_map = {
                r["principal_email"]: int(r["cnt"])
                for r in conn.execute("SELECT principal_email, COUNT(*) AS cnt FROM request_ledger GROUP BY principal_email").fetchall()
            }
            rows = conn.execute("SELECT * FROM principals ORDER BY created_at ASC").fetchall()
            out = []
            bridges = []
            for r in rows:
                d = dict(r)
                d.pop("virtual_key", None)
                d.pop("virtual_key_hash", None)
                d.pop("gateway_token_id", None)
                prev_h = d.pop("prev_virtual_key_hash", "")
                prev_exp = d.get("prev_key_expires_at") or ""
                d["has_grace_key"] = bool(prev_h and prev_exp > now_iso)
                d["allowed_regions"] = json.loads(d.pop("allowed_regions_json"))
                d["allowed_models"] = json.loads(d.pop("allowed_models_json"))
                d["allowed_resources"] = json.loads(d.pop("allowed_resources_json", '["*"]'))
                d["allowed_ips"] = json.loads(d.pop("allowed_ips_json"))
                d["spent_today_usd"] = round(spend_day_map.get(d["email"], 0.0), 4)
                d["spent_month_usd"] = round(spend_month_map.get(d["email"], 0.0), 4)
                d["calls_total"] = calls_total_map.get(d["email"], 0)
                is_bridge = int(d.get("is_system_bridge") or 0) == 1 or str(d["email"]).endswith("@gateway-bridge.local")
                d["is_system_bridge"] = is_bridge
                if is_bridge:
                    bridges.append(d)
                    if include_bridges:
                        out.append(d)
                else:
                    out.append(d)
        return {"items": out, "system_bridges": bridges}

    @app.post("/api/v1/principals")
    def create_principal(req: PrincipalCreateRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        if not req.email.strip() or "@" not in req.email:
            raise HTTPException(status_code=400, detail="Valid email address is required")
        raw_vk = f"fg-vk-{req.email.split('@')[0][:8]}-{secrets.token_hex(8)}"
        masked_vk = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
        vk_hash = hash_virtual_key(raw_vk)
        pid = f"usr-{secrets.token_hex(4)}"
        now_iso = utc_now_iso()
        b = ctx()

        gw_sub: dict[str, str] | None = None
        if req.target_channel in ("litellm", "newapi"):
            try:
                gw_sub = b.azure_ctl.issue_gateway_client_subkey(req)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        with b.db.connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO principals (
                        id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                        allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit, daily_budget_usd,
                        allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                        is_system_bridge, owner_node_id, target_channel, bound_gateway_node_id, gateway_token_id, gateway_key_masked
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        req.email.strip(),
                        req.display_name.strip() or req.email.split("@")[0],
                        req.team,
                        req.role,
                        req.auth_mode,
                        "[sha256-hashed-only]",
                        masked_vk,
                        json.dumps(req.allowed_regions),
                        json.dumps(req.allowed_models),
                        json.dumps(req.allowed_resources),
                        req.rpm_limit,
                        req.tpm_limit,
                        req.daily_budget_usd,
                        json.dumps(req.allowed_ips),
                        "active",
                        now_iso,
                        vk_hash,
                        req.monthly_budget_usd,
                        0,
                        "",
                        req.target_channel,
                        gw_sub["gateway_node_id"] if gw_sub else "",
                        gw_sub["gateway_token_id"] if gw_sub else "",
                        gw_sub["gateway_key_masked"] if gw_sub else "",
                    ),
                )
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Principal creation failed: {exc}") from exc

        effective_raw_key = gw_sub["raw_gateway_key"] if gw_sub else raw_vk
        effective_masked = gw_sub["gateway_key_masked"] if gw_sub else masked_vk
        sync_keys = dict(b.db.get_setting("codex_sync_keys") or {})
        sync_keys[pid] = b.db.encrypt_secret(effective_raw_key)
        b.db.set_setting("codex_sync_keys", sync_keys)
        b.db.log_business_event("principal_key_issued", entity_id=pid, detail=f"{req.email}:{req.target_channel}")

        return {
            "id": pid,
            "email": req.email.strip(),
            "target_channel": req.target_channel,
            "bound_gateway_node_id": gw_sub["gateway_node_id"] if gw_sub else "",
            "gateway_endpoint": gw_sub["gateway_endpoint"] if gw_sub else "http://127.0.0.1:8787/v1",
            "virtual_key": effective_raw_key,
            "one_time_notice": "Save or blind-copy this key; only SHA-256 digest & encrypted sync envelope are persisted.",
            "virtual_key_masked": masked_vk,
            "gateway_key_masked": effective_masked,
            "allowed_regions": req.allowed_regions,
            "allowed_models": req.allowed_models,
            "allowed_resources": req.allowed_resources,
            "status": "active",
        }

    @app.get("/api/v1/principals/{principal_id}/copy-key")
    def blind_copy_principal_key(principal_id: str, response: Response) -> dict[str, Any]:
        """Blind-copy endpoint: returns current encrypted envelope key in memory (no-store) so UI never renders plaintext on screen."""
        response.headers["Cache-Control"] = "no-store"
        b = ctx()
        with b.db.connect() as conn:
            row = conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Principal not found")
            p = dict(row)
        sync_keys = dict(b.db.get_setting("codex_sync_keys") or {})
        enc = sync_keys.get(principal_id, "")
        dec = b.db.decrypt_secret(enc) if enc else ""
        if not dec:
            rot = b.db.rotate_principal_virtual_key(principal_id, grace_hours=24)
            dec = rot["one_time_virtual_key"]
            sync_keys[principal_id] = b.db.encrypt_secret(dec)
            b.db.set_setting("codex_sync_keys", sync_keys)
        return {
            "id": principal_id,
            "email": p["email"],
            "target_channel": p.get("target_channel") or "builtin",
            "api_key": dec,
            "masked": p.get("gateway_key_masked") or p["virtual_key_masked"],
        }

    @app.post("/api/v1/principals/{principal_id}/rotate-key")
    def rotate_principal_key(
        principal_id: str,
        response: Response,
        req: PrincipalRotateKeyRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        b = ctx()
        grace_h = req.grace_hours if req is not None else 24
        try:
            with b.db.connect() as conn:
                row = conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone()
                if not row:
                    raise KeyError(principal_id)
                p_cur = dict(row)

            rotated = b.db.rotate_principal_virtual_key(principal_id, grace_hours=grace_h)
            out_key = rotated["one_time_virtual_key"]
            t_chan = str(p_cur.get("target_channel") or "builtin")
            if t_chan in ("litellm", "newapi"):
                b.azure_ctl.revoke_gateway_client_subkey(
                    t_chan,
                    str(p_cur.get("bound_gateway_node_id") or ""),
                    str(p_cur.get("gateway_token_id") or ""),
                    str(p_cur["email"]),
                )
                sub_req = PrincipalCreateRequest(
                    email=p_cur["email"],
                    display_name=p_cur["display_name"],
                    team=p_cur["team"],
                    role=p_cur["role"],
                    auth_mode=p_cur["auth_mode"],
                    target_channel=t_chan,  # type: ignore[arg-type]
                    bound_gateway_node_id=str(p_cur.get("bound_gateway_node_id") or ""),
                    allowed_regions=json.loads(p_cur["allowed_regions_json"]),
                    allowed_models=json.loads(p_cur["allowed_models_json"]),
                    allowed_resources=json.loads(p_cur.get("allowed_resources_json") or '["*"]'),
                    rpm_limit=int(p_cur["rpm_limit"]),
                    tpm_limit=int(p_cur["tpm_limit"]),
                    daily_budget_usd=float(p_cur["daily_budget_usd"]),
                    monthly_budget_usd=float(p_cur.get("monthly_budget_usd") or 500.0),
                )
                gw_new = b.azure_ctl.issue_gateway_client_subkey(sub_req)
                out_key = gw_new["raw_gateway_key"]
                rotated["one_time_virtual_key"] = out_key
                rotated["virtual_key_masked"] = gw_new["gateway_key_masked"]
                with b.db.connect() as conn:
                    conn.execute(
                        "UPDATE principals SET gateway_token_id = ?, gateway_key_masked = ?, bound_gateway_node_id = ? WHERE id = ?",
                        (gw_new["gateway_token_id"], gw_new["gateway_key_masked"], gw_new["gateway_node_id"], principal_id),
                    )

            sync_keys = dict(b.db.get_setting("codex_sync_keys") or {})
            sync_keys[principal_id] = b.db.encrypt_secret(out_key)
            b.db.set_setting("codex_sync_keys", sync_keys)
            b.db.log_business_event("principal_key_rotated", entity_id=principal_id, detail=f"grace={grace_h}h")
            return {**rotated, "grace_hours": grace_h, "target_channel": t_chan}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/v1/principals/{principal_id}")
    def delete_principal_api(principal_id: str) -> dict[str, Any]:
        b = ctx()
        try:
            deleted_info = b.db.delete_principal(principal_id)
            b.azure_ctl.revoke_gateway_client_subkey(
                str(deleted_info.get("target_channel") or "builtin"),
                str(deleted_info.get("bound_gateway_node_id") or ""),
                str(deleted_info.get("gateway_token_id") or ""),
                str(deleted_info.get("email") or ""),
            )
            deleted_info.pop("gateway_token_id", None)
            return deleted_info
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/v1/principals/{principal_id}")
    def patch_principal(principal_id: str, req: PrincipalPatchRequest) -> dict[str, Any]:
        b = ctx()
        with b.db.connect() as conn:
            row = conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Principal not found")
            if str(row["status"]) == "offboarded":
                raise HTTPException(status_code=400, detail="Offboarded employee cannot be modified directly; issue a fresh onboarding invite if re-hired.")
            tpl = POLICY_TEMPLATES.get(req.policy_template_id or "") if req.policy_template_id else None
            team_v = req.team.strip() if req.team is not None else row["team"]
            disp_v = req.display_name.strip() if req.display_name is not None else row["display_name"]
            tpl_id_v = tpl["id"] if tpl else (row["policy_template_id"] if "policy_template_id" in row.keys() else "tpl-senior-eng")
            subj_v = tpl["subject_type"] if tpl else (row["subject_type"] if "subject_type" in row.keys() else "employee")
            regions = json.dumps(req.allowed_regions) if req.allowed_regions is not None else row["allowed_regions_json"]
            models = json.dumps(req.allowed_models) if req.allowed_models is not None else row["allowed_models_json"]
            resources_j = (
                json.dumps(req.allowed_resources)
                if req.allowed_resources is not None
                else (row["allowed_resources_json"] if "allowed_resources_json" in row.keys() else '["*"]')
            )
            ips = json.dumps(req.allowed_ips) if req.allowed_ips is not None else row["allowed_ips_json"]
            rpm = req.rpm_limit if req.rpm_limit is not None else (int(tpl["rpm_limit"]) if tpl else row["rpm_limit"])
            tpm = req.tpm_limit if req.tpm_limit is not None else (int(tpl["tpm_limit"]) if tpl else row["tpm_limit"])
            budget = float(req.daily_budget_usd) if req.daily_budget_usd is not None else (float(tpl["daily_budget_usd"]) if tpl else row["daily_budget_usd"])
            m_budget = float(req.monthly_budget_usd) if req.monthly_budget_usd is not None else (float(tpl["monthly_budget_usd"]) if tpl else float(row["monthly_budget_usd"] or 500.0))
            max_ctx = req.max_context_tokens if req.max_context_tokens is not None else (int(tpl["max_context_tokens"]) if tpl else int(row["max_context_tokens"] or 0))
            econ_fb = req.economy_fallback_model if req.economy_fallback_model is not None else (str(tpl["economy_fallback_model"]) if tpl else str(row["economy_fallback_model"] or ""))
            exp_v = req.expires_at if req.expires_at is not None else str(row["expires_at"] or "")
            status = req.status if req.status is not None else row["status"]
            auth_mode = req.auth_mode if req.auth_mode is not None else row["auth_mode"]
            exceeded_until = "" if req.status == "active" else row["budget_exceeded_until"]
            conn.execute(
                """
                UPDATE principals
                SET team = ?, display_name = ?, policy_template_id = ?, subject_type = ?,
                    allowed_regions_json = ?, allowed_models_json = ?, allowed_resources_json = ?, allowed_ips_json = ?,
                    rpm_limit = ?, tpm_limit = ?, daily_budget_usd = ?, monthly_budget_usd = ?,
                    max_context_tokens = ?, economy_fallback_model = ?, expires_at = ?,
                    status = ?, auth_mode = ?, budget_exceeded_until = ?,
                    policy_revision = COALESCE(policy_revision, 1) + 1
                WHERE id = ?
                """,
                (
                    team_v,
                    disp_v,
                    tpl_id_v,
                    subj_v,
                    regions,
                    models,
                    resources_j,
                    ips,
                    rpm,
                    tpm,
                    budget,
                    m_budget,
                    max_ctx,
                    econ_fb,
                    exp_v,
                    status,
                    auth_mode,
                    exceeded_until,
                    principal_id,
                ),
            )
            if status == "frozen":
                conn.execute("DELETE FROM me_sessions WHERE principal_id = ?", (principal_id,))
            full_updated = dict(conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone())
        b.azure_ctl.sync_gateway_client_subkey_state(full_updated)
        updated = dict(full_updated)
        updated.pop("virtual_key", None)
        updated.pop("virtual_key_hash", None)
        updated.pop("prev_virtual_key_hash", None)
        updated.pop("gateway_token_id", None)
        updated["allowed_regions"] = json.loads(updated.pop("allowed_regions_json"))
        updated["allowed_models"] = json.loads(updated.pop("allowed_models_json"))
        updated["allowed_resources"] = json.loads(updated.pop("allowed_resources_json", '["*"]'))
        updated["allowed_ips"] = json.loads(updated.pop("allowed_ips_json"))
        return updated

    @app.post("/api/v1/principals/{principal_id}/offboard")
    def offboard_principal_api(principal_id: str, req: PrincipalOffboardRequest) -> dict[str, Any]:
        try:
            return ctx().ecosystem.offboard_principal(principal_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- 4. Local AI Radar, 5D Security Scanner & Encrypted Git-Like Multi-Version Vault ---
    @app.post("/api/v1/local/scan")
    def scan_local_foundry_env(req: LocalScanRequest) -> dict[str, Any]:
        return local_vault.run_security_scan(scope=req.scan_scope, custom_path=req.custom_path)

    @app.post("/api/v1/local/harden")
    def harden_local_foundry_env(req: LocalHardenRequest) -> dict[str, Any]:
        b = ctx()
        replacement_vk = "fg-vk-preview-local-proxy"
        if not req.preview_only:
            replacement_vk = b.db.ensure_service_bridge_principal("local-harden")
            b.db.log_ops_reach(channel="local_vault", template_key="harden_secrets", saved_seconds_est=240, acted=True)
        return local_vault.harden_with_vault(
            scope=req.scan_scope,
            custom_path=req.custom_path,
            finding_ids=req.finding_ids or None,
            preview_only=req.preview_only,
            commit_label=req.commit_label,
            replacement_virtual_key=replacement_vk,
        )

    @app.get("/api/v1/local/vault")
    def list_vault_versions() -> dict[str, Any]:
        return {"versions": local_vault.list_versions()}

    @app.post("/api/v1/local/vault/rollback")
    def rollback_vault_version(req: VaultRollbackRequest) -> dict[str, Any]:
        try:
            return local_vault.rollback_version(req.version_id, file_path=req.file_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- 5. Idempotent Gateway Bootstrapper, WYSIWYG Previewer, Channel Sync, Archive & Delete ---
    @app.get("/api/v1/gateways")
    def list_gateways(include_archived: bool = True) -> dict[str, Any]:
        b = ctx()
        poll_statuses = dict(b.db.get_setting("gateway_poll_status") or {})
        state_base = Path(b.db.db_path).resolve().parent if b.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        with b.db.connect() as conn:
            # Read-only status hint: local provisioned gateways whose last poll hit ConnectError (e.g. during bridge
            # isolation) but whose compose dir still exists are REPORTED as `local_compose_present` — GET never mutates
            # `archived_at` or persisted poll status (use POST /gateways/{id}/unarchive or /probe explicitly).
            raw_heal = conn.execute(
                "SELECT id, engine, port, target_type, action, archived_at FROM gateway_nodes WHERE target_type = 'local' AND action NOT IN ('dry_run_prepared', 'provision_failed')"
            ).fetchall()
            compose_present_hint: set[str] = set()
            for hr in raw_heal:
                hid = str(hr["id"])
                hst = str((poll_statuses.get(hid) or {}).get("status") or "")
                if "ConnectError" in hst:
                    try:
                        ld = b.azure_ctl._resolve_local_gateway_dir(str(hr["engine"]), int(hr["port"]), state_base)
                        if (ld / "docker-compose.yml").is_file():
                            compose_present_hint.add(hid)
                    except Exception:
                        pass
            rows = conn.execute(
                """
                SELECT g.*,
                       CASE WHEN COALESCE(c.admin_key, '') != '' THEN 1 ELSE 0 END AS has_admin_key,
                       COALESCE(c.callback_url, '') AS callback_url,
                       c.last_polled_at,
                       COALESCE(c.ingested_count, 0) AS ingested_count
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
                ORDER BY g.last_checked_at DESC
                """
            ).fetchall()
            active_items = []
            archived_items = []
            for r in rows:
                d = dict(r)
                ps = poll_statuses.get(d["id"], {})
                default_st = (
                    "provisioning: 正在后台部署..."
                    if d.get("action") == "provisioning_async"
                    else ("dry_run_preview" if d.get("action") == "dry_run_prepared" else ("ready" if d.get("has_admin_key") else "missing_admin_key"))
                )
                d["last_poll_status"] = ps.get("status", default_st)
                d["local_compose_present"] = d["id"] in compose_present_hint
                up_res_list = b.azure_ctl.parse_gateway_selected_resources(
                    str(d.get("upstream_resources_json") or ""),
                    str(d.get("upstream_resource_name") or ""),
                )
                d["upstream_resources"] = up_res_list
                d["is_auto_all_resources"] = len(up_res_list) == 0
                bound = b.azure_ctl.resolve_gateway_bound_models(
                    str(d.get("upstream_resource_name") or ""),
                    str(d.get("upstream_resources_json") or ""),
                )
                d["bound_models"] = bound
                d["recommended_test_model"] = next(
                    (m["deployment_name"] for m in bound if m["is_chat"]),
                    bound[0]["deployment_name"] if bound else "gpt-5.4",
                )
                if d.get("archived_at"):
                    if include_archived:
                        archived_items.append(d)
                else:
                    active_items.append(d)
        return {
            "items": active_items,
            "archived_items": archived_items,
            "counts": {"active": len(active_items), "archived": len(archived_items)},
        }

    @app.post("/api/v1/gateways/preview")
    def preview_gateway_bootstrap(req: GatewayBootstrapRequest) -> dict[str, Any]:
        return ctx().azure_ctl.preview_gateway_manifests(req)

    @app.post("/api/v1/gateways/bootstrap")
    def bootstrap_gateway(req: GatewayBootstrapRequest) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.bootstrap_gateway_node(req)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/sync-channels")
    def sync_gateway_channels(node_id: str) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.sync_channels_to_gateway(node_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/v1/gateways/{node_id}/upstream-resources")
    def update_gateway_upstream_resources_api(
        node_id: str,
        req: GatewayUpstreamResourcesUpdateRequest,
    ) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.update_gateway_upstream_resources(node_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/gateways/{node_id}/credentials")
    def get_gateway_node_credentials_api(node_id: str, response: Response, masked: bool = False) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return ctx().azure_ctl.get_gateway_credentials(node_id, reveal_raw=not masked)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/reconcile-root-password")
    def reconcile_gateway_root_password_api(
        node_id: str,
        response: Response,
        req: GatewayRootPasswordReconcileRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        """Explicit (admin, mutating) replacement for the old GET /credentials self-heal side effect."""
        response.headers["Cache-Control"] = "no-store"
        azure_ctl = ctx().azure_ctl
        if not hasattr(azure_ctl, "reconcile_gateway_root_password"):
            raise HTTPException(status_code=501, detail="reconcile_gateway_root_password is not available in this build")
        try:
            return azure_ctl.reconcile_gateway_root_password(node_id, force=bool(req.force) if req else False)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/rotate-keys")
    def rotate_gateway_node_keys_api(node_id: str, req: GatewayRotateKeysRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return ctx().azure_ctl.rotate_gateway_keys(node_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/test-inference")
    def test_gateway_node_inference_api(node_id: str, req: GatewayTestInferenceRequest) -> dict[str, Any]:
        b = ctx()
        try:
            res = b.azure_ctl.test_gateway_inference(node_id, req)
            if res.get("ok"):
                try:
                    b.collector.poll_external_gateways(target_node_id=node_id)
                except Exception:
                    pass
            return res
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/probe")
    def probe_gateway_node(node_id: str) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.probe_gateway_health(node_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/archive")
    def archive_gateway_node_api(node_id: str) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.archive_gateway_node(node_id, archived=True)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/{node_id}/unarchive")
    def unarchive_gateway_node_api(node_id: str) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.archive_gateway_node(node_id, archived=False)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/archive-unreachable")
    def archive_unreachable_gateway_nodes_api() -> dict[str, Any]:
        return ctx().azure_ctl.archive_unreachable_gateways()

    @app.delete("/api/v1/gateways/{node_id}")
    def delete_gateway_node_api(
        node_id: str,
        teardown_mode: str = Query(default="stop_containers", pattern="^(db_only|stop_containers|purge_volumes_and_secrets)$"),
    ) -> dict[str, Any]:
        try:
            return ctx().azure_ctl.delete_gateway_node(node_id, teardown_mode=teardown_mode)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/gateways/poll")
    def poll_external_gateway_logs(node_id: str | None = None) -> dict[str, Any]:
        return ctx().collector.poll_external_gateways(target_node_id=node_id)

    # --- 6. Codex Fleet Config, Idempotent Multi-Device Sync & Lossless Diff Simulator ---
    def _load_codex_sync_module() -> Any:
        sync_script = Path(__file__).resolve().parents[3] / "packages" / "codex-sync" / "foundry-codex-sync.py"
        spec = importlib.util.spec_from_file_location("foundry_codex_sync", str(sync_script))
        if not spec or not spec.loader:
            raise RuntimeError("Unable to load foundry-codex-sync.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["foundry_codex_sync"] = mod
        spec.loader.exec_module(mod)
        return mod

    def _sandbox_codex_home() -> Path:
        return state_dir / "codex-sandbox"

    @app.get("/api/v1/codex/fleet")
    def get_codex_fleet() -> dict[str, Any]:
        return ctx().db.get_setting("codex_fleet")

    @app.put("/api/v1/codex/fleet")
    def update_codex_fleet(req: CodexFleetConfigUpdate) -> dict[str, Any]:
        b = ctx()
        current = b.db.get_setting("codex_fleet")
        next_rev = int(current.get("revision", 1)) + 1
        updated = {
            "provider_id": req.provider_id,
            "provider_name": req.provider_name,
            "model": req.model,
            "reasoning_effort": req.reasoning_effort,
            "base_url": req.base_url,
            "env_key": "AZURE_API_KEY",
            "wire_api": req.wire_api,
            "multi_agent": req.multi_agent,
            "revision": next_rev,
            "updated_at": utc_now_iso(),
        }
        b.db.set_setting("codex_fleet", updated)
        return updated

    @app.get("/api/v1/codex/profile")
    def get_codex_user_profile(email: str | None = None, preview_only: bool = False) -> dict[str, Any]:
        """
        Idempotent Multi-Device Codex Profile:
          - preview_only=True: 100% read-only; returns masked key, full merged TOML & unified diff!
          - preview_only=False: returns stable EnvelopeCipher-backed Virtual Key so Laptop A & DevBox B share the same key without killing each other!
        """
        b = ctx()
        fleet = b.db.get_setting("codex_fleet")
        with b.db.connect() as conn:
            if email:
                p = conn.execute("SELECT * FROM principals WHERE email = ?", (email,)).fetchone()
            else:
                p = conn.execute("SELECT * FROM principals WHERE status = 'active' LIMIT 1").fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="No matching active principal found for Codex profile")
        allowed_models = json.loads(p["allowed_models_json"])
        effective_model = (
            fleet["model"]
            if ("*" in allowed_models or fleet["model"] in allowed_models)
            else (allowed_models[0] if allowed_models else fleet["model"])
        )

        if preview_only:
            mod = _load_codex_sync_module()
            sb_cfg = _sandbox_codex_home() / ".codex" / "config.toml"
            existing_toml = sb_cfg.read_text(encoding="utf-8", errors="ignore") if sb_cfg.exists() else ""
            merged_prof = {**fleet, "principal_email": p["email"], "model": effective_model}
            rendered_toml = mod.render_codex_toml(merged_prof, existing_toml=existing_toml)
            u_diff = "".join(
                difflib.unified_diff(
                    existing_toml.splitlines(keepends=True),
                    rendered_toml.splitlines(keepends=True),
                    fromfile="a/.codex/config.toml",
                    tofile="b/.codex/config.toml",
                )
            )
            return {
                **merged_prof,
                "api_key": p["virtual_key_masked"],
                "rendered_toml": rendered_toml,
                "shell_export_preview": f'export {fleet.get("env_key", "AZURE_API_KEY")}="{p["virtual_key_masked"]}"',
                "unified_diff": u_diff,
            }

        sync_keys = dict(b.db.get_setting("codex_sync_keys") or {})
        enc_vk = sync_keys.get(p["id"], "")
        dec_vk = b.db.decrypt_secret(enc_vk) if enc_vk else ""
        is_builtin_ch = (str(p["target_channel"] or "builtin") if "target_channel" in p.keys() else "builtin") == "builtin"
        if not dec_vk or (is_builtin_ch and hash_virtual_key(dec_vk) != (p["virtual_key_hash"] or "")):
            rotated = b.db.rotate_principal_virtual_key(p["id"], grace_hours=24)
            dec_vk = rotated["one_time_virtual_key"]
            sync_keys[p["id"]] = b.db.encrypt_secret(dec_vk)
            b.db.set_setting("codex_sync_keys", sync_keys)

        return {
            **fleet,
            "principal_email": p["email"],
            "model": effective_model,
            "api_key": dec_vk,
        }

    @app.post("/api/v1/codex/sandbox-sync")
    def sandbox_sync_codex(email: str | None = None) -> dict[str, Any]:
        mod = _load_codex_sync_module()
        prof = get_codex_user_profile(email=email, preview_only=False)
        sb_home = _sandbox_codex_home()
        res = mod.apply_codex_profile(prof, home_dir=sb_home, apply_os_env=False)
        ctx().db.log_ops_reach(channel="codex_sync", template_key="sandbox_sync", saved_seconds_est=120, acted=True)
        return {**res, "snapshots": mod.list_snapshots(sb_home)}

    @app.post("/api/v1/codex/sandbox-rollback")
    def sandbox_rollback_codex(snapshot_id: str | None = None) -> dict[str, Any]:
        mod = _load_codex_sync_module()
        sb_home = _sandbox_codex_home()
        try:
            res = mod.rollback_snapshot(sb_home, snapshot_id=snapshot_id, apply_os_env=False)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {**res, "snapshots": mod.list_snapshots(sb_home)}

    # --- 7. Guardrail Alert Rules, Masked Channels & Alert Ack ---
    @app.get("/api/v1/alerts")
    def get_alerts_and_rules() -> dict[str, Any]:
        b = ctx()
        b.alerts.apply_retention_sweep()

        def _enrich_alert(row_obj: Any) -> dict[str, Any]:
            d = dict(row_obj)
            ch_disp = json.loads(d["channels_dispatched_json"])
            p_prev = json.loads(d["payload_preview_json"])
            badge = AlertAndGuardrailEngine.summarize_delivery_badge(ch_disp, p_prev)
            return {
                **d,
                "channels_dispatched": ch_disp,
                "payload_preview": p_prev,
                "delivery_state": badge["state"],
                "delivery_label": badge["label"],
            }

        with b.db.connect() as conn:
            rules = [{**dict(r), "channels": json.loads(r["channels_json"])} for r in conn.execute("SELECT * FROM alert_rules").fetchall()]
            events = [
                _enrich_alert(e)
                for e in conn.execute(
                    "SELECT * FROM alert_events WHERE COALESCE(archived_at, '') = '' ORDER BY created_at DESC, rowid DESC LIMIT 50"
                ).fetchall()
            ]
            archived_events = [
                _enrich_alert(e)
                for e in conn.execute(
                    "SELECT * FROM alert_events WHERE COALESCE(archived_at, '') != '' ORDER BY archived_at DESC, rowid DESC LIMIT 50"
                ).fetchall()
            ]
            active_total = int(
                conn.execute("SELECT COUNT(*) AS cnt FROM alert_events WHERE COALESCE(archived_at, '') = ''").fetchone()["cnt"]
            )
            archived_total = int(
                conn.execute("SELECT COUNT(*) AS cnt FROM alert_events WHERE COALESCE(archived_at, '') != ''").fetchone()["cnt"]
            )
        raw_ch = dict(b.db.get_setting("notification_channels"))
        masked_ch = {
            **raw_ch,
            "has_teams_webhook": bool(raw_ch.get("teams_webhook_url")),
            "has_sms_webhook": bool(raw_ch.get("sms_webhook_url")),
            "has_smtp_password": bool(raw_ch.get("smtp_password")),
            "teams_webhook_url": mask_webhook_url(str(raw_ch.get("teams_webhook_url") or "")),
            "sms_webhook_url": mask_webhook_url(str(raw_ch.get("sms_webhook_url") or "")),
            "smtp_password": "••••••••" if raw_ch.get("smtp_password") else "",
        }
        return {
            "rules": rules,
            "events": events,
            "archived_events": archived_events,
            "counts": {"active": active_total, "archived": archived_total},
            "retention_policy": b.db.get_setting("alert_retention_policy") or {},
            "channels_config": masked_ch,
            "governance_stage": b.db.get_setting("governance_stage"),
        }

    @app.put("/api/v1/alerts/retention")
    def update_alert_retention_policy(req: AlertRetentionPolicyUpdate) -> dict[str, Any]:
        b = ctx()
        payload = {**req.model_dump(), "updated_at": utc_now_iso()}
        b.db.set_setting("alert_retention_policy", payload)
        sweep = b.alerts.apply_retention_sweep()
        return {"policy": payload, "sweep": sweep}

    @app.put("/api/v1/alerts/channels")
    def update_alert_channels(cfg: NotificationChannelConfig) -> dict[str, Any]:
        prev = ctx().db.get_setting("notification_channels")
        merged = cfg.model_dump()
        if "••••" in merged["teams_webhook_url"] and prev.get("teams_webhook_url"):
            merged["teams_webhook_url"] = prev["teams_webhook_url"]
        if "••••" in merged["sms_webhook_url"] and prev.get("sms_webhook_url"):
            merged["sms_webhook_url"] = prev["sms_webhook_url"]
        if merged["smtp_password"] in ("", "••••••••") and prev.get("smtp_password"):
            merged["smtp_password"] = prev["smtp_password"]
        ctx().db.set_setting("notification_channels", merged)
        return {
            **merged,
            "has_smtp_password": bool(merged.get("smtp_password")),
            "smtp_password": "••••••••" if merged.get("smtp_password") else "",
            "teams_webhook_url": mask_webhook_url(merged["teams_webhook_url"]),
            "sms_webhook_url": mask_webhook_url(merged["sms_webhook_url"]),
        }

    @app.post("/api/v1/alerts/{alert_id}/ack")
    def acknowledge_alert_event(alert_id: str, archive: bool | None = None) -> dict[str, Any]:
        try:
            return ctx().alerts.acknowledge_alert(alert_id, archive=archive)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/alerts/{alert_id}/unarchive")
    def unarchive_alert_event(alert_id: str) -> dict[str, Any]:
        try:
            return ctx().alerts.unarchive_alert(alert_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/alerts/archive-all")
    def archive_all_active_alert_events() -> dict[str, Any]:
        return ctx().alerts.archive_all_active_alerts()

    @app.delete("/api/v1/alerts/archived")
    def purge_archived_alert_events(older_than_days: int = Query(default=0, ge=0, le=3650)) -> dict[str, Any]:
        return ctx().alerts.purge_archived_alerts(older_than_days=older_than_days)

    @app.post("/api/v1/alerts/rules")
    def upsert_alert_rule(req: AlertRuleUpdateRequest) -> dict[str, Any]:
        rule_id = req.rule_id or f"rule-{secrets.token_hex(4)}"
        with ctx().db.connect() as conn:
            conn.execute(
                """
                INSERT INTO alert_rules (
                    id, name, metric_type, threshold, window_minutes,
                    channels_json, auto_freeze, auto_rotate_keys, enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    metric_type = excluded.metric_type,
                    threshold = excluded.threshold,
                    window_minutes = excluded.window_minutes,
                    channels_json = excluded.channels_json,
                    auto_freeze = excluded.auto_freeze,
                    auto_rotate_keys = excluded.auto_rotate_keys,
                    enabled = excluded.enabled
                """,
                (
                    rule_id,
                    req.name,
                    req.metric_type,
                    req.threshold,
                    req.window_minutes,
                    json.dumps(req.channels),
                    1 if req.auto_freeze else 0,
                    1 if req.auto_rotate_keys else 0,
                    1 if req.enabled else 0,
                ),
            )
        return {"id": rule_id, **req.model_dump()}

    @app.post("/api/v1/alerts/test")
    def send_test_alert(channel: str = Query(default="all", pattern="^(all|teams|email|sms)$")) -> dict[str, Any]:
        selected_channels = ["teams", "sms", "email"] if channel == "all" else [channel]
        return ctx().alerts.dispatch_alert(
            rule_name="Connectivity Verification",
            severity="warning",
            title=f"Foundry Guard 告警通道连通性测试 ({channel.upper()})",
            detail="验证 Microsoft Teams Adaptive Card、SMTP 邮件服务与短信网关投递状态。",
            principal_email="canary-sim@sandbox.local",
            channels=selected_channels,
            auto_action_taken="connectivity_probe_ok",
            dedup_window_minutes=0,
        )

    # --- 8. Foundry Voice Copilot + Interactive Menu Execution ---
    @app.post("/api/v1/voice/realtime-session")
    def create_voice_realtime_session() -> dict[str, Any]:
        return ctx().voice.negotiate_realtime_session()

    @app.post("/api/v1/voice/command")
    def process_voice_command(req: VoiceCommandRequest) -> dict[str, Any]:
        return ctx().voice.plan_or_execute_command(req)

    @app.post("/api/v1/voice/execute-plan")
    def execute_voice_blueprint(req: BlueprintExecuteRequest, request: Request) -> dict[str, Any]:
        # Audit identity comes from the authenticated console session when available (client value is only a fallback
        # for loopback/no-auth dev mode).
        sess = _resolve_console_session(request)
        confirmed_by = str(sess["email"]) if sess and sess.get("email") else req.confirmed_by
        try:
            return ctx().voice.execute_blueprint(req.blueprint_id, confirmed_by, override_params=req.override_params)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- 8B. v6.1 Universal AI Coding Harnesses, Unified JML Roster, 2-Phase Onboarding, `/me` 5W1H & AI Sentinel ---
    def _require_employee_principal(request: Request) -> dict[str, Any]:
        raw_tok = (
            request.headers.get("X-FG-Me-Token", "")
            or request.headers.get("Authorization", "").replace("Bearer ", "")
        ).strip()
        if not raw_tok:
            raise HTTPException(status_code=401, detail="Personal session or sub-key required")
        p = ctx().ecosystem.resolve_me_principal(raw_tok)
        if not p or int(p.get("is_system_bridge") or 0) == 1:
            raise HTTPException(status_code=401, detail="Invalid or expired personal session / sub-key")
        if str(p.get("subject_type") or "") == "ci_bot":
            raise HTTPException(status_code=403, detail="CI/CD service principal is not permitted to use interactive /me portal")
        if p.get("status") != "active":
            raise HTTPException(status_code=403, detail=f"Account is currently {p.get('status')}")
        if p.get("expires_at") and str(p["expires_at"]) <= utc_now_iso():
            raise HTTPException(status_code=403, detail="Temporary access lease expired")
        return p

    @app.get("/api/v1/discovery/manifest")
    def get_public_discovery_manifest_api(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        req_origin = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        return ctx().ecosystem.get_discovery_manifest(request_origin=req_origin)

    @app.get("/api/v1/system/gateway-domain")
    def get_gateway_domain_config_api(request: Request) -> dict[str, Any]:
        req_origin = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        return ctx().ecosystem.get_gateway_domain_config(request_origin=req_origin)

    @app.put("/api/v1/system/gateway-domain")
    def update_gateway_domain_config_api(req: GatewayDomainConfigRequest) -> dict[str, Any]:
        try:
            return ctx().ecosystem.update_gateway_domain_config(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/system/migration-readiness")
    def get_server_migration_readiness_api() -> dict[str, Any]:
        return ctx().ecosystem.get_server_migration_readiness()

    @app.get("/api/v1/system/deployment-status")
    def get_deployment_status_api(
        response: Response,
        force_refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return ctx().deploy_truth.get_deployment_status(force_refresh=force_refresh)

    @app.post("/api/v1/system/deployment-action")
    def trigger_deployment_action_api(req: DeploymentActionRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return ctx().deploy_truth.trigger_action(req.action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/system/appliance-kit-meta")
    def get_appliance_kit_meta_api(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        fwd_proto = (request.headers.get("X-Forwarded-Proto") or request.url.scheme or "http").split(",")[0].strip()
        fwd_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc or "").split(",")[0].strip()
        origin = f"{fwd_proto}://{fwd_host}" if fwd_host else ""
        return live_bundle.appliance.get_kit_metadata(request_origin=origin)

    @app.get("/api/v1/system/appliance-kit.tar.gz")
    def download_appliance_kit_admin_api(channel: str = Query(default="pinned")) -> Response:
        if not live_bundle.appliance.get_kit_metadata()["can_distribute_kit"]:
            raise HTTPException(status_code=403, detail="Customer appliance role hides downstream kit distribution")
        tar_bytes, fname, sha256_hex = live_bundle.appliance.build_clean_room_kit_tar_gz(channel=channel)
        return Response(
            content=tar_bytes,
            media_type="application/gzip",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "Cache-Control": "no-store",
                "X-FG-Kit-SHA256": sha256_hex,
            },
        )

    @app.post("/api/v1/system/appliance-kit-lease")
    def mint_appliance_kit_lease_api(request: Request, req: ApplianceKitLeaseRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        fwd_proto = (request.headers.get("X-Forwarded-Proto") or request.url.scheme or "http").split(",")[0].strip()
        fwd_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc or "").split(",")[0].strip()
        origin = req.public_origin.strip() or (f"{fwd_proto}://{fwd_host}" if fwd_host else "")
        try:
            return live_bundle.appliance.mint_install_lease(
                public_origin=origin,
                channel=req.channel,
                ttl_minutes=req.ttl_minutes,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/public/appliance-install.sh")
    def public_appliance_install_sh_api(request: Request, token: str = Query(..., min_length=16)) -> PlainTextResponse:
        fwd_proto = (request.headers.get("X-Forwarded-Proto") or request.url.scheme or "http").split(",")[0].strip()
        fwd_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc or "127.0.0.1:8787").split(",")[0].strip()
        origin = f"{fwd_proto}://{fwd_host}"
        try:
            script_txt = live_bundle.appliance.render_public_install_script(token, origin)
            return PlainTextResponse(content=script_txt, headers={"Cache-Control": "no-store"})
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/v1/public/appliance-kit.tar.gz")
    def public_appliance_kit_tar_api(token: str = Query(..., min_length=16)) -> Response:
        try:
            channel = live_bundle.appliance.verify_install_lease_token(token)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        tar_bytes, fname, sha256_hex = live_bundle.appliance.build_clean_room_kit_tar_gz(channel=channel)
        return Response(
            content=tar_bytes,
            media_type="application/gzip",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "Cache-Control": "no-store",
                "X-FG-Kit-SHA256": sha256_hex,
            },
        )

    @app.get("/api/v1/system/support-bundle.json")
    def download_redacted_support_bundle_api(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return ctx().appliance.build_redacted_support_bundle()

    @app.post("/api/v1/jml/verify-guardrails")
    async def verify_negative_guardrails_api() -> dict[str, Any]:
        """
        4-Gate Automated Negative Governance Verification:
        Mints a short-lived isolated drill principal (`rpm_limit=1`, `allowed_models=['gpt-5.4']`, `max_context_tokens=4096`),
        verifies Model ACL (403), Context Cap (400), Rate Limit (429), and Suspended/Revoked Key (401/403), then cleans up!
        """
        b = ctx()
        drill_id = f"usr-drill-{secrets.token_hex(4)}"
        drill_email = f"guardrail-drill-{secrets.token_hex(3)}@drill.foundry-guard.internal"
        drill_vk = f"fg-vk-drill-{secrets.token_hex(12)}"
        now_iso = utc_now_iso()

        async def _invoke_proxy(vk: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            raw_body = json.dumps(payload).encode("utf-8")
            sent = False

            async def _receive() -> dict[str, Any]:
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw_body, "more_body": False}
                return {"type": "http.disconnect"}

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/v1/responses",
                "raw_path": b"/v1/responses",
                "query_string": b"",
                "headers": [
                    (b"authorization", f"Bearer {vk}".encode("utf-8")),
                    (b"content-type", b"application/json"),
                    (b"x-fg-dry-run", b"true"),
                    (b"user-agent", b"fg-guardrail-verifier/6.2"),
                ],
                "client": ("127.0.0.1", 0),
                "server": ("127.0.0.1", 8787),
            }
            req_obj = Request(scope, _receive)
            resp_obj = await b.proxy.handle_request(req_obj, wire_api="responses")
            body_obj: dict[str, Any] = {}
            if isinstance(resp_obj, JSONResponse):
                try:
                    body_obj = json.loads(bytes(resp_obj.body).decode("utf-8"))
                except Exception:
                    body_obj = {}
            return int(resp_obj.status_code), body_obj

        try:
            with b.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO principals (
                        id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                        allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit,
                        daily_budget_usd, allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                        is_system_bridge, policy_template_id, subject_type, max_context_tokens, onboarding_state
                    ) VALUES (?, ?, 'Guardrail Drill', '__drill__', 'developer', 'entra_rbac', '', 'fg-vk-drill••••', '[]', ?, '["*"]', 1, 50000, 5.0, '[]', 'active', ?, ?, 20.0, 1, 'tpl-intern', 'drill', 4096, 'active')
                    """,
                    (drill_id, drill_email, json.dumps(["gpt-5.4"]), now_iso, hash_virtual_key(drill_vk)),
                )

            # Gate 1: Unpermitted model (`gpt-6.2-astra` when only `gpt-5.4` is granted) -> 403 `model_not_permitted`
            s_model, b_model = await _invoke_proxy(drill_vk, {"model": "gpt-6.2-astra", "input": "ping"})
            ok_model = s_model == 403 and (b_model.get("error") or {}).get("code") == "model_not_permitted"

            # Gate 2: Context window cap (`>4096` tokens) -> 400 `context_length_exceeded_by_policy`
            s_ctx, b_ctx = await _invoke_proxy(drill_vk, {"model": "gpt-5.4", "input": "hello world " * 2000})
            ok_ctx = s_ctx == 400 and (b_ctx.get("error") or {}).get("code") == "context_length_exceeded_by_policy"

            # Gate 3: RPM Rate Limit (`rpm_limit=1`: 1st allowed call -> 200, 2nd immediate call -> 429 `rate_limit_exceeded`)
            s_ok1, _ = await _invoke_proxy(drill_vk, {"model": "gpt-5.4", "input": "ok"})
            s_rpm, b_rpm = await _invoke_proxy(drill_vk, {"model": "gpt-5.4", "input": "second burst"})
            ok_rpm = s_ok1 == 200 and s_rpm == 429 and (b_rpm.get("error") or {}).get("code") == "rate_limit_exceeded"

            # Gate 4: Disabled / Suspended Key -> 401 or 403
            with b.db.connect() as conn:
                conn.execute("UPDATE principals SET status = 'suspended' WHERE id = ?", (drill_id,))
            s_dis, _ = await _invoke_proxy(drill_vk, {"model": "gpt-5.4", "input": "after suspend"})
            ok_dis = s_dis in (401, 403)

            all_passed = bool(ok_model and ok_ctx and ok_rpm and ok_dis)
            return {
                "all_passed": all_passed,
                "verified_at": utc_now_iso(),
                "gates": [
                    {"gate": "model_acl_restriction", "expected_http": 403, "actual_http": s_model, "passed": ok_model},
                    {"gate": "context_cap_guardrail", "expected_http": 400, "actual_http": s_ctx, "passed": ok_ctx},
                    {"gate": "rpm_sliding_window_limit", "expected_http": 429, "actual_http": s_rpm, "passed": ok_rpm},
                    {"gate": "disabled_key_rejection", "expected_http": 401, "actual_http": s_dis, "passed": ok_dis},
                ],
            }
        finally:
            with b.db.connect() as conn:
                conn.execute("DELETE FROM request_ledger WHERE principal_email = ?", (drill_email,))
                conn.execute("DELETE FROM alert_events WHERE detail LIKE ?", (f"%{drill_email}%",))
                conn.execute("DELETE FROM principals WHERE id = ?", (drill_id,))

    @app.get("/api/v1/jml/roster")
    def get_jml_roster_api() -> dict[str, Any]:
        return ctx().ecosystem.list_jml_roster()

    @app.put("/api/v1/jml/team-quotas")
    def upsert_team_quota_api(req: TeamQuotaUpsertRequest) -> dict[str, Any]:
        return ctx().ecosystem.upsert_team_quota(req)

    @app.post("/api/v1/jml/burst-grants/{grant_id}/decide")
    def decide_burst_grant_api(grant_id: str, req: BurstGrantDecisionRequest) -> dict[str, Any]:
        try:
            return ctx().ecosystem.decide_burst_grant(grant_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/jml/devices/{device_id}/commands")
    def admin_enqueue_device_command_api(device_id: str, req: DeviceCommandCreateRequest) -> dict[str, Any]:
        b = ctx()
        with b.db.connect() as conn:
            d_row = conn.execute(
                "SELECT principal_id FROM principal_devices WHERE device_id = ? AND status = 'active' LIMIT 1",
                (device_id,),
            ).fetchone()
        if not d_row:
            raise HTTPException(status_code=404, detail=f"Active device '{device_id}' not found")
        try:
            return b.ecosystem.enqueue_device_command(
                principal_id=str(d_row["principal_id"]),
                device_id=device_id,
                req=req,
                requested_by="admin_console",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/admin/me-preview/{principal_id}")
    def admin_preview_employee_me_dashboard_api(principal_id: str, response: Response, window_hours: int = 168) -> dict[str, Any]:
        """Zero-Key Admin Read-Only Preview: lets IT Admin inspect any employee's `/me` 5W1H view without knowing their plaintext `fg-vk-*`!"""
        response.headers["Cache-Control"] = "no-store"
        b = ctx()
        with b.db.connect() as conn:
            row = conn.execute("SELECT * FROM principals WHERE id = ? AND COALESCE(is_system_bridge, 0) = 0", (principal_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Employee principal not found")
        return b.ecosystem.get_personal_5w1h_dashboard(dict(row), window_hours=window_hours)

    @app.get("/api/v1/harnesses/catalog")
    def get_harnesses_catalog_api() -> dict[str, Any]:
        return ctx().ecosystem.list_harness_catalog()

    @app.post("/api/v1/harnesses/sync-config")
    def sync_harnesses_config_api(req: HarnessSyncConfigRequest) -> dict[str, Any]:
        try:
            return ctx().ecosystem.sync_harness_configs(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/harnesses/install-plan")
    def build_harnesses_install_plan_api(req: HarnessInstallPlanRequest) -> dict[str, Any]:
        return ctx().ecosystem.build_install_plan(req)

    @app.get("/api/v1/onboarding/links")
    def list_onboarding_links_api(include_revoked: bool = False) -> dict[str, Any]:
        return {"items": ctx().ecosystem.list_onboarding_links(include_revoked=include_revoked)}

    @app.post("/api/v1/onboarding/links")
    def create_onboarding_link_api(req: OnboardingLinkCreateRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return ctx().ecosystem.create_onboarding_link(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/v1/onboarding/links/{link_id}")
    def revoke_onboarding_link_api(link_id: str) -> dict[str, Any]:
        return ctx().ecosystem.revoke_onboarding_link(link_id)

    @app.get("/api/v1/onboarding/verify")
    def verify_onboarding_token_api(token: str = Query(..., min_length=8)) -> dict[str, Any]:
        try:
            return ctx().ecosystem.verify_onboarding_token(token)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/onboarding/redeem", response_model=None)
    def redeem_onboarding_token_api(req: OnboardingRedeemRequest, request: Request, response: Response) -> Any:
        response.headers["Cache-Control"] = "no-store"
        b = ctx()
        try:
            if access_configured():
                link_email = str(b.ecosystem._validate_raw_join_token(req.token).get("email") or "")
                ok, _claims = access_email_matches(request, link_email)
                if not ok:
                    return _access_identity_mismatch_response("请使用受邀邮箱登录 Cloudflare Access 后再激活此链接")
            return b.ecosystem.redeem_onboarding_token(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/onboarding/bootstrap.sh")
    def render_onboarding_bootstrap_script_api(request: Request, code: str = Query(..., min_length=8)) -> PlainTextResponse:
        base_u = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        try:
            txt = ctx().ecosystem.consume_and_render_bootstrap_script(code, public_base_url=base_u)
            return PlainTextResponse(content=txt, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/onboarding/bootstrap.ps1")
    def render_onboarding_windows_ps1_api(request: Request, code: str = Query(..., min_length=8)) -> PlainTextResponse:
        base_u = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        try:
            txt = ctx().ecosystem.render_windows_bootstrap_ps1(code, public_base_url=base_u)
            return PlainTextResponse(content=txt, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/onboarding/lease")
    def lease_onboarding_credentials_api(request: Request, req: OnboardingLeaseRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        b = ctx()
        base_u = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        try:
            return b.ecosystem.lease_bootstrap_credentials(req, public_base_url=base_u)
        except PermissionError as exc:
            b.sentinel.record_event(
                layer="L1_BEHAVIOR",
                event_type="bootstrap_cross_device_replay",
                severity="high",
                source_ip=b.proxy._extract_client_ip(request),
                endpoint="/api/v1/onboarding/lease",
                user_agent=request.headers.get("User-Agent", ""),
                detail=str(exc),
            )
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/onboarding/ack")
    def ack_onboarding_completion_api(req: OnboardingAckRequest) -> dict[str, Any]:
        try:
            return ctx().ecosystem.ack_bootstrap_completion(req)
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/me/login")
    def login_employee_me_portal_api(req: MeLoginRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return ctx().ecosystem.login_me_portal_with_key(req.virtual_key)
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @app.get("/api/v1/me/dashboard")
    def get_employee_personal_dashboard_api(request: Request, response: Response, window_hours: int = 168) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        return ctx().ecosystem.get_personal_5w1h_dashboard(p, window_hours=window_hours)

    @app.post("/api/v1/me/regenerate-bootstrap", response_model=None)
    def regenerate_employee_bootstrap_api(request: Request, req: MeBootstrapRegenRequest, response: Response) -> Any:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        # A bootstrap command leases the raw Virtual Key to a device -> require the verified Access identity.
        ok, _claims = access_email_matches(request, str(p.get("email") or ""))
        if not ok:
            return _access_identity_mismatch_response("请使用本人企业邮箱登录 Cloudflare Access 后再生成安装命令")
        base_u = req.public_base_url or (f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else "")
        req_copy = MeBootstrapRegenRequest(selected_harnesses=req.selected_harnesses, public_base_url=base_u)
        return ctx().ecosystem.regenerate_employee_bootstrap(p, req_copy)

    @app.get("/api/v1/me/client-manifest")
    def get_employee_client_manifest_api(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        base_u = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        return ctx().ecosystem.get_client_manifest(p, public_base_url=base_u)

    @app.get("/api/v1/me/codex-models.json")
    def get_employee_codex_model_catalog_api(request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        base_u = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        return ctx().ecosystem.get_client_manifest(p, public_base_url=base_u)["codex_model_catalog"]

    @app.post("/api/v1/me/posture-attestation")
    def upload_employee_client_posture_api(request: Request, req: MeClientPostureUploadRequest) -> dict[str, Any]:
        p = _require_employee_principal(request)
        return ctx().ecosystem.upload_client_posture(p, req)

    @app.post("/api/v1/me/device-heartbeat")
    def employee_device_heartbeat_api(request: Request, req: DeviceHeartbeatRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        return ctx().ecosystem.handle_device_heartbeat(p, req)

    @app.post("/api/v1/me/devices/{device_id}/commands")
    def employee_enqueue_device_command_api(
        device_id: str,
        request: Request,
        req: DeviceCommandCreateRequest,
        response: Response,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        try:
            return ctx().ecosystem.enqueue_device_command(
                principal_id=str(p["id"]),
                device_id=device_id,
                req=req,
                requested_by=str(p["email"]),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/me/device-commands/{command_id}/ack")
    def employee_ack_device_command_api(
        command_id: str,
        request: Request,
        req: DeviceCommandAckRequest,
        response: Response,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        p = _require_employee_principal(request)
        try:
            return ctx().ecosystem.ack_device_command(p, command_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/me/burst-grants")
    def create_employee_burst_grant_api(request: Request, req: BurstGrantCreateRequest) -> dict[str, Any]:
        p = _require_employee_principal(request)
        return ctx().ecosystem.request_burst_grant(p, req)

    @app.post("/api/v1/me/rotate-key", response_model=None)
    def rotate_employee_personal_key_api(request: Request, response: Response) -> Any:
        response.headers["Cache-Control"] = "no-store"
        b = ctx()
        p = _require_employee_principal(request)
        ok, _claims = access_email_matches(request, str(p.get("email") or ""))
        if not ok:
            return _access_identity_mismatch_response("请使用本人企业邮箱登录 Cloudflare Access 后再轮换密钥")
        rot = b.db.rotate_principal_virtual_key(str(p["id"]), grace_hours=24)
        new_vk = str(rot["one_time_virtual_key"])
        sync_keys = dict(b.db.get_setting("codex_sync_keys") or {})
        sync_keys[str(p["id"])] = b.db.encrypt_secret(new_vk)
        b.db.set_setting("codex_sync_keys", sync_keys)
        del new_vk
        me_sess = b.ecosystem.mint_me_portal_session(str(p["id"]))
        # The raw key is NEVER returned over HTTP here: it is delivered only to a device via the 30-minute,
        # device-bound bootstrap -> lease flow (`fgr_*` code) minted below.
        base_u = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else ""
        regen = b.ecosystem.regenerate_employee_bootstrap(
            {**p, "virtual_key_masked": rot["virtual_key_masked"]},
            MeBootstrapRegenRequest(public_base_url=base_u),
        )
        return {
            "principal_id": p["id"],
            "email": p["email"],
            "me_portal_session_token": me_sess,
            "virtual_key_masked": rot["virtual_key_masked"],
            "prev_key_expires_at": rot["grace_expires_at"],
            "bootstrap_command_macos_linux": regen["bootstrap_command_macos_linux"],
            "bootstrap_command_windows_ps1": regen["bootstrap_command_windows_ps1"],
            "expires_at": regen["expires_at"],
            "key_delivery": "device_bound_lease",
        }

    @app.post("/api/v1/me/security-checkup")
    def run_employee_security_checkup_api(request: Request, req: MeSecurityCheckupRequest) -> dict[str, Any]:
        b = ctx()
        p = _require_employee_principal(request)
        c_ip = b.proxy._extract_client_ip(request)
        is_local = c_ip in ("127.0.0.1", "::1", "testclient") and (request.url.hostname or "127.0.0.1") in ("127.0.0.1", "localhost", "testserver")
        try:
            return b.ecosystem.run_personal_security_checkup(p, req, is_localhost_caller=is_local)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/v1/sentinel/overview")
    def get_sentinel_overview_api() -> dict[str, Any]:
        return ctx().sentinel.get_dashboard_overview()

    @app.put("/api/v1/sentinel/policy")
    def update_sentinel_policy_api(req: SentinelPolicyUpdateRequest) -> dict[str, Any]:
        return ctx().sentinel.update_policy(req)

    @app.post("/api/v1/sentinel/analyze")
    def run_sentinel_l2_analysis_api(req: SentinelAnalyzeRequest) -> dict[str, Any]:
        return ctx().sentinel.run_l2_ai_threat_analysis(req)

    @app.post("/api/v1/sentinel/countermeasure")
    def apply_sentinel_countermeasure_api(req: SentinelCountermeasureRequest) -> dict[str, Any]:
        return ctx().sentinel.apply_countermeasure(req)

    @app.post("/api/v1/sentinel/simulate-attack")
    def simulate_sentinel_attack_api(req: SentinelSimulateAttackRequest) -> dict[str, Any]:
        return ctx().sentinel.simulate_ai_attack_drill(req)

    # Zero-False-Positive L1 Canary Honeypot Traps (Never touched by legitimate clients!)
    @app.get("/.env", include_in_schema=False, response_model=None)
    @app.get("/.git/config", include_in_schema=False, response_model=None)
    @app.get("/v1/admin/keys", include_in_schema=False, response_model=None)
    @app.get("/api/v1/debug/secrets", include_in_schema=False, response_model=None)
    def canary_honeypot_trap_endpoint(request: Request) -> PlainTextResponse | JSONResponse:
        b = ctx()
        c_ip = b.proxy._extract_client_ip(request)
        ua = request.headers.get("User-Agent", "")
        return b.sentinel.handle_canary_honeypot_hit(request.url.path, c_ip, ua)

    # --- 9. Production Full-Protocol Data-Plane Proxy (/v1/models, /responses, /chat/completions, /embeddings, /messages) ---
    @app.get("/v1/models", response_model=None)
    async def openai_list_models_proxy(request: Request) -> JSONResponse:
        return await ctx().proxy.handle_list_models(request)

    @app.post("/v1/responses", response_model=None)
    async def openai_responses_proxy(request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "responses")

    @app.post("/v1/chat/completions", response_model=None)
    async def openai_chat_proxy(request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "chat")

    @app.post("/v1/embeddings", response_model=None)
    async def openai_embeddings_proxy(request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "embeddings")

    @app.post("/v1/messages", response_model=None)
    async def anthropic_messages_proxy(request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "messages")

    # Anthropic Messages token counting + Claude Code "Microsoft Foundry" mode (`ANTHROPIC_FOUNDRY_BASE_URL=<origin>/anthropic`
    # -> client calls `<origin>/anthropic/v1/messages`). Registered BEFORE the `/v1/*` and `/res/*/v1/*` JSON 404 catch-alls.
    async def _count_tokens_dispatch(request: Request, pinned_resource: str | None) -> Any:
        proxy = ctx().proxy
        if not hasattr(proxy, "handle_count_tokens"):
            return JSONResponse(
                status_code=501,
                content={"type": "error", "error": {"type": "not_supported", "message": "count_tokens is not available in this build"}},
            )
        return await proxy.handle_count_tokens(request, pinned_resource=pinned_resource)

    @app.post("/v1/messages/count_tokens", response_model=None)
    async def anthropic_count_tokens_proxy(request: Request) -> Any:
        return await _count_tokens_dispatch(request, None)

    @app.post("/anthropic/v1/messages/count_tokens", response_model=None)
    async def foundry_anthropic_count_tokens_proxy(request: Request) -> Any:
        return await _count_tokens_dispatch(request, None)

    @app.post("/anthropic/v1/messages", response_model=None)
    async def foundry_anthropic_messages_proxy(request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "messages")

    @app.post("/res/{resource_name}/v1/messages/count_tokens", response_model=None)
    async def pinned_anthropic_count_tokens_proxy(resource_name: str, request: Request) -> Any:
        return await _count_tokens_dispatch(request, resource_name)

    @app.post("/res/{resource_name}/anthropic/v1/messages/count_tokens", response_model=None)
    async def pinned_foundry_anthropic_count_tokens_proxy(resource_name: str, request: Request) -> Any:
        return await _count_tokens_dispatch(request, resource_name)

    @app.post("/res/{resource_name}/anthropic/v1/messages", response_model=None)
    async def pinned_foundry_anthropic_messages_proxy(resource_name: str, request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "messages", resource_override=resource_name)

    @app.api_route("/anthropic/{unmatched_anthropic:path}", methods=["GET", "POST", "PUT", "DELETE"], response_model=None)
    async def unmatched_anthropic_json_404(unmatched_anthropic: str) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"type": "error", "error": {"type": "not_found_error", "message": f"Unsupported Anthropic proxy endpoint '/anthropic/{unmatched_anthropic}'"}},
        )

    @app.api_route("/v1/{unmatched_v1:path}", methods=["GET", "POST", "PUT", "DELETE"], response_model=None)
    async def unmatched_v1_json_404(unmatched_v1: str) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": f"Unsupported OpenAI/Foundry proxy endpoint '/v1/{unmatched_v1}'", "code": "unknown_endpoint"}},
        )

    # Resource-Pinned Data-Plane Proxy (/res/{resource_name}/v1/*) for Multi-Resource LiteLLM & NewAPI Channels
    @app.get("/res/{resource_name}/v1/models", response_model=None)
    async def pinned_openai_list_models_proxy(resource_name: str, request: Request) -> JSONResponse:
        return await ctx().proxy.handle_list_models(request, resource_override=resource_name)

    @app.post("/res/{resource_name}/v1/responses", response_model=None)
    async def pinned_openai_responses_proxy(resource_name: str, request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "responses", resource_override=resource_name)

    @app.post("/res/{resource_name}/v1/chat/completions", response_model=None)
    async def pinned_openai_chat_proxy(resource_name: str, request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "chat", resource_override=resource_name)

    @app.post("/res/{resource_name}/v1/embeddings", response_model=None)
    async def pinned_openai_embeddings_proxy(resource_name: str, request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "embeddings", resource_override=resource_name)

    @app.post("/res/{resource_name}/v1/messages", response_model=None)
    async def pinned_anthropic_messages_proxy(resource_name: str, request: Request) -> JSONResponse | StreamingResponse:
        return await ctx().proxy.handle_request(request, "messages", resource_override=resource_name)

    @app.api_route("/res/{resource_name}/v1/{unmatched_v1:path}", methods=["GET", "POST", "PUT", "DELETE"], response_model=None)
    async def pinned_unmatched_v1_json_404(resource_name: str, unmatched_v1: str) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": f"Unsupported pinned resource proxy endpoint '/res/{resource_name}/v1/{unmatched_v1}'", "code": "unknown_endpoint"}},
        )

    @app.api_route("/api/{unmatched_api:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], response_model=None)
    async def unmatched_api_json_404(unmatched_api: str) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"detail": f"Unknown control-plane endpoint '/api/{unmatched_api}'", "code": "unknown_api_endpoint"},
        )

    # Serve compiled Apple-minimalist SPA if built (strictly confined to web_dist_resolved against path traversal!)
    web_dist = Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"
    if web_dist.is_dir():
        web_dist_resolved = web_dist.resolve()
        assets_dir = web_dist_resolved / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> FileResponse:
            if full_path:
                try:
                    candidate = (web_dist_resolved / full_path).resolve()
                except OSError:
                    candidate = web_dist_resolved / "index.html"
                if candidate.is_relative_to(web_dist_resolved) and candidate.is_file():
                    return FileResponse(str(candidate))
            return FileResponse(str(web_dist_resolved / "index.html"))

    return app


app = create_app()
