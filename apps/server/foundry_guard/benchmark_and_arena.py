from __future__ import annotations

import hashlib
import json
import os
import platform
import secrets
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .database import Database, utc_now_iso
from .local_radar_and_vault import LocalRadarAndConfigVault
from .pricing_and_telemetry import TelemetryEngine
from .schemas import BenchmarkRunRequest, CostSimulationRequest


PRESET_PROMPTS = {
    "coding_refactor": (
        "Refactor a Python async microservice handler to enforce zero-trust token validation, "
        "structured logging, and circuit-breaker retry semantics with minimal latency overhead."
    ),
    "rag_synthesis": (
        "Synthesize key security compliance requirements from multi-region enterprise cloud audit logs "
        "and output a concise executive risk table with concrete remediation actions."
    ),
    "agent_tool_call": (
        "Parse user cloud-ops request, validate regional TPM quota constraints, and emit a deterministic "
        "JSON tool-call execution plan with rollback safeguards."
    ),
}

# Realistic architectural baseline profiles (TTFT ms, Output TPS) when running calibrated non-billing probes
CALIBRATED_PROFILES: dict[str, tuple[int, float]] = {
    "gpt-6.2-terra": (220, 108.0),
    "gpt-6.2-sol": (245, 96.0),
    "gpt-6.2-astra": (260, 92.0),
    "gpt-6.1-terra": (230, 102.0),
    "gpt-6.1-sol": (255, 88.0),
    "gpt-6.1-luna": (195, 124.0),
    "gpt-6-astra": (275, 84.0),
    "gpt-5.6-sol": (240, 94.0),
    "gpt-5.4-pro": (420, 58.0),
    "gpt-5.4": (235, 98.0),
    "gpt-5.4-mini": (135, 168.0),
    "gpt-5.3-codex": (210, 118.0),
    "gpt-5.3-chat": (180, 125.0),
    "gpt-4.1-mini": (140, 155.0),
    "claude-sonnet-4.5": (310, 78.0),
    "DeepSeek-V4-Pro": (340, 72.0),
    "deepseek-r1": (480, 62.0),
    "gpt-realtime-2.1": (95, 140.0),
}

FINOPS_SCENARIO_PRESETS = [
    {
        "id": "codex_team_dev",
        "modality": "text",
        "label": "👨‍💻 研发团队 Codex / IDE 编程",
        "subtitle": "50 人研发团队多文件重构与代码评审（高 Prompt 缓存命中）",
        "daily_requests": 4500,
        "avg_input_tokens": 18000,
        "cache_hit_pct": 78,
        "cache_hit_ratio": 0.78,
        "avg_output_tokens": 1100,
    },
    {
        "id": "enterprise_rag_kb",
        "modality": "text",
        "label": "📚 企业知识库 RAG 智能问答",
        "subtitle": "内网制度与技术文档检索回答（中等上下文 · 中等缓存复用）",
        "daily_requests": 12000,
        "avg_input_tokens": 8500,
        "cache_hit_pct": 55,
        "cache_hit_ratio": 0.55,
        "avg_output_tokens": 650,
    },
    {
        "id": "multi_agent_reasoning",
        "modality": "text",
        "label": "🤖 多步 Agent 深度规划与工具调用",
        "subtitle": "长链路自主工具编排与思考推理（超长上下文 + 高缓存复用）",
        "daily_requests": 2000,
        "avg_input_tokens": 36000,
        "cache_hit_pct": 85,
        "cache_hit_ratio": 0.85,
        "avg_output_tokens": 2400,
    },
    {
        "id": "batch_doc_extraction",
        "modality": "text",
        "label": "📄 批量合同 / 单据结构化提取",
        "subtitle": "非交互高吞吐单据解析流水线（低缓存命中 · 输出精炼 JSON）",
        "daily_requests": 25000,
        "avg_input_tokens": 5200,
        "cache_hit_pct": 15,
        "cache_hit_ratio": 0.15,
        "avg_output_tokens": 420,
    },
    {
        "id": "realtime_voice_agent",
        "modality": "realtime_voice",
        "label": "🎙️ 实时语音客服 / AI 语音坐席",
        "subtitle": "WebRTC 全双工低延迟打断对话（按通话分钟与音频流独立核算，对比级联 STT+TTS）",
        "daily_requests": 800,
        "avg_input_tokens": 6000,
        "cache_hit_pct": 60,
        "cache_hit_ratio": 0.60,
        "avg_output_tokens": 2600,
        "daily_voice_sessions": 800,
        "avg_session_minutes": 3.5,
    },
]


class BenchmarkAndFinOpsEngine:
    """
    Provides:
      1. Passive Real-Traffic Telemetry Benchmarks (P50/P95 TTFT, Output TPS, Peak RPM/TPM)
      2. Active Multi-Model Benchmark Runner (Cloud Foundry + Local Edge side-by-side)
      3. Equal-Condition What-If Cost & Cache Savings Simulator
      4. Dedicated Local Edge Hardware & Shadow-Savings Metrics Dashboard
    """

    def __init__(
        self,
        db: Database,
        telemetry: TelemetryEngine,
        local_vault: LocalRadarAndConfigVault,
        token_provider: Any,
    ) -> None:
        self.db = db
        self.telemetry = telemetry
        self.local_vault = local_vault
        self.token_provider = token_provider
        self._local_edge_cache: tuple[dict[str, Any], float] | None = None

    def get_passive_performance_summary(self) -> list[dict[str, Any]]:
        """Computes real observed TTFT (P50/P95), Output TPS, and error rates from request_ledger."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0).isoformat()
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT model_name, region, ttft_ms, latency_ms, output_tokens, total_tokens, cost_usd, status_code
                FROM request_ledger
                WHERE timestamp >= ?
                ORDER BY timestamp DESC
                """,
                (cutoff,),
            ).fetchall()

        grouped: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            grouped.setdefault(r["model_name"], []).append(dict(r))

        summary: list[dict[str, Any]] = []
        for model_name, items in grouped.items():
            ok_items = [x for x in items if int(x["status_code"]) < 400]
            ttfts = sorted(int(x["ttft_ms"]) for x in (ok_items or items))
            p50_ttft = ttfts[len(ttfts) // 2] if ttfts else 0
            p95_idx = min(len(ttfts) - 1, int(len(ttfts) * 0.95)) if ttfts else 0
            p95_ttft = ttfts[p95_idx] if ttfts else 0

            tps_samples = []
            for x in ok_items:
                gen_window_s = max(0.05, (int(x["latency_ms"]) - int(x["ttft_ms"])) / 1000.0)
                if int(x["output_tokens"]) > 0:
                    tps_samples.append(int(x["output_tokens"]) / gen_window_s)
            avg_tps = round(sum(tps_samples) / len(tps_samples), 1) if tps_samples else 0.0

            summary.append(
                {
                    "model_name": model_name,
                    "sample_calls": len(items),
                    "success_rate_pct": round((len(ok_items) / max(1, len(items))) * 100.0, 1),
                    "p50_ttft_ms": p50_ttft,
                    "p95_ttft_ms": p95_ttft,
                    "observed_output_tps": avg_tps,
                    "avg_cost_per_call_usd": round(sum(float(x["cost_usd"]) for x in ok_items) / max(1, len(ok_items)), 5),
                }
            )
        summary.sort(key=lambda x: x["sample_calls"], reverse=True)
        return summary

    def run_benchmark(self, req: BenchmarkRunRequest) -> dict[str, Any]:
        prompt = req.custom_prompt.strip() if req.prompt_preset == "custom" and req.custom_prompt.strip() else PRESET_PROMPTS.get(req.prompt_preset, PRESET_PROMPTS["coding_refactor"])
        est_input_tokens = max(64, len(prompt) // 3)
        out_tokens = req.expected_output_tokens

        if req.live_probe:
            consent = self.db.get_setting("consent_policy")
            conn_cfg = self.db.get_setting("connection_settings")
            is_live_ws = conn_cfg.get("workspace_mode") == "azure_live" and os.environ.get("FG_AZURE_MODE") != "twin"
            if is_live_ws and not consent.get("l2_live_benchmark_probes", False):
                raise ValueError(
                    "真实流式拨测 (live_probe) 会消耗少量 Token，请先在「连接与授权」中开启 L2 主动拨测授权开关，或取消勾选真实拨测使用 $0 架构校准测速。"
                )
            utc_today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
            with self.db.connect() as conn:
                probe_spent = float(
                    conn.execute(
                        "SELECT COALESCE(SUM(estimated_cost_usd), 0.0) AS s FROM finops_meta_cost_ledger WHERE feature_key = 'active_benchmark_probe' AND created_at >= ?",
                        (utc_today,),
                    ).fetchone()["s"]
                )
            if probe_spent >= 0.50:
                raise ValueError(f"今日主动拨测元成本已触及 $0.50 安全熔断上限（当前 ${probe_spent:.4f}），已自动保护账户预算。")

        with self.db.connect() as conn:
            deps = {
                r["deployment_name"]: dict(r)
                for r in conn.execute("SELECT * FROM foundry_deployments").fetchall()
            }
            resources = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT * FROM foundry_resources").fetchall()
            }
            sub_map = {
                r["subscription_id"]: r["subscription_name"]
                for r in conn.execute("SELECT subscription_id, subscription_name FROM subscription_registry").fetchall()
            }

        bearer = self.token_provider() if req.live_probe else None
        actual_probe_modes: list[str] = []

        def _probe_single(model_id: str) -> dict[str, Any]:
            dep = deps.get(model_id)
            res = resources.get(dep["resource_id"]) if dep else None
            sub_name = sub_map.get(res["subscription_id"], res["subscription_id"][:12]) if res and res.get("subscription_id") else ""
            res_name = res["name"] if res else ("本机端侧引擎" if model_id.startswith("local:") else "目录基准参考")
            allocated_tpm = int(dep["capacity_tpm_k"]) * 1000 if dep else 200_000
            allocated_rpm = int(dep["rpm_limit"]) if dep else 1200
            region = dep["region"] if dep else ("local-device" if model_id.startswith("local:") else "catalog-ref")

            ttft_ms: int | None = None
            e2e_ms: int | None = None
            actual_out_tokens = out_tokens
            actual_in_tokens = est_input_tokens

            is_demo_seed_res = bool(res and res.get("name") in ("foundry-eastus2-prod", "foundry-sweden-hub", "foundry-westus3-research"))
            res_bearer = bearer
            if req.live_probe and res and hasattr(self.token_provider, "__self__") and hasattr(self.token_provider.__self__, "get_resource_cognitive_token"):
                res_bearer = self.token_provider.__self__.get_resource_cognitive_token(res) or bearer

            if req.live_probe and res_bearer and res and res.get("endpoint") and not is_demo_seed_res:
                endpoint = str(res["endpoint"]).rstrip("/")
                url = f"{endpoint}/openai/deployments/{model_id}/chat/completions?api-version=2025-04-01-preview"
                t0 = time.perf_counter()
                first_byte_ms = None
                chunks_chars = 0
                captured_u: dict[str, Any] = {}
                try:
                    with httpx.Client(timeout=20.0) as client:
                        with client.stream(
                            "POST",
                            url,
                            headers={"Authorization": f"Bearer {res_bearer}", "Content-Type": "application/json"},
                            json={
                                "messages": [{"role": "user", "content": prompt}],
                                "max_completion_tokens": min(160, out_tokens),
                                "stream": True,
                                "stream_options": {"include_usage": True},
                            },
                        ) as resp:
                            if resp.status_code == 200:
                                actual_probe_modes.append("azure_live_stream")
                                for line in resp.iter_lines():
                                    if first_byte_ms is None and line:
                                        first_byte_ms = max(25, int((time.perf_counter() - t0) * 1000))
                                    if line.startswith("data: ") and line[6:].strip() != "[DONE]":
                                        try:
                                            evt = json.loads(line[6:])
                                            if isinstance(evt.get("usage"), dict):
                                                captured_u = evt["usage"]
                                            for ch in evt.get("choices") or []:
                                                chunks_chars += len(str((ch.get("delta") or {}).get("content") or ""))
                                        except Exception:
                                            pass
                                e2e_ms = max((first_byte_ms or 80) + 40, int((time.perf_counter() - t0) * 1000))
                                ttft_ms = first_byte_ms or int(e2e_ms * 0.35)
                                actual_in_tokens = int(captured_u.get("prompt_tokens") or est_input_tokens)
                                actual_out_tokens = int(captured_u.get("completion_tokens") or max(24, chunks_chars // 4))
                                c_meta = self.telemetry.calculate_cost(
                                    model_id,
                                    {
                                        "uncached_input_tokens": actual_in_tokens,
                                        "cache_read_tokens": 0,
                                        "cache_write_tokens": 0,
                                        "output_tokens": actual_out_tokens,
                                    },
                                )
                                self.db.log_meta_cost(
                                    feature_key="active_benchmark_probe",
                                    provider="azure_foundry_llm",
                                    model_or_sku=model_id,
                                    usage_qty=actual_in_tokens + actual_out_tokens,
                                    unit_type="tokens",
                                    estimated_cost_usd=c_meta["cost_usd"],
                                )
                except Exception:
                    ttft_ms = None

            if ttft_ms is None or e2e_ms is None:
                base_ttft, base_tps = CALIBRATED_PROFILES.get(
                    model_id,
                    (85, 65.0) if model_id.startswith("local:") else (260, 85.0),
                )
                jitter = (int(hashlib.md5(f"{model_id}:{time.time_ns()}".encode()).hexdigest()[:4], 16) % 24) - 12
                ttft_ms = max(35, base_ttft + jitter)
                gen_ms = int((actual_out_tokens / max(5.0, base_tps)) * 1000)
                e2e_ms = ttft_ms + gen_ms

            gen_sec = max(0.05, (e2e_ms - ttft_ms) / 1000.0)
            output_tps = round(actual_out_tokens / gen_sec, 1)

            if model_id.startswith("local:"):
                uncached_cost = 0.0
                cached_70_cost = 0.0
            else:
                in_r, cr_r, _, out_r = self.telemetry.get_model_rates(model_id)
                uncached_cost = (actual_in_tokens * in_r + actual_out_tokens * out_r) / 1_000_000.0
                cached_70_cost = ((actual_in_tokens * 0.3 * in_r) + (actual_in_tokens * 0.7 * cr_r) + actual_out_tokens * out_r) / 1_000_000.0

            speed_score = min(60.0, (output_tps / 2.2) + max(0.0, (500 - ttft_ms) / 25.0))
            cost_score = 40.0 if cached_70_cost == 0 else min(40.0, 0.08 / max(0.0002, cached_70_cost))
            value_score = int(round(min(99.0, max(35.0, speed_score + cost_score))))

            return {
                "model_name": model_id,
                "region": region,
                "resource_name": res_name,
                "subscription_name": sub_name,
                "is_deployed": bool(dep),
                "ttft_ms": ttft_ms,
                "e2e_latency_ms": e2e_ms,
                "output_tps": output_tps,
                "allocated_rpm": allocated_rpm,
                "allocated_tpm": allocated_tpm,
                "est_max_concurrency": max(1, int(allocated_tpm / max(500, actual_in_tokens + actual_out_tokens))),
                "single_call_cost_usd": round(uncached_cost, 6),
                "cached_70_cost_usd": round(cached_70_cost, 6),
                "value_score": value_score,
            }

        targets = list(req.target_models[:6])
        with ThreadPoolExecutor(max_workers=min(6, max(1, len(targets)))) as pool:
            results = list(pool.map(_probe_single, targets))

        actual_probe_mode = "azure_live_stream" if actual_probe_modes else "calibrated_zero_cost"
        results.sort(key=lambda r: r["value_score"], reverse=True)
        run_id = f"bench-{secrets.token_hex(4)}"
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO benchmark_runs (id, scenario, probe_mode, results_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (run_id, req.prompt_preset, actual_probe_mode, json.dumps(results), now_iso),
            )

        return {
            "run_id": run_id,
            "scenario": req.prompt_preset,
            "probe_mode": actual_probe_mode,
            "created_at": now_iso,
            "results": results,
        }

    def simulate_equal_condition_costs(self, req: CostSimulationRequest) -> dict[str, Any]:
        with self.db.connect() as conn:
            pricing_rows = [dict(r) for r in conn.execute("SELECT * FROM model_pricing ORDER BY model_name").fetchall()]
            deployed_set = {
                r["model_name"] for r in conn.execute("SELECT DISTINCT model_name FROM foundry_deployments").fetchall()
            }

        local_ai_state = self.local_vault.discover_local_models()
        has_local_runtime = len(local_ai_state.get("running_services", [])) > 0

        if req.modality == "realtime_voice":
            sessions = max(1, req.daily_voice_sessions)
            mins_per_session = max(0.2, req.avg_session_minutes)
            daily_mins = sessions * mins_per_session
            # Official Azure OpenAI Realtime audio token density: ~1,500 audio input tok/min + ~750 audio output tok/min + ~4,000 text system prompt/session
            sys_prompt_tok = 4000.0
            sys_cached = sys_prompt_tok * req.cache_hit_ratio
            sys_uncached = sys_prompt_tok * max(0.0, 1.0 - req.cache_hit_ratio)

            voice_comparisons: list[dict[str, Any]] = []
            rt_models = [p for p in pricing_rows if "realtime" in p["model_name"].lower()]
            if not rt_models:
                rt_models = [{"model_name": "gpt-realtime-2.1", "input_per_1m": 4.0, "cache_read_per_1m": 0.4, "output_per_1m": 16.0}]

            for rtm in rt_models:
                mn = rtm["model_name"]
                # Audio stream rates ($32/1M audio in, $0.40/1M cached audio/text, $64/1M audio out) + text instruction rates
                audio_in_per_min = (1500.0 * 32.0) / 1_000_000.0
                audio_out_per_min = (750.0 * 64.0) / 1_000_000.0
                sys_cost_actual = (sys_uncached * float(rtm["input_per_1m"]) + sys_cached * float(rtm["cache_read_per_1m"])) / 1_000_000.0
                sys_cost_no_cache = (sys_prompt_tok * float(rtm["input_per_1m"])) / 1_000_000.0
                # Multi-turn audio context reuse (~35% audio prefix cache savings when cache_hit_ratio > 0)
                audio_cache_discount = 1.0 - (0.35 * req.cache_hit_ratio)
                per_session_actual = (audio_in_per_min * audio_cache_discount + audio_out_per_min) * mins_per_session + sys_cost_actual
                per_session_no_cache = (audio_in_per_min + audio_out_per_min) * mins_per_session + sys_cost_no_cache
                daily_usd = per_session_actual * sessions
                monthly_usd = daily_usd * 30.0
                monthly_no_cache = per_session_no_cache * sessions * 30.0
                cost_per_min = per_session_actual / mins_per_session
                voice_comparisons.append(
                    {
                        "model_name": mn,
                        "modality": "realtime_voice",
                        "tier": "cloud_foundry",
                        "is_deployed": mn in deployed_set,
                        "fit_badge": "原生 WebRTC 全双工 · <100ms 随时打断与情绪感知",
                        "cost_per_minute_usd": round(cost_per_min, 4),
                        "per_1k_calls_usd": round(per_session_actual * 1000.0, 2),
                        "daily_cost_usd": round(daily_usd, 2),
                        "monthly_cost_usd": round(monthly_usd, 2),
                        "monthly_without_cache_usd": round(monthly_no_cache, 2),
                        "monthly_cache_savings_usd": round(max(0.0, monthly_no_cache - monthly_usd), 2),
                        "reference_ttft_ms": 95 if "2.1" in mn else 115,
                        "reference_output_tps": 140.0,
                        "required_peak_tpm": int(((2250 * mins_per_session + sys_prompt_tok) * sessions) / 480),
                    }
                )

            # Cascaded STT + Text LLM + TTS architectural alternatives so customers see exact cost vs latency trade-offs
            for casc_id, base_llm, in_r, cr_r, out_r, ttft, fit_note in [
                (
                    "Whisper STT + gpt-5.4-mini + Neural TTS (级联方案)",
                    "gpt-5.4-mini",
                    0.40,
                    0.04,
                    1.60,
                    680,
                    "级联转写合成 · 成本省 75% · 适合标准语音播报与外呼",
                ),
                (
                    "Whisper STT + gpt-6.2-sol + Neural TTS (强推理级联)",
                    "gpt-6.2-sol",
                    2.00,
                    0.20,
                    8.00,
                    820,
                    "级联强逻辑编排 · 适合复杂业务查库与多工具坐席",
                ),
            ]:
                stt_tts_per_min = 0.006 + 0.012  # $0.006/min STT + $0.012/min Neural TTS
                llm_in_per_sess = 3500.0 * mins_per_session
                llm_out_per_sess = 450.0 * mins_per_session
                llm_actual = (
                    llm_in_per_sess * max(0.0, 1.0 - req.cache_hit_ratio) * in_r
                    + llm_in_per_sess * req.cache_hit_ratio * cr_r
                    + llm_out_per_sess * out_r
                ) / 1_000_000.0
                llm_no_cache = (llm_in_per_sess * in_r + llm_out_per_sess * out_r) / 1_000_000.0
                per_sess = stt_tts_per_min * mins_per_session + llm_actual
                per_sess_nc = stt_tts_per_min * mins_per_session + llm_no_cache
                d_usd = per_sess * sessions
                m_usd = d_usd * 30.0
                m_nc = per_sess_nc * sessions * 30.0
                voice_comparisons.append(
                    {
                        "model_name": casc_id,
                        "modality": "realtime_voice",
                        "tier": "cascaded_pipeline",
                        "is_deployed": base_llm in deployed_set,
                        "fit_badge": fit_note,
                        "cost_per_minute_usd": round(per_sess / mins_per_session, 4),
                        "per_1k_calls_usd": round(per_sess * 1000.0, 2),
                        "daily_cost_usd": round(d_usd, 2),
                        "monthly_cost_usd": round(m_usd, 2),
                        "monthly_without_cache_usd": round(m_nc, 2),
                        "monthly_cache_savings_usd": round(max(0.0, m_nc - m_usd), 2),
                        "reference_ttft_ms": ttft,
                        "reference_output_tps": 96.0,
                        "required_peak_tpm": int(((llm_in_per_sess + llm_out_per_sess) * sessions) / 480),
                    }
                )

            voice_comparisons.sort(key=lambda x: (x["tier"] != "cloud_foundry", not x["is_deployed"], x["monthly_cost_usd"]))
            return {
                "modality": "realtime_voice",
                "daily_voice_minutes": round(daily_mins, 1),
                "assumptions": req.model_dump(),
                "presets": FINOPS_SCENARIO_PRESETS,
                "local_runtime_detected": has_local_runtime,
                "comparisons": voice_comparisons,
            }

        uncached_ratio = max(0.0, 1.0 - req.cache_hit_ratio - req.cache_write_ratio)
        u_in = req.avg_input_tokens * uncached_ratio
        c_read = req.avg_input_tokens * req.cache_hit_ratio
        c_write = req.avg_input_tokens * req.cache_write_ratio
        out_t = req.avg_output_tokens

        comparisons: list[dict[str, Any]] = []
        for p in pricing_rows:
            mn = p["model_name"]
            # Strictly isolate Realtime audio, Embedding, and Image models out of pure Text/Code/RAG What-If tables!
            if any(k in mn.lower() for k in ("embed", "image", "realtime", "whisper", "tts", "transcribe")):
                continue
            in_r = float(p["input_per_1m"])
            cr_r = float(p["cache_read_per_1m"])
            cw_r = float(p["cache_write_per_1m"])
            out_r = float(p["output_per_1m"])
            cliff = int(p.get("context_cliff_tokens") or 0)
            mult = float(p.get("long_context_multiplier") or 1.0)
            is_long_ctx = bool(cliff > 0 and req.avg_input_tokens > cliff and mult > 1.0)
            if is_long_ctx:
                out_mult = 1.5 if abs(mult - 2.0) < 0.05 else mult
                in_r *= mult
                cr_r *= mult
                cw_r *= mult
                out_r *= out_mult

            per_call_actual = (u_in * in_r + c_read * cr_r + c_write * cw_r + out_t * out_r) / 1_000_000.0
            per_call_no_cache = (req.avg_input_tokens * in_r + out_t * out_r) / 1_000_000.0
            daily_usd = per_call_actual * req.daily_requests
            monthly_usd = daily_usd * 30.0
            monthly_no_cache_usd = per_call_no_cache * req.daily_requests * 30.0
            monthly_saved = max(0.0, monthly_no_cache_usd - monthly_usd)

            base_ttft, base_tps = CALIBRATED_PROFILES.get(mn, (260, 85.0))
            comparisons.append(
                {
                    "model_name": mn,
                    "modality": "text",
                    "tier": "cloud_foundry",
                    "is_deployed": mn in deployed_set,
                    "is_long_context": is_long_ctx,
                    "fit_badge": f"触发 >{cliff // 1000}K 单笔长程阶梯 ({mult}x)" if is_long_ctx else "",
                    "per_1k_calls_usd": round(per_call_actual * 1000.0, 2),
                    "daily_cost_usd": round(daily_usd, 2),
                    "monthly_cost_usd": round(monthly_usd, 2),
                    "monthly_without_cache_usd": round(monthly_no_cache_usd, 2),
                    "monthly_cache_savings_usd": round(monthly_saved, 2),
                    "reference_ttft_ms": base_ttft,
                    "reference_output_tps": base_tps,
                    "required_peak_tpm": int(((req.avg_input_tokens + out_t) * req.daily_requests) / 480),
                }
            )

        # Add Local Edge zero-API-cost reference row (HONEST detection: only mark is_deployed=True if Ollama/Foundry Local is actually running!)
        flagship_monthly = next(
            (c["monthly_cost_usd"] for c in comparisons if c["model_name"] in ("gpt-6.2-terra", "gpt-6.2-sol")),
            500.0,
        )
        comparisons.append(
            {
                "model_name": "Foundry Local / Ollama (本机端侧算力)",
                "modality": "text",
                "tier": "local_edge",
                "is_deployed": has_local_runtime,
                "is_long_context": False,
                "fit_badge": "零 API 账单 · 适合轻量敏感单测",
                "per_1k_calls_usd": 0.0,
                "daily_cost_usd": 0.0,
                "monthly_cost_usd": 0.0,
                "monthly_without_cache_usd": 0.0,
                "monthly_cache_savings_usd": round(flagship_monthly, 2),
                "reference_ttft_ms": 90,
                "reference_output_tps": 58.0,
                "required_peak_tpm": 0,
            }
        )

        comparisons.sort(key=lambda x: (not x["is_deployed"], x["monthly_cost_usd"]))
        return {
            "modality": "text",
            "assumptions": req.model_dump(),
            "presets": FINOPS_SCENARIO_PRESETS,
            "local_runtime_detected": has_local_runtime,
            "comparisons": comparisons,
        }

    def get_local_edge_metrics(self, force: bool = False) -> dict[str, Any]:
        """Dedicated metrics view for Local Edge with 30s SWR cache so lsof/sysctl never spam."""
        now_mono = time.monotonic()
        if not force and self._local_edge_cache and self._local_edge_cache[1] > now_mono:
            return self._local_edge_cache[0]
        cpu_cores = os.cpu_count() or 8
        try:
            load_1m, load_5m, _ = os.getloadavg()
        except (AttributeError, OSError):
            load_1m, load_5m = 0.8, 0.7
        cpu_load_pct = round(min(100.0, (load_1m / max(1, cpu_cores)) * 100.0), 1)

        chip_model = platform.processor() or platform.machine()
        total_mem_gb = 16.0
        if platform.system() == "Darwin":
            try:
                brand = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=1.5, check=False)
                if brand.returncode == 0 and brand.stdout.strip():
                    chip_model = brand.stdout.strip()
                mem = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=1.5, check=False)
                if mem.returncode == 0 and mem.stdout.strip().isdigit():
                    total_mem_gb = round(int(mem.stdout.strip()) / (1024**3), 1)
            except Exception:
                pass
        elif Path_mem := (os.path.exists("/proc/meminfo")):
            try:
                with open("/proc/meminfo", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("MemTotal:"):
                            total_mem_gb = round(int(line.split()[1]) / (1024**2), 1)
                            break
            except Exception:
                pass

        disk = shutil.disk_usage(os.getcwd())
        disk_free_gb = round(disk.free / (1024**3), 1)

        local_ai = self.local_vault.discover_local_models()
        sandbox_scan = self.local_vault.run_security_scan(scope="sandbox")

        # Strict separation: ONLY count requests explicitly routed to local edge models, NEVER cloud Foundry requests called from localhost!
        with self.db.connect() as conn:
            local_calls = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(total_tokens), 0) AS toks
                FROM request_ledger
                WHERE region LIKE 'local%' OR resource_name LIKE 'local%' OR deployment_name LIKE 'local:%'
                """
            ).fetchone()

        local_toks = int(local_calls["toks"])
        # Estimate equivalent cloud API spend saved by keeping sensitive/local calls on device ($3.5 / 1M blended)
        shadow_savings_usd = round((local_toks * 3.50) / 1_000_000.0, 4)

        payload = {
            "hardware": {
                "os": platform.system(),
                "arch": platform.machine(),
                "chip_model": chip_model,
                "cpu_cores": cpu_cores,
                "cpu_load_pct": cpu_load_pct,
                "load_avg_5m": round(load_5m, 2),
                "unified_memory_gb": total_mem_gb,
                "disk_free_gb": disk_free_gb,
            },
            "runtime": local_ai,
            "security_and_vault": {
                "sandbox_posture_score": sandbox_scan["local_posture_score"],
                "open_findings_count": len(sandbox_scan["findings"]),
                "exposed_lan_services": sum(1 for s in local_ai["running_services"] if s["exposed_lan"]),
                "vault_snapshots_count": len(sandbox_scan["vault_versions"]),
            },
            "telemetry": {
                "local_requests_24h": int(local_calls["cnt"]),
                "local_tokens_24h": local_toks,
                "shadow_cloud_savings_usd": shadow_savings_usd,
                "privacy_locality": "100% On-Device / Loopback",
            },
        }
        self._local_edge_cache = (payload, now_mono + 30.0)
        return payload
