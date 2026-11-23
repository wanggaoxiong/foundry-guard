from __future__ import annotations

import ipaddress
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from .database import Database, utc_now_iso


GEO_PREFIX_HINTS = {
    "103.": "Singapore · SG",
    "52.184.": "Tokyo · JP",
    "20.112.": "East US 2 · US",
    "20.82.": "Sweden Central · SE",
    "185.": "Frankfurt · DE",
    "91.": "London · UK",
    "45.": "São Paulo · BR",
    "127.": "Localhost · Dev",
}


def resolve_geo_location(ip_str: str, explicit_geo: str | None = None) -> str:
    if explicit_geo:
        return explicit_geo
    for prefix, label in GEO_PREFIX_HINTS.items():
        if ip_str.startswith(prefix):
            return label
    try:
        addr = ipaddress.ip_address(ip_str)
        if addr.is_private or addr.is_loopback:
            return "Internal Network · LAN"
    except ValueError:
        pass
    return f"Global Edge · {ip_str.split('.')[0]}.x"


def classify_client_tool(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "codex" in ua:
        return "codex-cli"
    if "cursor" in ua:
        return "cursor-ide"
    if "litellm" in ua:
        return "litellm-proxy"
    if "new-api" in ua or "one-api" in ua:
        return "newapi-gateway"
    if "python" in ua or "httpx" in ua:
        return "python-sdk"
    return user_agent[:28] if user_agent else "openai-sdk"


def extract_4d_tokens(usage: dict[str, Any]) -> dict[str, int]:
    """
    Normalizes 4D token metrics across:
      1) OpenAI / Azure Foundry Responses API (`input_tokens`, `input_tokens_details.cached_tokens`, `output_tokens`)
      2) OpenAI Chat Completions (`prompt_tokens`, `prompt_tokens_details.cached_tokens`, `completion_tokens`)
      3) Anthropic Claude on Foundry (`input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `output_tokens`)
      4) Explicit telemetry fields (`uncached_input_tokens`, `cache_read_tokens`, `cache_write_tokens`)
    """
    if "uncached_input_tokens" in usage or "cache_read_tokens" in usage or "cache_write_tokens" in usage:
        uncached_in = int(usage.get("uncached_input_tokens", 0))
        cache_read = int(usage.get("cache_read_tokens", 0))
        cache_write = int(usage.get("cache_write_tokens", 0))
        output = int(usage.get("output_tokens", usage.get("completion_tokens", 0)))
        reasoning = int(usage.get("reasoning_tokens", 0))
        return {
            "uncached_input_tokens": max(0, uncached_in),
            "cache_read_tokens": max(0, cache_read),
            "cache_write_tokens": max(0, cache_write),
            "output_tokens": max(0, output),
            "reasoning_tokens": max(0, reasoning),
            "total_tokens": max(0, uncached_in + cache_read + cache_write + output),
        }

    # Anthropic style
    if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
        uncached_in = int(usage.get("input_tokens", 0))
        cache_read = int(usage.get("cache_read_input_tokens", 0))
        cache_write = int(usage.get("cache_creation_input_tokens", 0))
        output = int(usage.get("output_tokens", 0))
        return {
            "uncached_input_tokens": max(0, uncached_in),
            "cache_read_tokens": max(0, cache_read),
            "cache_write_tokens": max(0, cache_write),
            "output_tokens": max(0, output),
            "reasoning_tokens": 0,
            "total_tokens": max(0, uncached_in + cache_read + cache_write + output),
        }

    # OpenAI Responses & Chat Completions style (total prompt/input includes cached_tokens)
    raw_input = int(usage.get("input_tokens", usage.get("prompt_tokens", 0)))
    in_details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    cached_read = int(in_details.get("cached_tokens", usage.get("prompt_cache_hit_tokens", 0)))
    cache_write = int(in_details.get("cache_creation_tokens", 0))
    uncached_in = max(0, raw_input - cached_read - cache_write)

    out_details = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    output = int(usage.get("output_tokens", usage.get("completion_tokens", 0)))
    reasoning = int(out_details.get("reasoning_tokens", 0))

    return {
        "uncached_input_tokens": uncached_in,
        "cache_read_tokens": max(0, cached_read),
        "cache_write_tokens": max(0, cache_write),
        "output_tokens": max(0, output),
        "reasoning_tokens": max(0, reasoning),
        "total_tokens": uncached_in + max(0, cached_read) + max(0, cache_write) + max(0, output),
    }


class TelemetryEngine:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get_model_rates(self, model_name: str) -> tuple[float, float, float, float]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT input_per_1m, cache_read_per_1m, cache_write_per_1m, output_per_1m FROM model_pricing WHERE model_name = ?",
                (model_name,),
            ).fetchone()
            if row:
                return float(row[0]), float(row[1]), float(row[2]), float(row[3])
        # Sensible enterprise fallback
        return 2.00, 0.20, 2.50, 8.00

    def calculate_cost(self, model_name: str, tokens_4d: dict[str, int]) -> dict[str, float]:
        in_r, cr_r, cw_r, out_r = self.get_model_rates(model_name)
        u_in = tokens_4d["uncached_input_tokens"]
        c_read = tokens_4d["cache_read_tokens"]
        c_write = tokens_4d["cache_write_tokens"]
        out_t = tokens_4d["output_tokens"]

        actual_cost = (u_in * in_r + c_read * cr_r + c_write * cw_r + out_t * out_r) / 1_000_000.0
        baseline_cost = ((u_in + c_read + c_write) * in_r + out_t * out_r) / 1_000_000.0
        savings = max(0.0, baseline_cost - actual_cost)
        return {
            "cost_usd": round(actual_cost, 6),
            "baseline_cost_usd": round(baseline_cost, 6),
            "cache_savings_usd": round(savings, 6),
            "input_rate_per_1m": in_r,
            "cache_read_rate_per_1m": cr_r,
            "cache_write_rate_per_1m": cw_r,
            "output_rate_per_1m": out_r,
        }

    def record_invocation(
        self,
        *,
        principal_email: str,
        team: str,
        client_ip: str,
        geo_location: str | None,
        user_agent: str,
        auth_mode: str,
        region: str,
        resource_name: str,
        deployment_name: str,
        model_name: str,
        wire_api: str,
        status_code: int,
        ttft_ms: int,
        latency_ms: int,
        usage: dict[str, Any],
        prompt_preview: str,
        override_timestamp: str | None = None,
    ) -> dict[str, Any]:
        tokens_4d = extract_4d_tokens(usage)
        cost_info = self.calculate_cost(model_name, tokens_4d) if status_code < 400 else {
            "cost_usd": 0.0,
            "baseline_cost_usd": 0.0,
            "cache_savings_usd": 0.0,
        }
        req_id = f"req-{secrets.token_hex(6)}"
        ts = override_timestamp or utc_now_iso()
        resolved_geo = resolve_geo_location(client_ip, geo_location)
        tool = classify_client_tool(user_agent)

        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO request_ledger VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    req_id,
                    ts,
                    principal_email,
                    team,
                    client_ip,
                    resolved_geo,
                    tool,
                    auth_mode,
                    region,
                    resource_name,
                    deployment_name,
                    model_name,
                    wire_api,
                    status_code,
                    ttft_ms,
                    latency_ms,
                    tokens_4d["uncached_input_tokens"],
                    tokens_4d["cache_read_tokens"],
                    tokens_4d["cache_write_tokens"],
                    tokens_4d["output_tokens"],
                    tokens_4d["reasoning_tokens"],
                    tokens_4d["total_tokens"],
                    cost_info["cost_usd"],
                    cost_info["baseline_cost_usd"],
                    cost_info["cache_savings_usd"],
                    prompt_preview[:240],
                ),
            )

        return {
            "id": req_id,
            "timestamp": ts,
            "principal_email": principal_email,
            "team": team,
            "client_ip": client_ip,
            "geo_location": resolved_geo,
            "client_tool": tool,
            "auth_mode": auth_mode,
            "region": region,
            "resource_name": resource_name,
            "deployment_name": deployment_name,
            "model_name": model_name,
            "wire_api": wire_api,
            "status_code": status_code,
            "ttft_ms": ttft_ms,
            "latency_ms": latency_ms,
            **tokens_4d,
            **cost_info,
        }

    def get_deployment_watermarks(self) -> list[dict[str, Any]]:
        """Computes live sliding-window RPM & TPM against Azure allocated capacity (combining Gateway + Azure Monitor direct)."""
        cutoff_15m = (datetime.now(timezone.utc) - timedelta(minutes=15)).replace(microsecond=0).isoformat()
        cutoff_30m = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(microsecond=0).isoformat()
        with self.db.connect() as conn:
            deployments = [dict(r) for r in conn.execute("SELECT * FROM foundry_deployments ORDER BY capacity_tpm_k DESC").fetchall()]
            out: list[dict[str, Any]] = []
            for dep in deployments:
                stats = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS req_count,
                        COALESCE(SUM(total_tokens), 0) AS token_sum,
                        COALESCE(SUM(CASE WHEN status_code = 429 THEN 1 ELSE 0 END), 0) AS throttled_429,
                        COALESCE(AVG(ttft_ms), 0) AS avg_ttft_ms
                    FROM request_ledger
                    WHERE region = ? AND deployment_name = ? AND timestamp >= ?
                    """,
                    (dep["region"], dep["deployment_name"], cutoff_15m),
                ).fetchone()
                direct_stats = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(requests_count), 0) AS d_reqs,
                        COALESCE(SUM(total_tokens), 0) AS d_toks
                    FROM cloud_direct_metrics
                    WHERE resource_name = ? AND deployment_name = ? AND bucket_timestamp >= ?
                    """,
                    (dep["resource_name"], dep["deployment_name"], cutoff_30m),
                ).fetchone()

                effective_tpm = max(int(stats["token_sum"]), int(direct_stats["d_toks"]))
                allocated_tpm = int(dep["capacity_tpm_k"]) * 1000
                effective_rpm = max(int(stats["req_count"]), int(direct_stats["d_reqs"]))
                allocated_rpm = int(dep["rpm_limit"])
                tpm_pct = round(min(100.0, (effective_tpm / max(1, allocated_tpm)) * 100.0), 1)
                rpm_pct = round(min(100.0, (effective_rpm / max(1, allocated_rpm)) * 100.0), 1)
                out.append(
                    {
                        **dep,
                        "allocated_tpm": allocated_tpm,
                        "live_tpm": effective_tpm,
                        "tpm_utilization_pct": tpm_pct,
                        "allocated_rpm": allocated_rpm,
                        "live_rpm": effective_rpm,
                        "rpm_utilization_pct": rpm_pct,
                        "throttled_429_count": int(stats["throttled_429"]),
                        "avg_ttft_ms": int(round(stats["avg_ttft_ms"])),
                    }
                )
            return out

    def get_pulse_summary(self) -> dict[str, Any]:
        cutoff_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0).isoformat()
        with self.db.connect() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_requests,
                    COALESCE(SUM(uncached_input_tokens), 0) AS uncached_input_tokens,
                    COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                    COALESCE(SUM(cache_write_tokens), 0) AS cache_write_tokens,
                    COALESCE(SUM(output_tokens), 0) AS output_tokens,
                    COALESCE(SUM(reasoning_tokens), 0) AS reasoning_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd,
                    COALESCE(SUM(baseline_cost_usd), 0.0) AS baseline_cost_usd,
                    COALESCE(SUM(cache_savings_usd), 0.0) AS cache_savings_usd,
                    COALESCE(SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END), 0) AS blocked_or_error_count
                FROM request_ledger
                WHERE timestamp >= ?
                """,
                (cutoff_24h,),
            ).fetchone()

            by_caller = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT principal_email, team, COUNT(*) AS calls, ROUND(SUM(cost_usd), 4) AS cost_usd, SUM(total_tokens) AS tokens
                    FROM request_ledger
                    WHERE timestamp >= ?
                    GROUP BY principal_email, team
                    ORDER BY cost_usd DESC
                    LIMIT 6
                    """,
                    (cutoff_24h,),
                ).fetchall()
            ]

            by_region = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT region, COUNT(*) AS calls, ROUND(SUM(cost_usd), 4) AS cost_usd, SUM(cache_read_tokens) AS cache_read_tokens
                    FROM request_ledger
                    WHERE timestamp >= ?
                    GROUP BY region
                    ORDER BY cost_usd DESC
                    """,
                    (cutoff_24h,),
                ).fetchall()
            ]

            resources = [dict(r) for r in conn.execute("SELECT * FROM foundry_resources").fetchall()]
            alerts_count = conn.execute("SELECT COUNT(*) AS cnt FROM alert_events WHERE created_at >= ?", (cutoff_24h,)).fetchone()["cnt"]

            # 3-Path Source Breakdown: Built-in Gateway (:8787) vs External LiteLLM/NewAPI vs Direct Azure Monitor
            ext_gw_agg = conn.execute(
                """
                SELECT COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS tokens, ROUND(COALESCE(SUM(cost_usd), 0.0), 4) AS cost_usd
                FROM request_ledger
                WHERE timestamp >= ? AND client_tool IN ('litellm-proxy', 'newapi-gateway')
                """,
                (cutoff_24h,),
            ).fetchone()

            direct_agg = conn.execute(
                """
                SELECT
                    COALESCE(SUM(requests_count), 0) AS calls,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                    COALESCE(SUM(output_tokens), 0) AS output_tokens,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    ROUND(COALESCE(SUM(estimated_cost_usd), 0.0), 4) AS cost_usd
                FROM cloud_direct_metrics
                WHERE bucket_timestamp >= ?
                """,
                (cutoff_24h,),
            ).fetchone()

            direct_by_deployment = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT resource_name, region, deployment_name, model_name,
                           SUM(requests_count) AS calls,
                           SUM(prompt_tokens) AS prompt_tokens,
                           SUM(cache_read_tokens) AS cache_read_tokens,
                           SUM(output_tokens) AS output_tokens,
                           SUM(total_tokens) AS total_tokens,
                           ROUND(SUM(estimated_cost_usd), 4) AS cost_usd,
                           MAX(bucket_timestamp) AS latest_bucket
                    FROM cloud_direct_metrics
                    WHERE bucket_timestamp >= ?
                    GROUP BY resource_name, region, deployment_name, model_name
                    ORDER BY latest_bucket DESC, total_tokens DESC
                    LIMIT 12
                    """,
                    (cutoff_24h,),
                ).fetchall()
            ]

        # Calculate Security Posture Score (0-100) + actionable findings
        score = 100
        findings: list[dict[str, Any]] = []
        for r in resources:
            if not r["diagnostic_logging"]:
                score -= 8
                findings.append(
                    {
                        "resource_id": r["id"],
                        "resource_name": r["name"],
                        "region": r["region"],
                        "issue": f"{r['name']} ({r['region']}) 尚未开启 Diagnostic Settings 全量调用审计日志",
                        "action": "enable_diagnostics",
                    }
                )
            if r["security_mode"] != "entra_rbac" and not r["disable_local_auth"]:
                score -= 4
                findings.append(
                    {
                        "resource_id": r["id"],
                        "resource_name": r["name"],
                        "region": r["region"],
                        "issue": f"{r['name']} 仍允许静态明文 Key 访问，建议切换至 Entra RBAC 免密或启用自动轮换",
                        "action": "harden_entra_rbac",
                    }
                )

        total_prompt = int(agg["uncached_input_tokens"]) + int(agg["cache_read_tokens"]) + int(agg["cache_write_tokens"])
        cache_hit_rate = round((int(agg["cache_read_tokens"]) / max(1, total_prompt)) * 100.0, 1)

        return {
            "security_score": max(60, score),
            "security_findings": findings,
            "window_24h": {
                "total_requests": int(agg["total_requests"]),
                "uncached_input_tokens": int(agg["uncached_input_tokens"]),
                "cache_read_tokens": int(agg["cache_read_tokens"]),
                "cache_write_tokens": int(agg["cache_write_tokens"]),
                "output_tokens": int(agg["output_tokens"]),
                "reasoning_tokens": int(agg["reasoning_tokens"]),
                "total_tokens": int(agg["total_tokens"]),
                "cache_hit_rate_pct": cache_hit_rate,
                "total_cost_usd": round(float(agg["total_cost_usd"]), 4),
                "baseline_cost_usd": round(float(agg["baseline_cost_usd"]), 4),
                "cache_savings_usd": round(float(agg["cache_savings_usd"]), 4),
                "blocked_or_error_count": int(agg["blocked_or_error_count"]),
                "alerts_triggered": int(alerts_count),
            },
            "three_path_sources": {
                "builtin_gateway": {
                    "calls": max(0, int(agg["total_requests"]) - int(ext_gw_agg["calls"])),
                    "tokens": max(0, int(agg["total_tokens"]) - int(ext_gw_agg["tokens"])),
                    "cost_usd": round(max(0.0, float(agg["total_cost_usd"]) - float(ext_gw_agg["cost_usd"])), 4),
                },
                "external_gateways": {
                    "calls": int(ext_gw_agg["calls"]),
                    "tokens": int(ext_gw_agg["tokens"]),
                    "cost_usd": float(ext_gw_agg["cost_usd"]),
                },
                "azure_monitor_direct": {
                    "calls": int(direct_agg["calls"]),
                    "prompt_tokens": int(direct_agg["prompt_tokens"]),
                    "cache_read_tokens": int(direct_agg["cache_read_tokens"]),
                    "output_tokens": int(direct_agg["output_tokens"]),
                    "total_tokens": int(direct_agg["total_tokens"]),
                    "cost_usd": float(direct_agg["cost_usd"]),
                    "by_deployment": direct_by_deployment,
                },
            },
            "top_callers": by_caller,
            "by_region": by_region,
            "watermarks": self.get_deployment_watermarks(),
        }
