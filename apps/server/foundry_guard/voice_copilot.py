from __future__ import annotations

import difflib
import json
import os
import re
import secrets
import time
from typing import Any

import httpx

from .alerts_and_guardrails import AlertAndGuardrailEngine
from .crypto_and_redaction import redact_sensitive_text
from .database import Database, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine
from .schemas import DeploymentCreateRequest, VoiceCommandRequest
from .security_and_azure import AzureFoundryControlEngine


CLOUD_OPS_TRANSCRIPTION_PROMPT = (
    "Azure Foundry, Microsoft Entra ID, RBAC, Key Vault, GlobalStandard, DataZoneStandard, "
    "TPM, RPM, eastus, eastus2, swedencentral, westus3, japaneast, gpt-6.2-sol, gpt-6.2-astra, "
    "gpt-6.1-sol, gpt-5.6-sol, gpt-5.4, gpt-5.4-mini, gpt-5.3-codex, gpt-realtime-2.1, "
    "DeepSeek-V4-Pro, claude-sonnet-4.5, LiteLLM, NewAPI, Codex"
)

REGION_ALIASES = {
    "瑞典中部": "swedencentral",
    "瑞典": "swedencentral",
    "swedencentral": "swedencentral",
    "sweden": "swedencentral",
    "美东二": "eastus2",
    "东美二": "eastus2",
    "eastus2": "eastus2",
    "east us 2": "eastus2",
    "美东一": "eastus",
    "东美一": "eastus",
    "eastus": "eastus",
    "east us": "eastus",
    "美东": "eastus_auto",
    "东美": "eastus_auto",
    "美西": "westus3",
    "西美": "westus3",
    "westus3": "westus3",
    "westus": "westus3",
    "日本": "japaneast",
    "东京": "japaneast",
    "japaneast": "japaneast",
}


# Menu "Spec Sheet" overrides a human may change at confirmation time, per blueprint intent.
# NEVER overridable: `action`, `target_email` / principal, `resource_id`, `rotate_keys`, `execute_live_azure`
# (switching dry-run -> live Azure mutation must be part of the reviewed blueprint, not a confirm-time patch).
VOICE_OVERRIDE_ALLOWLIST: dict[str, frozenset[str]] = {
    "provision_foundry_deployment": frozenset(
        {
            "region",
            "resource_name",
            "resource_group",
            "subscription_id",
            "project_name",
            "model_name",
            "model_version",
            "deployment_name",
            "sku",
            "capacity_tpm_k",
            "security_mode",
            "enable_diagnostics",
            "sync_gateway",
            "sync_codex",
        }
    ),
    "emergency_lockdown": frozenset(),
}


def _phonetic_normalize(raw: str) -> str:
    s = raw.lower().strip()
    # Handle common Mandarin-English ASR homophones (e.g. "gpt 6.242" -> "gpt-6.2-sol", "gpt 40" -> "gpt-4o")
    s = re.sub(r"(\d+\.\d+)\s*42\b", r"\1-sol", s)
    s = re.sub(r"(\d+)\s*点\s*(\d+)", r"\1.\2", s)
    s = s.replace("四二", "-sol").replace("索尔", "-sol").replace("soul", "sol")
    s = s.replace("阿斯特拉", "-astra").replace("迷你", "-mini").replace("米妮", "-mini")
    s = s.replace("瑞尔泰姆", "-realtime").replace("实时语音", "gpt-realtime")
    s = re.sub(r"\bgpt\s*40\b", "gpt-4o", s)
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"-+", "-", s)
    return s


def _extract_raw_model_phrase(text: str) -> str:
    # Capture phrases like "gpt 6.242", "gpt-6.2-sol", "claude 4.5", "deepseek v4"
    patterns = [
        r"((?:gpt|claude|deepseek|qwen|llama|o1|o3|o4)[\s\-_a-zA-Z0-9\.]{1,24})",
        r"创建\s*([a-zA-Z0-9\.\-_ ]{2,24}?)\s*(?:的)?模型",
        r"部署\s*(?:一个)?\s*([a-zA-Z0-9\.\-_ ]{2,24}?)\s*(?:的)?(?:模型|,|，|$)",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            cleaned = re.sub(r"(的模型|模型|部署).*$", "", m.group(1)).strip(" ,，。.")
            if cleaned:
                return cleaned
    return ""


class FoundryVoiceCopilot:
    """
    Catalog-Grounded AI Disambiguation + Interactive Menu Spec Sheet Engine:
      1. Negotiates WebRTC Ephemeral Sessions for `gpt-realtime-2.1` / `gpt-realtime`
      2. Corrects noisy ASR model/region transcripts using customer's own Foundry Brain LLM + Phonetic Catalog Scorer
      3. Emits a full `menu_spec` (all dropdown options pre-filled & editable) so admins confirm via menu before creation.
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
        self._disambig_cache: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}

    def negotiate_realtime_session(self) -> dict[str, Any]:
        vc = self.db.get_setting("voice_copilot")
        cfg = self.db.get_setting("connection_settings")
        live_endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
        live_key = os.environ.get("AZURE_OPENAI_API_KEY", "")
        deployment = vc.get("realtime_deployment", "gpt-realtime")

        if not live_endpoint and cfg.get("realtime_resource_name"):
            with self.db.connect() as conn:
                r_row = conn.execute("SELECT endpoint FROM foundry_resources WHERE name = ?", (cfg["realtime_resource_name"],)).fetchone()
                if r_row and r_row["endpoint"]:
                    live_endpoint = str(r_row["endpoint"]).rstrip("/")

        bearer_tok = None if live_key else self.azure_engine.get_cognitive_bearer_token()
        if live_endpoint and (live_key or bearer_tok):
            auth_headers = (
                {"api-key": live_key, "Content-Type": "application/json"}
                if live_key
                else {"Authorization": f"Bearer {bearer_tok}", "Content-Type": "application/json"}
            )
            try:
                resp = httpx.post(
                    f"{live_endpoint}/openai/realtimeapi/sessions?api-version=2025-04-01-preview",
                    headers=auth_headers,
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

    def _get_catalog_context(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            resources = [dict(r) for r in conn.execute("SELECT * FROM foundry_resources ORDER BY region, name").fetchall()]
            projects = [dict(p) for p in conn.execute("SELECT * FROM foundry_projects ORDER BY region, project_name").fetchall()]
            cat_rows = [dict(c) for c in conn.execute("SELECT * FROM foundry_catalog ORDER BY model_name").fetchall()]
            dep_rows = [dict(d) for d in conn.execute("SELECT DISTINCT model_name, model_version, region FROM foundry_deployments").fetchall()]
            price_models = [r["model_name"] for r in conn.execute("SELECT model_name FROM model_pricing").fetchall()]

        model_map: dict[str, dict[str, Any]] = {}
        for c in cat_rows:
            mn = c["model_name"]
            entry = model_map.setdefault(
                mn,
                {
                    "model_name": mn,
                    "versions": [],
                    "regions": [],
                    "skus": json.loads(c.get("skus_json") or '["GlobalStandard"]'),
                    "format": c.get("model_format", "OpenAI"),
                },
            )
            if c["model_version"] not in entry["versions"]:
                entry["versions"].append(c["model_version"])
            if c["region"] not in entry["regions"]:
                entry["regions"].append(c["region"])

        for d in dep_rows:
            mn = d["model_name"]
            entry = model_map.setdefault(
                mn,
                {"model_name": mn, "versions": [], "regions": [], "skus": ["GlobalStandard", "DataZoneStandard"], "format": "OpenAI"},
            )
            if d["model_version"] and d["model_version"] not in entry["versions"]:
                entry["versions"].append(d["model_version"])
            if d["region"] and d["region"] not in entry["regions"]:
                entry["regions"].append(d["region"])

        for pm in price_models:
            model_map.setdefault(
                pm,
                {"model_name": pm, "versions": ["latest"], "regions": ["eastus", "eastus2", "swedencentral"], "skus": ["GlobalStandard"], "format": "OpenAI"},
            )

        return {
            "resources": resources,
            "projects": projects,
            "models": list(model_map.values()),
        }

    def _try_live_foundry_llm_disambiguate(self, transcript: str, candidate_models: list[str], candidate_regions: list[str]) -> dict[str, Any] | None:
        """Calls customer's own configured Azure Foundry Brain model to disambiguate noisy voice transcripts."""
        cfg = self.db.get_setting("connection_settings")
        if cfg.get("workspace_mode") == "demo_sandbox" or self.azure_engine.mode == "twin":
            return None
        brain_res_name = cfg.get("brain_resource_name")
        brain_dep = cfg.get("brain_deployment")
        if not brain_res_name or not brain_dep:
            return None
        token = self.azure_engine.get_cognitive_bearer_token()
        if not token:
            return None

        with self.db.connect() as conn:
            res = conn.execute("SELECT endpoint FROM foundry_resources WHERE name = ?", (brain_res_name,)).fetchone()
        if not res or not res["endpoint"]:
            return None

        endpoint = str(res["endpoint"]).rstrip("/")
        sys_prompt = (
            "You are an Azure Foundry cloud-ops voice disambiguator. "
            "Given a noisy ASR transcript in Chinese/English, map the intended model STRICTLY to one of the valid catalog models: "
            f"{candidate_models}, and region STRICTLY to one of {candidate_regions}. "
            "Note ASR homophones like '42' or '四二' often mean 'sol' (e.g. 'gpt 6.242' -> 'gpt-6.2-sol'). "
            "Return JSON: {\"selected_model\": str, \"region\": str, \"confidence\": float, \"reason_zh\": str}."
        )
        try:
            resp = httpx.post(
                f"{endpoint}/openai/deployments/{brain_dep}/chat/completions?api-version=2025-04-01-preview",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": transcript},
                    ],
                    "temperature": 0.0,
                    "max_tokens": 180,
                    "response_format": {"type": "json_object"},
                },
                timeout=3.5,
            )
            if resp.status_code == 200:
                body = resp.json()
                usage = body.get("usage") or {}
                in_toks = int(usage.get("prompt_tokens", 120))
                out_toks = int(usage.get("completion_tokens", 45))
                c_meta = self.telemetry_engine.calculate_cost(
                    brain_dep,
                    {"uncached_input_tokens": in_toks, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": out_toks},
                )
                self.db.log_meta_cost(
                    feature_key="voice_disambiguation_llm",
                    provider="azure_foundry_llm",
                    model_or_sku=brain_dep,
                    usage_qty=in_toks + out_toks,
                    unit_type="tokens",
                    estimated_cost_usd=c_meta["cost_usd"],
                )
                parsed = json.loads(body["choices"][0]["message"]["content"])
                if parsed.get("selected_model") in candidate_models:
                    return parsed
        except Exception:
            pass
        return None

    def disambiguate_model_and_region(self, text: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        ctx = self._get_catalog_context()
        candidate_models = [m["model_name"] for m in ctx["models"]] or ["gpt-6.2-sol", "gpt-5.4", "gpt-4.1-mini"]
        cache_key = (text.strip().lower(), tuple(candidate_models))
        if cache_key in self._disambig_cache:
            cached_res = dict(self._disambig_cache[cache_key])
            cached_res["catalog_context"] = ctx
            return cached_res
        resource_regions = sorted({r["region"] for r in ctx["resources"]} | {"eastus", "eastus2", "swedencentral", "westus3", "japaneast"})

        # 1. Region extraction (handling "美东" smartly between eastus and eastus2)
        lower = text.lower()
        detected_region = "swedencentral"
        for alias, canonical in sorted(REGION_ALIASES.items(), key=lambda x: -len(x[0])):
            if alias in lower:
                if canonical == "eastus_auto":
                    has_eastus = any(r["region"] == "eastus" for r in ctx["resources"])
                    has_eastus2 = any(r["region"] == "eastus2" for r in ctx["resources"])
                    detected_region = "eastus" if has_eastus else ("eastus2" if has_eastus2 else "eastus")
                else:
                    detected_region = canonical
                break

        # 2. Extract raw spoken model phrase & run Phonetic + Catalog Fuzzy Scorer
        raw_phrase = _extract_raw_model_phrase(text)
        norm_phrase = _phonetic_normalize(raw_phrase or text)

        scored: list[tuple[float, str]] = []
        ver_nums = re.findall(r"\d+(?:\.\d+)?", norm_phrase)
        primary_ver = ver_nums[0] if ver_nums else ""

        for cand in candidate_models:
            c_low = cand.lower()
            if c_low in lower.replace(" ", "-"):
                score = 1.0
            elif c_low == norm_phrase or c_low in norm_phrase:
                score = 0.96
            else:
                base_sim = difflib.SequenceMatcher(None, norm_phrase, c_low).ratio()
                # Boost when major.minor version matches (e.g. "6.2" in "gpt 6.242" -> boosts gpt-6.2-sol & gpt-6.2-astra)
                ver_bonus = 0.25 if (primary_ver and primary_ver in c_low) else 0.0
                sol_bonus = 0.12 if ("-sol" in norm_phrase and "-sol" in c_low) else 0.0
                score = min(0.95, base_sim + ver_bonus + sol_bonus)
            scored.append((score, cand))

        scored.sort(key=lambda x: x[0], reverse=True)
        best_score, best_model = scored[0]
        alternatives = [m for _, m in scored[:5]]
        engine_used = "phonetic_catalog_matcher"
        engine_tier = "L2_rule"
        reason_zh = ""

        # 3. FinOps Deterministic-First Gate: ONLY call paid L1 Brain LLM when L2 deterministic score < 0.88!
        llm_res = (
            self._try_live_foundry_llm_disambiguate(text, candidate_models, resource_regions)
            if best_score < 0.88
            else None
        )
        if llm_res:
            best_model = llm_res["selected_model"]
            if llm_res.get("region") in resource_regions:
                detected_region = llm_res["region"]
            best_score = float(llm_res.get("confidence", 0.94))
            reason_zh = str(llm_res.get("reason_zh") or "")
            engine_used = "azure_foundry_brain_llm"
            engine_tier = "L1_llm"
            if best_model not in alternatives:
                alternatives.insert(0, best_model)

        elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
        self.db.log_system_trace(
            trace_id=f"vc-{secrets.token_hex(4)}",
            endpoint="/api/v1/voice/command",
            method="POST",
            status_code=200,
            latency_ms=elapsed_ms,
            engine_tier=engine_tier,
        )

        clean_raw = raw_phrase.strip()
        was_corrected = bool(clean_raw) and (clean_raw.lower().replace(" ", "-") != best_model.lower())
        if was_corrected and not reason_zh:
            reason_zh = (
                f"原识别词「{clean_raw}」不在当前 Azure Foundry 模型目录中；"
                f"结合版本号与语音谐音特征已智能纠偏为「{best_model}」，请在下方下拉菜单确认或切换。"
            )
        elif not reason_zh:
            reason_zh = f"已匹配目录模型「{best_model}」，可在下方菜单核对参数后确认创建。"

        result_payload = {
            "raw_model_mention": clean_raw or best_model,
            "selected_model": best_model,
            "detected_region": detected_region,
            "was_corrected": was_corrected,
            "confidence": round(best_score, 2),
            "engine": engine_used,
            "reason": reason_zh,
            "alternatives": alternatives,
            "catalog_context": ctx,
        }
        if len(self._disambig_cache) >= 256:
            self._disambig_cache.clear()
        self._disambig_cache[cache_key] = {k: v for k, v in result_payload.items() if k != "catalog_context"}
        return result_payload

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
            # re.ASCII: CJK characters adjacent to the address ("冻结bob@x.com的") must not be swallowed into it
            email_match = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text, re.ASCII) or re.search(r"[\w.-]+@[\w.-]+", text, re.ASCII)
            raw_target = email_match.group(0).strip(".,;:!?。，；：！？") if email_match else ""
            target_row = None
            if raw_target:
                with self.db.connect() as conn:
                    target_row = conn.execute(
                        "SELECT email FROM principals WHERE LOWER(email) = LOWER(?) LIMIT 1",
                        (raw_target,),
                    ).fetchone()
            if not target_row:
                # NEVER fall back to a demo identity for a destructive freeze: refuse with a clear, actionable error.
                reason = (
                    f"未在身份目录中找到 {raw_target}，已拒绝生成冻结蓝图。"
                    if raw_target
                    else "未识别到要冻结的目标邮箱，已拒绝生成冻结蓝图。请说出完整邮箱，例如「冻结 alice@contoso.com」。"
                )
                return {
                    "risk_tier": "L2_CRITICAL",
                    "requires_confirmation": False,
                    "blueprint": None,
                    "error": {
                        "code": "target_principal_not_found" if raw_target else "target_principal_missing",
                        "message": reason,
                        "target": raw_target,
                    },
                    "spoken_reply": reason,
                }
            target_email = str(target_row["email"])
            also_rotate = any(k in lower for k in ["轮换", "重置", "rotate", "key"])
            with self.db.connect() as conn:
                first_res = conn.execute("SELECT id, name FROM foundry_resources LIMIT 1").fetchone()
            target_res_id = first_res["id"] if first_res else "res-eastus2-01"
            bp_id = f"bp-{secrets.token_hex(5)}"
            params = {
                "action": "emergency_lockdown",
                "target_email": target_email,
                "rotate_keys": also_rotate,
                "resource_id": target_res_id,
            }
            steps = [
                f"立即冻结身份凭证：{target_email}（网关毫秒级拒绝后续请求）",
            ]
            if also_rotate:
                steps.append("对目标 Foundry 资源执行双 Key (Key1/Key2) 零停机紧急轮换并写入 Key Vault")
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

        # L1 MUTATE: Create / Deploy Model in Azure Foundry -> AI Disambiguation + Editable Menu Spec Sheet!
        if any(k in lower for k in ["部署", "创建", "新建", "开通", "deploy", "create", "provision"]):
            disambig = self.disambiguate_model_and_region(text)
            requested_region = disambig["detected_region"]
            model_name = disambig["selected_model"]
            ctx = disambig["catalog_context"]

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

            # Match preferred resource & project in effective_region
            matching_res = next(
                (r for r in ctx["resources"] if r["region"] == effective_region),
                ctx["resources"][0] if ctx["resources"] else None,
            )
            default_res_name = matching_res["name"] if matching_res else f"foundry-{effective_region}-prod"
            default_rg = matching_res["resource_group"] if matching_res else f"rg-ai-{effective_region}"
            default_sub = matching_res["subscription_id"] if matching_res else ""
            matching_proj = next((p for p in ctx["projects"] if p["resource_name"] == default_res_name), None)

            model_meta = next((m for m in ctx["models"] if m["model_name"] == model_name), None)
            default_ver = (model_meta["versions"][0] if model_meta and model_meta["versions"] else "2026-11-17")
            conn_cfg = self.db.get_setting("connection_settings")
            is_live_mode = conn_cfg.get("workspace_mode") == "azure_live" and self.azure_engine.mode != "twin"

            in_r, cr_r, _, out_r = self.telemetry_engine.get_model_rates(model_name)
            params = {
                "action": "provision_foundry_deployment",
                "subscription_id": default_sub,
                "resource_group": default_rg,
                "resource_name": default_res_name,
                "project_name": matching_proj["project_name"] if matching_proj else "",
                "region": effective_region,
                "deployment_name": model_name,
                "model_name": model_name,
                "model_version": default_ver,
                "sku": "GlobalStandard",
                "capacity_tpm_k": capacity_k,
                "security_mode": sec_mode,
                "enable_diagnostics": True,
                "sync_gateway": True,
                "sync_codex": sync_codex,
                "execute_live_azure": False,
            }
            equivalent_cli = (
                f"az cognitiveservices account deployment create "
                f"-g {default_rg} -n {default_res_name} "
                f"--deployment-name {model_name} --model-name {model_name} "
                f"--model-version {default_ver} --model-format OpenAI "
                f"--sku-name GlobalStandard --sku-capacity {capacity_k}"
            )
            steps = [
                disambig["reason"],
                f"目标定位：{effective_region} · {default_res_name} 部署 {model_name} ({capacity_k}K TPM) {switched_note}".strip(),
                f"安全治理：启用 {sec_mode} + Diagnostic Settings 审计日志 + 同步网关渠道",
            ]
            if sync_codex:
                steps.append(f"更新受管 Codex 默认模型版本 (model={model_name})")

            bp_id = f"bp-{secrets.token_hex(5)}"
            summary = f"在 {effective_region} ({default_res_name}) 部署 {model_name} · {capacity_k}K TPM"
            self._save_blueprint(bp_id, "L1_MUTATE", "provision_foundry_deployment", text, req.actor_email, summary, params, steps)

            spoken_prefix = (
                f"已将「{disambig['raw_model_mention']}」智能纠偏为 {model_name}。"
                if disambig["was_corrected"]
                else f"已识别目标模型 {model_name}。"
            )
            return {
                "risk_tier": "L1_MUTATE",
                "requires_confirmation": True,
                "disambiguation": {
                    "raw_model_mention": disambig["raw_model_mention"],
                    "selected_model": model_name,
                    "was_corrected": disambig["was_corrected"],
                    "confidence": disambig["confidence"],
                    "engine": disambig["engine"],
                    "reason": disambig["reason"],
                    "alternatives": disambig["alternatives"],
                },
                "menu_options": {
                    "resources": [
                        {
                            "name": r["name"],
                            "region": r["region"],
                            "resource_group": r["resource_group"],
                            "subscription_id": r["subscription_id"],
                        }
                        for r in ctx["resources"]
                    ],
                    "projects": [
                        {"project_name": p["project_name"], "resource_name": p["resource_name"], "region": p["region"]}
                        for p in ctx["projects"]
                    ],
                    "regions": ["eastus", "eastus2", "swedencentral", "westus3", "japaneast"],
                    "models": ctx["models"],
                    "skus": ["GlobalStandard", "DataZoneStandard", "Standard"],
                    "capacity_presets": [50, 100, 150, 300, 500, 1000, 2000],
                    "security_modes": [
                        {"value": "entra_rbac", "label": "Entra ID + RBAC (60m STS 免密续期)"},
                        {"value": "key_vault", "label": "Azure Key Vault + Virtual Key 隔离"},
                        {"value": "auto_rotation", "label": "双 Key 零停机自动轮换"},
                    ],
                    "can_execute_live_azure": is_live_mode,
                },
                "equivalent_az_cli": equivalent_cli,
                "estimated_pricing": {
                    "input_per_1m": in_r,
                    "cache_read_per_1m": cr_r,
                    "output_per_1m": out_r,
                },
                "quota_precheck": quota_check,
                "spoken_reply": f"{spoken_prefix}请在弹出的菜单中核对区域、资源与容量后确认创建。",
                "blueprint": {
                    "id": bp_id,
                    "risk_tier": "L1_MUTATE",
                    "intent": "provision_foundry_deployment",
                    "summary": summary,
                    "params": params,
                    "steps": steps,
                },
            }

        # L0 READ-ONLY: Quota Inquiry / Spend & Cache Savings / Caller Audit
        pulse = self.telemetry_engine.get_pulse_summary()
        w24 = pulse["window_24h"]
        if any(k in lower for k in ["配额", "余量", "quota", "capacity", "剩多少"]):
            matrix = self.azure_engine.get_quota_matrix()
            top_avail = [f"{m['region']} {m['model_family']} 剩余 {m['available_tpm_k']}K TPM" for m in matrix[:4]]
            answer = "当前主力可用配额：" + ("；".join(top_avail) if top_avail else "请先在连接设置中同步订阅配额") + "。"
            target_tab = "studio"
        else:
            top_caller = pulse["top_callers"][0]["principal_email"] if pulse["top_callers"] else "暂无调用记录"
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
        clean_transcript = redact_sensitive_text(transcript)
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO execution_blueprints (
                    id, risk_tier, intent, transcript, actor_email, summary,
                    params_json, steps_json, status, result_json, created_at, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bp_id,
                    risk_tier,
                    intent,
                    clean_transcript,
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
        self.db.log_business_event("voice_blueprint_created", actor_id=actor_email, entity_id=bp_id, detail=intent)

    def execute_blueprint(
        self,
        blueprint_id: str,
        confirmed_by: str,
        override_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM execution_blueprints WHERE id = ?", (blueprint_id,)).fetchone()
            if not row:
                raise KeyError(f"Blueprint {blueprint_id} not found")
            if row["status"] == "executed":
                return json.loads(row["result_json"])
            params = json.loads(row["params_json"])
            # Atomic single-flight claim: only ONE caller can move pending_confirmation -> executing.
            claimed = conn.execute(
                "UPDATE execution_blueprints SET status = 'executing' WHERE id = ? AND status = 'pending_confirmation'",
                (blueprint_id,),
            ).rowcount
        if claimed != 1:
            raise ValueError(
                f"Blueprint {blueprint_id} is not awaiting confirmation (status={row['status']}); it is already executing or has failed. Create a new command."
            )

        action = str(params.get("action") or "")
        ignored_override_keys: list[str] = []
        if override_params:
            allowed_keys = VOICE_OVERRIDE_ALLOWLIST.get(action, frozenset())
            for k, v in override_params.items():
                if v is None:
                    continue
                if k in allowed_keys:
                    params[k] = v
                else:
                    ignored_override_keys.append(str(k))
            if ignored_override_keys:
                self.db.log_business_event(
                    "voice_override_rejected",
                    actor_id=confirmed_by,
                    entity_id=blueprint_id,
                    detail=",".join(sorted(ignored_override_keys))[:200],
                )

        try:
            outcome = self._run_blueprint_action(blueprint_id, confirmed_by, params)
        except Exception as exc:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE execution_blueprints SET status = 'failed', result_json = ?, executed_at = ? WHERE id = ? AND status = 'executing'",
                    (json.dumps({"status": "failed", "error": str(exc)[:300]}, ensure_ascii=False), utc_now_iso(), blueprint_id),
                )
            raise
        if ignored_override_keys:
            outcome["ignored_override_keys"] = sorted(ignored_override_keys)

        with self.db.connect() as conn:
            conn.execute(
                "UPDATE execution_blueprints SET status = 'executed', result_json = ?, executed_at = ? WHERE id = ?",
                (json.dumps(outcome, ensure_ascii=False), utc_now_iso(), blueprint_id),
            )
        self.db.log_business_event("voice_blueprint_executed", actor_id=confirmed_by, entity_id=blueprint_id, detail=action)
        self.db.log_ops_reach(channel="voice_copilot", template_key=action, saved_seconds_est=180, acted=True)
        return outcome

    def _run_blueprint_action(self, blueprint_id: str, confirmed_by: str, params: dict[str, Any]) -> dict[str, Any]:
        if params["action"] == "provision_foundry_deployment":
            res = self.azure_engine.create_foundry_deployment(
                DeploymentCreateRequest(
                    subscription_id=params.get("subscription_id") or None,
                    resource_group=params.get("resource_group") or None,
                    resource_name=params.get("resource_name") or "foundry-core-prod",
                    project_name=params.get("project_name") or None,
                    region=params["region"],
                    deployment_name=params["deployment_name"],
                    model_name=params["model_name"],
                    model_version=params.get("model_version") or "",
                    sku=params.get("sku", "GlobalStandard"),
                    capacity_tpm_k=int(params["capacity_tpm_k"]),
                    security_mode=params.get("security_mode", "entra_rbac"),
                    enable_diagnostics=bool(params.get("enable_diagnostics", True)),
                    sync_gateway=bool(params.get("sync_gateway", True)),
                    sync_codex=bool(params.get("sync_codex", False)),
                    execute_live_azure=bool(params.get("execute_live_azure", False)),
                )
            )
            outcome = {"status": "executed", "blueprint_id": blueprint_id, "confirmed_by": confirmed_by, "deployment": res}
        elif params["action"] == "emergency_lockdown":
            target_email = str(params.get("target_email") or "").strip()
            if not target_email:
                raise ValueError("Emergency lockdown blueprint has no target principal; refusing to execute.")
            with self.db.connect() as conn:
                frozen_cnt = conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (target_email,)).rowcount
            if frozen_cnt < 1:
                raise ValueError(f"Target principal {target_email} not found; nothing was frozen.")
            rot = None
            if params.get("rotate_keys"):
                try:
                    rot = self.azure_engine.rotate_dual_keys_zero_downtime(params["resource_id"], trigger_source=f"voice_lockdown:{confirmed_by}")
                except ValueError:
                    rot = None  # rotation already in progress for this resource; the freeze above still applies
            alert_evt = self.alert_engine.dispatch_alert(
                rule_name="Voice Copilot Emergency Lockdown",
                severity="critical",
                title=f"语音指令紧急封禁：{target_email}",
                detail=f"管理员 {confirmed_by} 通过语音指令确认冻结 {target_email}。",
                principal_email=target_email,
                channels=["teams", "sms", "email"],
                auto_action_taken="principal_frozen" + ("+dual_key_rotated" if (rot and rot.get("slot_flipped")) else ""),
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
        return outcome
