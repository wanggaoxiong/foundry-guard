from __future__ import annotations

import json
import os
import re
import secrets
from typing import Any

import httpx

from .alerts_and_guardrails import AlertAndGuardrailEngine
from .database import Database, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine
from .schemas import DeploymentCreateRequest, VoiceCommandRequest
from .security_and_azure import AzureFoundryControlEngine


CLOUD_OPS_TRANSCRIPTION_PROMPT = (
    "Azure Foundry, Microsoft Entra ID, RBAC, Key Vault, GlobalStandard, DataZoneStandard, "
    "TPM, RPM, eastus2, swedencentral, westus3, japaneast, gpt-5.4, gpt-4.1-mini, "
    "gpt-realtime, claude-sonnet-4.5, deepseek-r1, LiteLLM, NewAPI, Codex, wire_api responses"
)

REGION_ALIASES = {
    "瑞典": "swedencentral",
    "瑞典中部": "swedencentral",
    "sweden": "swedencentral",
    "swedencentral": "swedencentral",
    "美东": "eastus2",
    "东美": "eastus2",
    "东美二": "eastus2",
    "美东二": "eastus2",
    "eastus": "eastus2",
    "eastus2": "eastus2",
    "美西": "westus3",
    "西美": "westus3",
    "westus": "westus3",
    "westus3": "westus3",
    "日本": "japaneast",
    "东京": "japaneast",
    "japaneast": "japaneast",
}

MODEL_ALIASES = [
    ("gpt-5.4", ["gpt-5.4", "gpt5.4", "gpt 5.4", "5.4"]),
    ("gpt-4.1-mini", ["gpt-4.1-mini", "4.1-mini", "4.1 mini", "mini"]),
    ("gpt-realtime", ["gpt-realtime", "realtime", "语音模型", "实时语音"]),
    ("claude-sonnet-4.5", ["claude-sonnet-4.5", "claude", "sonnet"]),
    ("deepseek-r1", ["deepseek-r1", "deepseek", "r1"]),
]


class FoundryVoiceCopilot:
    """
    Self-hosted Voice & Natural Language AI Ops Engine powered by Azure Foundry:
      1. Negotiates WebRTC Ephemeral Sessions for `gpt-realtime` (`POST /api/v1/voice/realtime-session`)
      2. Classifies commands into L0_READ (instant answer) vs L1_MUTATE / L2_CRITICAL (Dry-Run Execution Blueprint)
      3. Performs regional quota precheck before provisioning so admins never hit blind Azure quota errors.
    """

    def __init__(
        self,
        db: Database,
        azure_engine: AzureFoundryControlEngine,
        telemetry_engine: TelemetryEngine,
        alert_engine: AlertAndGuardrailEngine,
    ) -> None:
        self.db = db
        self.azure_engine = azure_engine
        self.telemetry_engine = telemetry_engine
        self.alert_engine = alert_engine

    def negotiate_realtime_session(self) -> dict[str, Any]:
        vc = self.db.get_setting("voice_copilot")
        live_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
        live_key = os.environ.get("AZURE_OPENAI_API_KEY", "")
        deployment = vc.get("realtime_deployment", "gpt-realtime")

        if live_endpoint and live_key:
            try:
                resp = httpx.post(
                    f"{live_endpoint}/openai/realtimeapi/sessions?api-version=2025-04-01-preview",
                    headers={"api-key": live_key, "Content-Type": "application/json"},
                    json={
                        "model": deployment,
                        "voice": "alloy",
                        "input_audio_transcription": {
                            "model": "gpt-4o-transcribe",
                            "prompt": CLOUD_OPS_TRANSCRIPTION_PROMPT,
                        },
                    },
                    timeout=6.0,
                )
                if resp.status_code < 300:
                    data = resp.json()
                    return {
                        "mode": "azure_webrtc_live",
                        "deployment": deployment,
                        "region": vc.get("region", "eastus2"),
                        "ephemeral_token": (data.get("client_secret") or {}).get("value"),
                        "webrtc_url": f"{live_endpoint}/openai/realtime?api-version=2025-04-01-preview&deployment={deployment}&webrtcfilter=on",
                        "vocabulary_prompt": CLOUD_OPS_TRANSCRIPTION_PROMPT,
                    }
            except Exception:
                pass

        return {
            "mode": "adaptive_browser_and_foundry_planner",
            "deployment": deployment,
            "brain_deployment": vc.get("brain_deployment", "gpt-5.4"),
            "region": vc.get("region", "eastus2"),
            "ephemeral_token": None,
            "vocabulary_prompt": CLOUD_OPS_TRANSCRIPTION_PROMPT,
            "message": "Using local Speech Capture + Foundry Planner (set AZURE_OPENAI_ENDPOINT & AZURE_OPENAI_API_KEY for direct WebRTC audio stream).",
        }

    def _extract_region(self, text: str) -> str:
        lower = text.lower()
        for alias, canonical in sorted(REGION_ALIASES.items(), key=lambda x: -len(x[0])):
            if alias in lower:
                return canonical
        return "swedencentral"

    def _extract_model(self, text: str) -> str:
        lower = text.lower()
        for canonical, aliases in MODEL_ALIASES:
            for a in aliases:
                if a in lower:
                    return canonical
        return "gpt-5.4"

    def _extract_capacity_k(self, text: str) -> int:
        m = re.search(r"(\d+)\s*[kK千]", text)
        if m:
            return max(10, min(2000, int(m.group(1))))
        m2 = re.search(r"(\d{2,4})\s*tpm", text.lower())
        if m2:
            return max(10, min(2000, int(m2.group(1))))
        return 150

    def plan_or_execute_command(self, req: VoiceCommandRequest) -> dict[str, Any]:
        text = req.transcript.strip()
        lower = text.lower()

        # L2 CRITICAL: Emergency Freeze / Key Rotation
        if any(k in lower for k in ["冻结", "封禁", "拉黑", "freeze", "revoke", "紧急轮换", "emergency rotate"]):
            email_match = re.search(r"[\w\.-]+@[\w\.-]+", text)
            target_email = email_match.group(0) if email_match else "bob@contoso.com"
            also_rotate = any(k in lower for k in ["轮换", "重置", "rotate", "key"])
            bp_id = f"bp-{secrets.token_hex(5)}"
            params = {
                "action": "emergency_lockdown",
                "target_email": target_email,
                "rotate_keys": also_rotate,
                "resource_id": "res-eastus2-01",
            }
            steps = [
                f"立即冻结身份凭证：{target_email}（网关毫秒级拒绝后续请求）",
            ]
            if also_rotate:
                steps.append("对生产 Foundry 资源执行双 Key (Key1/Key2) 零停机紧急轮换并写入 Key Vault")
            steps.append("通过 Microsoft Teams + 短信 + 邮件发送安全止损回执")

            summary = f"紧急冻结 {target_email}" + (" 并执行双 Key 零停机轮换" if also_rotate else "")
            self._save_blueprint(bp_id, "L2_CRITICAL", "emergency_lockdown", text, req.actor_email, summary, params, steps)
            return {
                "risk_tier": "L2_CRITICAL",
                "requires_confirmation": True,
                "spoken_reply": f"已生成高危止损蓝图：准备冻结 {target_email}，请确认执行。",
                "blueprint": {
                    "id": bp_id,
                    "risk_tier": "L2_CRITICAL",
                    "intent": "emergency_lockdown",
                    "summary": summary,
                    "params": params,
                    "steps": steps,
                },
            }

        # L1 MUTATE: Create / Deploy Model in Azure Foundry
        if any(k in lower for k in ["部署", "创建", "新建", "开通", "deploy", "create", "provision"]):
            requested_region = self._extract_region(text)
            model_name = self._extract_model(text)
            capacity_k = self._extract_capacity_k(text)
            sec_mode = "entra_rbac"
            if "key vault" in lower or "密钥库" in lower:
                sec_mode = "key_vault"
            elif "轮换" in lower or "rotation" in lower:
                sec_mode = "auto_rotation"

            sync_codex = any(k in lower for k in ["codex", "终端", "客户端"])
            quota_check = self.azure_engine.precheck_quota(requested_region, model_name, capacity_k)
            effective_region = quota_check["recommended_region"] or requested_region
            switched_note = ""
            if not quota_check["sufficient"] and quota_check["recommended_region"]:
                switched_note = f"（注：{requested_region} 剩余配额仅 {quota_check['available_tpm_k']}K，已自动优选配额充足的 {effective_region}）"

            in_r, cr_r, _, out_r = self.telemetry_engine.get_model_rates(model_name)
            params = {
                "action": "provision_foundry_deployment",
                "region": effective_region,
                "deployment_name": model_name,
                "model_name": model_name,
                "sku": "GlobalStandard",
                "capacity_tpm_k": capacity_k,
                "security_mode": sec_mode,
                "enable_diagnostics": True,
                "sync_gateway": True,
                "sync_codex": sync_codex,
            }
            steps = [
                f"Region 配额预检通过：{effective_region} 部署 {model_name} ({capacity_k}K TPM / {capacity_k * 6} RPM) {switched_note}".strip(),
                f"应用安全基线：启用 {sec_mode} 模式 + 自动开启 Diagnostic Settings 审计日志",
                "自动将该模型挂载至已纳管的 LiteLLM / NewAPI 网关渠道（开启 /v1/responses 兼容）",
            ]
            if sync_codex:
                steps.append(f"推送新版本配置至团队 ~/.codex/config.toml (model={model_name})")

            bp_id = f"bp-{secrets.token_hex(5)}"
            summary = f"在 {effective_region} 创建部署 {model_name} · {capacity_k}K TPM {switched_note}".strip()
            self._save_blueprint(bp_id, "L1_MUTATE", "provision_foundry_deployment", text, req.actor_email, summary, params, steps)
            return {
                "risk_tier": "L1_MUTATE",
                "requires_confirmation": True,
                "estimated_pricing": {
                    "input_per_1m": in_r,
                    "cache_read_per_1m": cr_r,
                    "output_per_1m": out_r,
                },
                "quota_precheck": quota_check,
                "spoken_reply": f"已为你准备好部署蓝图：在 {effective_region} 创建 {model_name}，容量 {capacity_k}K TPM。请确认后执行。",
                "blueprint": {
                    "id": bp_id,
                    "risk_tier": "L1_MUTATE",
                    "intent": "provision_foundry_deployment",
                    "summary": summary,
                    "params": params,
                    "steps": steps,
                },
            }

        # L0 READ-ONLY: Quota Inquiry / Spend & Cache Savings / Caller Audit (Zero confirmation needed!)
        pulse = self.telemetry_engine.get_pulse_summary()
        w24 = pulse["window_24h"]
        if any(k in lower for k in ["配额", "余量", "quota", "capacity", "剩多少"]):
            matrix = self.azure_engine.get_quota_matrix()
            top_avail = [f"{m['region']} {m['model_family']} 剩余 {m['available_tpm_k']}K TPM" for m in matrix[:4]]
            answer = "当前主力可用配额：" + "；".join(top_avail) + "。"
            target_tab = "studio"
        else:
            top_caller = pulse["top_callers"][0]["principal_email"] if pulse["top_callers"] else "暂无"
            answer = (
                f"过去 24 小时共处理 {w24['total_requests']} 次请求，实付费用 ${w24['total_cost_usd']:.4f}，"
                f"通过 Prompt 缓存读取命中率 {w24['cache_hit_rate_pct']}% 节省了 ${w24['cache_savings_usd']:.4f}。"
                f"最高调用方为 {top_caller}，当前安全态势评分 {pulse['security_score']} 分。"
            )
            target_tab = "pulse"

        return {
            "risk_tier": "L0_READ",
            "requires_confirmation": False,
            "navigate_tab": target_tab,
            "spoken_reply": answer,
            "data_snapshot": {
                "security_score": pulse["security_score"],
                "total_cost_usd": w24["total_cost_usd"],
                "cache_savings_usd": w24["cache_savings_usd"],
                "cache_hit_rate_pct": w24["cache_hit_rate_pct"],
            },
        }

    def _save_blueprint(
        self,
        bp_id: str,
        risk_tier: str,
        intent: str,
        transcript: str,
        actor_email: str,
        summary: str,
        params: dict[str, Any],
        steps: list[str],
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO execution_blueprints VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    bp_id,
                    risk_tier,
                    intent,
                    transcript,
                    actor_email,
                    summary,
                    json.dumps(params, ensure_ascii=False),
                    json.dumps(steps, ensure_ascii=False),
                    "pending_confirmation",
                    None,
                    utc_now_iso(),
                    None,
                ),
            )

    def execute_blueprint(self, blueprint_id: str, confirmed_by: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM execution_blueprints WHERE id = ?", (blueprint_id,)).fetchone()
            if not row:
                raise KeyError(f"Blueprint {blueprint_id} not found")
            if row["status"] == "executed":
                return json.loads(row["result_json"])
            params = json.loads(row["params_json"])

        if params["action"] == "provision_foundry_deployment":
            res = self.azure_engine.create_foundry_deployment(
                DeploymentCreateRequest(
                    region=params["region"],
                    deployment_name=params["deployment_name"],
                    model_name=params["model_name"],
                    sku=params.get("sku", "GlobalStandard"),
                    capacity_tpm_k=int(params["capacity_tpm_k"]),
                    security_mode=params.get("security_mode", "entra_rbac"),
                    enable_diagnostics=bool(params.get("enable_diagnostics", True)),
                    sync_gateway=bool(params.get("sync_gateway", True)),
                    sync_codex=bool(params.get("sync_codex", False)),
                )
            )
            outcome = {"status": "executed", "blueprint_id": blueprint_id, "confirmed_by": confirmed_by, "deployment": res}
        elif params["action"] == "emergency_lockdown":
            target_email = params["target_email"]
            with self.db.connect() as conn:
                conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (target_email,))
            rot = None
            if params.get("rotate_keys"):
                rot = self.azure_engine.rotate_dual_keys_zero_downtime(params["resource_id"], trigger_source=f"voice_lockdown:{confirmed_by}")
            alert_evt = self.alert_engine.dispatch_alert(
                rule_name="Voice Copilot Emergency Lockdown",
                severity="critical",
                title=f"语音指令紧急封禁：{target_email}",
                detail=f"管理员 {confirmed_by} 通过语音指令确认冻结 {target_email}。",
                principal_email=target_email,
                channels=["teams", "sms", "email"],
                auto_action_taken="principal_frozen" + ("+dual_key_rotated" if rot else ""),
            )
            outcome = {
                "status": "executed",
                "blueprint_id": blueprint_id,
                "confirmed_by": confirmed_by,
                "frozen_principal": target_email,
                "rotation": rot,
                "alert_event": alert_evt,
            }
        else:
            raise ValueError(f"Unsupported blueprint action: {params['action']}")

        with self.db.connect() as conn:
            conn.execute(
                "UPDATE execution_blueprints SET status = 'executed', result_json = ?, executed_at = ? WHERE id = ?",
                (json.dumps(outcome, ensure_ascii=False), utc_now_iso(), blueprint_id),
            )
        return outcome
