from __future__ import annotations

import importlib.util
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .alerts_and_guardrails import AlertAndGuardrailEngine
from .database import Database, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine
from .schemas import (
    AlertRuleUpdateRequest,
    BlueprintExecuteRequest,
    CodexFleetConfigUpdate,
    DeploymentCreateRequest,
    DeploymentScaleRequest,
    GatewayBootstrapRequest,
    NotificationChannelConfig,
    PrincipalCreateRequest,
    PrincipalPatchRequest,
    SecurityModeUpdateRequest,
    TelemetryIngestRequest,
    VoiceCommandRequest,
)
from .security_and_azure import AzureFoundryControlEngine
from .voice_copilot import FoundryVoiceCopilot


def create_app(db_path: str | None = None) -> FastAPI:
    db = Database(db_path=db_path)
    telemetry = TelemetryEngine(db)
    azure_ctl = AzureFoundryControlEngine(db)
    alerts = AlertAndGuardrailEngine(db, azure_ctl)
    voice = FoundryVoiceCopilot(db, azure_ctl, telemetry, alerts)

    app = FastAPI(
        title="Foundry Guard Control & Governance API",
        version=__version__,
        description="Security Governance, 4D Cache Token Telemetry, Idempotent LiteLLM/NewAPI Bootstrap & Voice Copilot for Azure Foundry",
    )

    origins = [o.strip() for o in os.environ.get("FG_CORS_ORIGINS", "*").split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.db = db
    app.state.telemetry = telemetry
    app.state.azure_ctl = azure_ctl
    app.state.alerts = alerts
    app.state.voice = voice

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "azure": azure_ctl.detect_az_cli_status(),
            "timestamp": utc_now_iso(),
        }

    # --- 1. Pulse Overview & 4D Telemetry ---
    @app.get("/api/v1/pulse")
    def get_pulse() -> dict[str, Any]:
        return telemetry.get_pulse_summary()

    @app.get("/api/v1/ledger")
    def list_ledger(
        limit: int = Query(default=50, ge=1, le=500),
        principal_email: str | None = None,
        region: str | None = None,
        model_name: str | None = None,
    ) -> dict[str, Any]:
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
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)

        with db.connect() as conn:
            items = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM request_ledger {where_sql} ORDER BY timestamp DESC, rowid DESC LIMIT ?",
                    params,
                ).fetchall()
            ]
            pricing = {
                r["model_name"]: dict(r)
                for r in conn.execute("SELECT * FROM model_pricing").fetchall()
            }
        return {"items": items, "pricing": pricing}

    @app.post("/api/v1/telemetry/ingest")
    def ingest_telemetry(req: TelemetryIngestRequest) -> dict[str, Any]:
        with db.connect() as conn:
            p = conn.execute("SELECT * FROM principals WHERE email = ?", (req.principal_email,)).fetchone()
        team = p["team"] if p else "External / Unmapped"
        record = telemetry.record_invocation(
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
            usage=req.usage,
            prompt_preview=req.prompt_preview,
        )
        triggered_alerts = alerts.evaluate_post_invocation(record)
        return {"invocation": record, "triggered_alerts": triggered_alerts}

    # --- 2. Azure Foundry Studio, Discovery, Quotas & Security Modes ---
    @app.get("/api/v1/foundry/inventory")
    def get_foundry_inventory() -> dict[str, Any]:
        inv = azure_ctl.sync_azure_inventory()
        with db.connect() as conn:
            rotations = [
                {**dict(r), "steps": json.loads(r["steps_json"])}
                for r in conn.execute("SELECT * FROM rotation_events ORDER BY created_at DESC LIMIT 10").fetchall()
            ]
        return {
            **inv,
            "quotas": azure_ctl.get_quota_matrix(),
            "recent_rotations": rotations,
        }

    @app.post("/api/v1/foundry/deployments")
    def create_deployment(req: DeploymentCreateRequest) -> dict[str, Any]:
        try:
            return azure_ctl.create_foundry_deployment(req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/v1/foundry/deployments/{deployment_id}")
    def scale_deployment(deployment_id: str, req: DeploymentScaleRequest) -> dict[str, Any]:
        try:
            return azure_ctl.scale_deployment(deployment_id, req.capacity_tpm_k)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/v1/foundry/resources/{resource_id}/security-mode")
    def update_resource_security_mode(resource_id: str, req: SecurityModeUpdateRequest) -> dict[str, Any]:
        try:
            return azure_ctl.update_security_mode(resource_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/enable-diagnostics")
    def enable_resource_diagnostics(resource_id: str) -> dict[str, Any]:
        try:
            return azure_ctl.enable_diagnostic_logging(resource_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/refresh-sts-token")
    def refresh_resource_sts_token(resource_id: str) -> dict[str, Any]:
        try:
            return azure_ctl.refresh_entra_sts_token(resource_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/foundry/resources/{resource_id}/rotate-keys")
    def rotate_resource_keys(resource_id: str) -> dict[str, Any]:
        try:
            return azure_ctl.rotate_dual_keys_zero_downtime(resource_id, trigger_source="dashboard_admin")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # --- 3. Fine-Grained Principals & Least-Privilege Access Matrix ---
    @app.get("/api/v1/principals")
    def list_principals() -> dict[str, Any]:
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM principals ORDER BY created_at ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["allowed_regions"] = json.loads(d.pop("allowed_regions_json"))
                d["allowed_models"] = json.loads(d.pop("allowed_models_json"))
                d["allowed_ips"] = json.loads(d.pop("allowed_ips_json"))
                spend = conn.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE principal_email = ?",
                    (d["email"],),
                ).fetchone()["s"]
                d["spent_today_usd"] = round(float(spend), 4)
                out.append(d)
        return {"items": out}

    @app.post("/api/v1/principals")
    def create_principal(req: PrincipalCreateRequest) -> dict[str, Any]:
        raw_vk = f"fg-vk-{req.email.split('@')[0][:8]}-{secrets.token_hex(8)}"
        masked_vk = f"{raw_vk[:10]}••••••••{raw_vk[-4:]}"
        pid = f"usr-{secrets.token_hex(4)}"
        now_iso = utc_now_iso()
        with db.connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO principals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        pid,
                        req.email,
                        req.display_name,
                        req.team,
                        req.role,
                        req.auth_mode,
                        raw_vk,
                        masked_vk,
                        json.dumps(req.allowed_regions),
                        json.dumps(req.allowed_models),
                        req.rpm_limit,
                        req.tpm_limit,
                        req.daily_budget_usd,
                        json.dumps(req.allowed_ips),
                        "active",
                        now_iso,
                    ),
                )
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Principal creation failed: {exc}") from exc
        return {
            "id": pid,
            "email": req.email,
            "virtual_key": raw_vk,
            "virtual_key_masked": masked_vk,
            "allowed_regions": req.allowed_regions,
            "allowed_models": req.allowed_models,
            "status": "active",
        }

    @app.patch("/api/v1/principals/{principal_id}")
    def patch_principal(principal_id: str, req: PrincipalPatchRequest) -> dict[str, Any]:
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Principal not found")
            regions = json.dumps(req.allowed_regions) if req.allowed_regions is not None else row["allowed_regions_json"]
            models = json.dumps(req.allowed_models) if req.allowed_models is not None else row["allowed_models_json"]
            rpm = req.rpm_limit if req.rpm_limit is not None else row["rpm_limit"]
            tpm = req.tpm_limit if req.tpm_limit is not None else row["tpm_limit"]
            budget = req.daily_budget_usd if req.daily_budget_usd is not None else row["daily_budget_usd"]
            status = req.status if req.status is not None else row["status"]
            auth_mode = req.auth_mode if req.auth_mode is not None else row["auth_mode"]
            conn.execute(
                """
                UPDATE principals
                SET allowed_regions_json = ?, allowed_models_json = ?, rpm_limit = ?, tpm_limit = ?,
                    daily_budget_usd = ?, status = ?, auth_mode = ?
                WHERE id = ?
                """,
                (regions, models, rpm, tpm, budget, status, auth_mode, principal_id),
            )
            updated = dict(conn.execute("SELECT * FROM principals WHERE id = ?", (principal_id,)).fetchone())
            updated["allowed_regions"] = json.loads(updated.pop("allowed_regions_json"))
            updated["allowed_models"] = json.loads(updated.pop("allowed_models_json"))
            updated["allowed_ips"] = json.loads(updated.pop("allowed_ips_json"))
            return updated

    # --- 4. Idempotent Gateway Bootstrapper (LiteLLM & NewAPI on Ubuntu / macOS) ---
    @app.get("/api/v1/gateways")
    def list_gateways() -> dict[str, Any]:
        with db.connect() as conn:
            items = [dict(r) for r in conn.execute("SELECT * FROM gateway_nodes ORDER BY last_checked_at DESC").fetchall()]
        return {"items": items}

    @app.post("/api/v1/gateways/bootstrap")
    def bootstrap_gateway(req: GatewayBootstrapRequest) -> dict[str, Any]:
        try:
            return azure_ctl.bootstrap_gateway_node(req)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- 5. Codex Fleet Config & Auto-Sync Endpoint ---
    @app.get("/api/v1/codex/fleet")
    def get_codex_fleet() -> dict[str, Any]:
        return db.get_setting("codex_fleet")

    @app.put("/api/v1/codex/fleet")
    def update_codex_fleet(req: CodexFleetConfigUpdate) -> dict[str, Any]:
        current = db.get_setting("codex_fleet")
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
        db.set_setting("codex_fleet", updated)
        return updated

    @app.get("/api/v1/codex/profile")
    def get_codex_user_profile(email: str | None = None) -> dict[str, Any]:
        fleet = db.get_setting("codex_fleet")
        with db.connect() as conn:
            if email:
                p = conn.execute("SELECT * FROM principals WHERE email = ?", (email,)).fetchone()
            else:
                p = conn.execute("SELECT * FROM principals WHERE status = 'active' LIMIT 1").fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="No matching active principal found for Codex profile")
        allowed_models = json.loads(p["allowed_models_json"])
        effective_model = fleet["model"] if fleet["model"] in allowed_models else (allowed_models[0] if allowed_models else fleet["model"])
        return {
            **fleet,
            "principal_email": p["email"],
            "model": effective_model,
            "api_key": p["virtual_key"],
        }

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
        base = Path(db.db_path).resolve().parent if db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
        return base / "codex-sandbox"

    @app.post("/api/v1/codex/sandbox-sync")
    def sandbox_sync_codex(email: str | None = None) -> dict[str, Any]:
        """Applies Codex profile strictly inside isolated .foundry-guard-data/codex-sandbox (never touches real ~/.codex)."""
        mod = _load_codex_sync_module()
        prof = get_codex_user_profile(email=email)
        sb_home = _sandbox_codex_home()
        res = mod.apply_codex_profile(prof, home_dir=sb_home, apply_os_env=False)
        return {
            **res,
            "snapshots": mod.list_snapshots(sb_home),
        }

    @app.post("/api/v1/codex/sandbox-rollback")
    def sandbox_rollback_codex(snapshot_id: str | None = None) -> dict[str, Any]:
        """Rolls back isolated sandbox Codex config to previous snapshot."""
        mod = _load_codex_sync_module()
        sb_home = _sandbox_codex_home()
        try:
            res = mod.rollback_snapshot(sb_home, snapshot_id=snapshot_id, apply_os_env=False)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            **res,
            "snapshots": mod.list_snapshots(sb_home),
        }

    # --- 6. Guardrail Alert Rules & Multi-Channel Dispatch ---
    @app.get("/api/v1/alerts")
    def get_alerts_and_rules() -> dict[str, Any]:
        with db.connect() as conn:
            rules = [
                {**dict(r), "channels": json.loads(r["channels_json"])}
                for r in conn.execute("SELECT * FROM alert_rules").fetchall()
            ]
            events = [
                {
                    **dict(e),
                    "channels_dispatched": json.loads(e["channels_dispatched_json"]),
                    "payload_preview": json.loads(e["payload_preview_json"]),
                }
                for e in conn.execute("SELECT * FROM alert_events ORDER BY created_at DESC, rowid DESC LIMIT 30").fetchall()
            ]
        return {
            "rules": rules,
            "events": events,
            "channels_config": db.get_setting("notification_channels"),
        }

    @app.put("/api/v1/alerts/channels")
    def update_alert_channels(cfg: NotificationChannelConfig) -> dict[str, Any]:
        return db.set_setting("notification_channels", cfg.model_dump())

    @app.post("/api/v1/alerts/rules")
    def upsert_alert_rule(req: AlertRuleUpdateRequest) -> dict[str, Any]:
        rule_id = req.rule_id or f"rule-{secrets.token_hex(4)}"
        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO alert_rules VALUES (?,?,?,?,?,?,?,?,?)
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
    def send_test_alert() -> dict[str, Any]:
        return alerts.dispatch_alert(
            rule_name="Connectivity Verification",
            severity="warning",
            title="Foundry Guard 多通道告警连通性测试",
            detail="验证 Microsoft Teams Adaptive Card、短信网关与邮件通道投递状态正常。",
            principal_email="admin@contoso.com",
            channels=["teams", "sms", "email"],
            auto_action_taken="connectivity_probe_ok",
        )

    # --- 7. Foundry Voice Copilot Endpoints ---
    @app.post("/api/v1/voice/realtime-session")
    def create_voice_realtime_session() -> dict[str, Any]:
        return voice.negotiate_realtime_session()

    @app.post("/api/v1/voice/command")
    def process_voice_command(req: VoiceCommandRequest) -> dict[str, Any]:
        return voice.plan_or_execute_command(req)

    @app.post("/api/v1/voice/execute-plan")
    def execute_voice_blueprint(req: BlueprintExecuteRequest) -> dict[str, Any]:
        try:
            return voice.execute_blueprint(req.blueprint_id, req.confirmed_by)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- 8. OpenAI-Compatible Data-Plane Governance Proxy (/v1/responses & /v1/chat/completions) ---
    async def _governed_inference(request: Request, wire_api: str) -> JSONResponse:
        t0 = time.perf_counter()
        auth_header = request.headers.get("Authorization", "")
        bearer = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else request.headers.get("api-key", "").strip()
        client_ip = request.headers.get("X-Forwarded-For", request.client.host if request.client else "127.0.0.1").split(",")[0].strip()
        user_agent = request.headers.get("User-Agent", "openai-sdk")

        try:
            body = await request.json()
        except Exception:
            body = {}
        requested_model = body.get("model", "gpt-5.4")
        target_region = request.headers.get("X-Foundry-Region")

        with db.connect() as conn:
            principal = conn.execute("SELECT * FROM principals WHERE virtual_key = ?", (bearer,)).fetchone()
            if not principal:
                telemetry.record_invocation(
                    principal_email="unknown-caller",
                    team="Unauthenticated",
                    client_ip=client_ip,
                    geo_location=None,
                    user_agent=user_agent,
                    auth_mode="unknown",
                    region=target_region or "eastus2",
                    resource_name="blocked-at-gateway",
                    deployment_name=requested_model,
                    model_name=requested_model,
                    wire_api=wire_api,
                    status_code=401,
                    ttft_ms=8,
                    latency_ms=12,
                    usage={},
                    prompt_preview="[Blocked: Invalid Virtual Key]",
                )
                return JSONResponse(status_code=401, content={"error": {"message": "Invalid or missing Foundry Guard Virtual Key", "code": "invalid_api_key"}})

            if principal["status"] != "active":
                inv = telemetry.record_invocation(
                    principal_email=principal["email"],
                    team=principal["team"],
                    client_ip=client_ip,
                    geo_location=None,
                    user_agent=user_agent,
                    auth_mode=principal["auth_mode"],
                    region=target_region or "eastus2",
                    resource_name="blocked-by-killswitch",
                    deployment_name=requested_model,
                    model_name=requested_model,
                    wire_api=wire_api,
                    status_code=403,
                    ttft_ms=6,
                    latency_ms=10,
                    usage={},
                    prompt_preview="[Blocked: Principal Frozen by Guardrail]",
                )
                alerts.evaluate_post_invocation(inv)
                return JSONResponse(status_code=403, content={"error": {"message": f"Principal {principal['email']} is frozen by Foundry Guard security policy.", "code": "principal_frozen"}})

            allowed_models = json.loads(principal["allowed_models_json"])
            allowed_regions = json.loads(principal["allowed_regions_json"])
            if requested_model not in allowed_models:
                inv = telemetry.record_invocation(
                    principal_email=principal["email"],
                    team=principal["team"],
                    client_ip=client_ip,
                    geo_location=None,
                    user_agent=user_agent,
                    auth_mode=principal["auth_mode"],
                    region=target_region or (allowed_regions[0] if allowed_regions else "eastus2"),
                    resource_name="least-privilege-guard",
                    deployment_name=requested_model,
                    model_name=requested_model,
                    wire_api=wire_api,
                    status_code=403,
                    ttft_ms=7,
                    latency_ms=11,
                    usage={},
                    prompt_preview=f"[Blocked: Model {requested_model} not granted to {principal['email']}]",
                )
                alerts.evaluate_post_invocation(inv)
                return JSONResponse(
                    status_code=403,
                    content={"error": {"message": f"Least-privilege policy blocks {principal['email']} from invoking model '{requested_model}'. Allowed: {allowed_models}", "code": "model_not_permitted"}},
                )

            placeholders = ",".join("?" for _ in allowed_regions) or "''"
            dep_query = f"SELECT * FROM foundry_deployments WHERE deployment_name = ? AND region IN ({placeholders}) LIMIT 1"
            dep = conn.execute(dep_query, [requested_model, *allowed_regions]).fetchone()
            if not dep:
                dep = conn.execute("SELECT * FROM foundry_deployments WHERE deployment_name = ? LIMIT 1", (requested_model,)).fetchone()
            resolved_region = dep["region"] if dep else (allowed_regions[0] if allowed_regions else "eastus2")
            resolved_resource = dep["resource_name"] if dep else "foundry-eastus2-prod"

        prompt_text = str(body.get("input") or body.get("messages") or "")
        est_in = max(120, len(prompt_text) * 2)
        cached_hit = int(est_in * 0.65)
        out_toks = 180
        elapsed_ms = max(45, int((time.perf_counter() - t0) * 1000) + 180)
        usage_payload = {
            "input_tokens": est_in + cached_hit,
            "input_tokens_details": {"cached_tokens": cached_hit},
            "output_tokens": out_toks,
            "output_tokens_details": {"reasoning_tokens": 40 if "gpt-5" in requested_model else 0},
        }
        inv = telemetry.record_invocation(
            principal_email=principal["email"],
            team=principal["team"],
            client_ip=client_ip,
            geo_location=None,
            user_agent=user_agent,
            auth_mode=principal["auth_mode"],
            region=resolved_region,
            resource_name=resolved_resource,
            deployment_name=requested_model,
            model_name=requested_model,
            wire_api=wire_api,
            status_code=200,
            ttft_ms=min(elapsed_ms, 140),
            latency_ms=elapsed_ms,
            usage=usage_payload,
            prompt_preview="[Governed Azure Foundry Inference]",
        )
        alerts.evaluate_post_invocation(inv)

        if wire_api == "responses":
            return JSONResponse(
                content={
                    "id": f"resp_{secrets.token_hex(8)}",
                    "object": "response",
                    "model": requested_model,
                    "region": resolved_region,
                    "output_text": f"[Foundry Guard Governed Response via {resolved_region}/{requested_model}] Request verified under {principal['auth_mode']}.",
                    "usage": usage_payload,
                    "foundry_guard": {"invocation_id": inv["id"], "cost_usd": inv["cost_usd"], "cache_savings_usd": inv["cache_savings_usd"]},
                }
            )
        return JSONResponse(
            content={
                "id": f"chatcmpl-{secrets.token_hex(8)}",
                "object": "chat.completion",
                "model": requested_model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": f"[Foundry Guard Governed Completion via {resolved_region}/{requested_model}]",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": est_in + cached_hit,
                    "prompt_tokens_details": {"cached_tokens": cached_hit},
                    "completion_tokens": out_toks,
                    "total_tokens": est_in + cached_hit + out_toks,
                },
            }
        )

    @app.post("/v1/responses")
    async def openai_responses_proxy(request: Request) -> JSONResponse:
        return await _governed_inference(request, "responses")

    @app.post("/v1/chat/completions")
    async def openai_chat_proxy(request: Request) -> JSONResponse:
        return await _governed_inference(request, "chat")

    # Serve compiled Apple-minimalist SPA if built
    web_dist = Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"
    if web_dist.is_dir():
        assets_dir = web_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> FileResponse:
            candidate = web_dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(web_dist / "index.html"))

    return app


app = create_app()
