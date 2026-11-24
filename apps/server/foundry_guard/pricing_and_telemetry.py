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

    def get_pulse_summary(
        self,
        path_filter: str = "all",
        account_id: str | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        cutoff_24h = (now_utc - timedelta(hours=24)).isoformat()

        with self.db.connect() as conn:
            sub_map = {
                r["subscription_id"]: dict(r)
                for r in conn.execute("SELECT * FROM subscription_registry").fetchall()
            }
            all_resources = [dict(r) for r in conn.execute("SELECT * FROM foundry_resources").fetchall()]
            resources: list[dict[str, Any]] = []
            res_by_name: dict[str, dict[str, Any]] = {}
            for r in all_resources:
                sm = sub_map.get(r["subscription_id"], {})
                r["subscription_name"] = sm.get("subscription_name") or r["subscription_id"][:12]
                r["account_id"] = sm.get("account_id", "acct-host-default")
                r["account_alias"] = sm.get("account_alias", "本机默认 Azure CLI 账号")
                if account_id and r["account_id"] != account_id:
                    continue
                if subscription_id and r["subscription_id"] != subscription_id:
                    continue
                resources.append(r)
                res_by_name[r["name"]] = r

            scoped = bool(account_id or subscription_id)
            raw_ledger = [
                dict(r)
                for r in conn.execute("SELECT * FROM request_ledger WHERE timestamp >= ?", (cutoff_24h,)).fetchall()
            ]
            raw_direct = [
                dict(r)
                for r in conn.execute("SELECT * FROM cloud_direct_metrics WHERE bucket_timestamp >= ?", (cutoff_24h,)).fetchall()
            ]
            alerts_count = conn.execute("SELECT COUNT(*) AS cnt FROM alert_events WHERE created_at >= ?", (cutoff_24h,)).fetchone()["cnt"]

        # Filter by Account / Subscription scope if requested
        ledger_rows = [r for r in raw_ledger if (not scoped or r["resource_name"] in res_by_name)]
        direct_rows = [d for d in raw_direct if (not scoped or d["resource_name"] in res_by_name)]

        # Smart Deduplication: subtract only live-upstream-forwarded gateway rows in matching (resource, deployment, hour) so we never double-count!
        live_forwarded_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
        for r in ledger_rows:
            if str(r.get("prompt_preview") or "").startswith("[Live ") and int(r["status_code"]) < 400:
                hr_key = str(r["timestamp"])[:13]
                k = (r["resource_name"], r["deployment_name"], hr_key)
                slot = live_forwarded_by_key.setdefault(k, {"reqs": 0, "prompt": 0, "cache_read": 0, "output": 0})
                slot["reqs"] += 1
                slot["prompt"] += int(r["uncached_input_tokens"]) + int(r["cache_read_tokens"]) + int(r["cache_write_tokens"])
                slot["cache_read"] += int(r["cache_read_tokens"])
                slot["output"] += int(r["output_tokens"])

        net_direct_rows: list[dict[str, Any]] = []
        for d in direct_rows:
            hr_key = str(d["bucket_timestamp"])[:13]
            ded = live_forwarded_by_key.get((d["resource_name"], d["deployment_name"], hr_key))
            reqs = int(d["requests_count"])
            p_tok = int(d["prompt_tokens"])
            cr_tok = int(d["cache_read_tokens"])
            out_tok = int(d["output_tokens"])
            if ded:
                sub_r = min(reqs, ded["reqs"])
                sub_p = min(p_tok, ded["prompt"])
                sub_cr = min(cr_tok, ded["cache_read"])
                sub_o = min(out_tok, ded["output"])
                reqs -= sub_r
                p_tok -= sub_p
                cr_tok -= sub_cr
                out_tok -= sub_o
                ded["reqs"] -= sub_r
                ded["prompt"] -= sub_p
                ded["cache_read"] -= sub_cr
                ded["output"] -= sub_o
            if reqs <= 0 and p_tok <= 0 and out_tok <= 0:
                continue
            uncached_in = max(0, p_tok - cr_tok)
            cost_calc = self.calculate_cost(
                d["model_name"],
                {
                    "uncached_input_tokens": uncached_in,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": 0,
                    "output_tokens": out_tok,
                },
            )
            net_direct_rows.append(
                {
                    **d,
                    "requests_count": max(1, reqs),
                    "uncached_input_tokens": uncached_in,
                    "cache_read_tokens": cr_tok,
                    "output_tokens": out_tok,
                    "total_tokens": uncached_in + cr_tok + out_tok,
                    "cost_usd": cost_calc["cost_usd"],
                    "baseline_cost_usd": cost_calc["baseline_cost_usd"],
                    "cache_savings_usd": cost_calc["cache_savings_usd"],
                }
            )

        builtin_rows = [r for r in ledger_rows if r["client_tool"] not in ("litellm-proxy", "newapi-gateway")]
        external_rows = [r for r in ledger_rows if r["client_tool"] in ("litellm-proxy", "newapi-gateway")]

        # Always compute 3-Path Source Totals (so the 3 cards always show full visibility!)
        direct_by_dep_map: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for nd in net_direct_rows:
            dk = (nd["resource_name"], nd["region"], nd["deployment_name"], nd["model_name"])
            item = direct_by_dep_map.setdefault(
                dk,
                {
                    "resource_name": nd["resource_name"],
                    "region": nd["region"],
                    "deployment_name": nd["deployment_name"],
                    "model_name": nd["model_name"],
                    "calls": 0,
                    "prompt_tokens": 0,
                    "cache_read_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "latest_bucket": nd["bucket_timestamp"],
                },
            )
            item["calls"] += nd["requests_count"]
            item["prompt_tokens"] += nd["uncached_input_tokens"] + nd["cache_read_tokens"]
            item["cache_read_tokens"] += nd["cache_read_tokens"]
            item["output_tokens"] += nd["output_tokens"]
            item["total_tokens"] += nd["total_tokens"]
            item["cost_usd"] = round(item["cost_usd"] + nd["cost_usd"], 4)
            if nd["bucket_timestamp"] > item["latest_bucket"]:
                item["latest_bucket"] = nd["bucket_timestamp"]

        direct_by_deployment = sorted(direct_by_dep_map.values(), key=lambda x: x["total_tokens"], reverse=True)[:12]

        three_path_sources = {
            "builtin_gateway": {
                "calls": len(builtin_rows),
                "tokens": sum(int(r["total_tokens"]) for r in builtin_rows),
                "cost_usd": round(sum(float(r["cost_usd"]) for r in builtin_rows), 4),
            },
            "external_gateways": {
                "calls": len(external_rows),
                "tokens": sum(int(r["total_tokens"]) for r in external_rows),
                "cost_usd": round(sum(float(r["cost_usd"]) for r in external_rows), 4),
            },
            "azure_monitor_direct": {
                "calls": sum(nd["requests_count"] for nd in net_direct_rows),
                "prompt_tokens": sum(nd["uncached_input_tokens"] + nd["cache_read_tokens"] for nd in net_direct_rows),
                "cache_read_tokens": sum(nd["cache_read_tokens"] for nd in net_direct_rows),
                "output_tokens": sum(nd["output_tokens"] for nd in net_direct_rows),
                "total_tokens": sum(nd["total_tokens"] for nd in net_direct_rows),
                "cost_usd": round(sum(nd["cost_usd"] for nd in net_direct_rows), 4),
                "by_deployment": direct_by_deployment,
            },
        }

        # Apply active path_filter ("all" | "direct" | "builtin" | "external") to unified KPIs, Callers, Regions, Models!
        inc_builtin = path_filter in ("all", "builtin")
        inc_external = path_filter in ("all", "external")
        inc_direct = path_filter in ("all", "direct")

        active_ledger = (builtin_rows if inc_builtin else []) + (external_rows if inc_external else [])
        active_direct = net_direct_rows if inc_direct else []

        tot_reqs = len(active_ledger) + sum(d["requests_count"] for d in active_direct)
        u_in = sum(int(r["uncached_input_tokens"]) for r in active_ledger) + sum(d["uncached_input_tokens"] for d in active_direct)
        c_read = sum(int(r["cache_read_tokens"]) for r in active_ledger) + sum(d["cache_read_tokens"] for d in active_direct)
        c_write = sum(int(r["cache_write_tokens"]) for r in active_ledger)
        out_toks = sum(int(r["output_tokens"]) for r in active_ledger) + sum(d["output_tokens"] for d in active_direct)
        reas_toks = sum(int(r["reasoning_tokens"]) for r in active_ledger)
        tot_toks = u_in + c_read + c_write + out_toks
        tot_cost = round(sum(float(r["cost_usd"]) for r in active_ledger) + sum(float(d["cost_usd"]) for d in active_direct), 4)
        base_cost = round(sum(float(r["baseline_cost_usd"]) for r in active_ledger) + sum(float(d["baseline_cost_usd"]) for d in active_direct), 4)
        saved_cost = round(max(0.0, base_cost - tot_cost), 4)
        blocked_cnt = sum(1 for r in active_ledger if int(r["status_code"]) >= 400)

        # Unified Top Callers & Attribution (Gateway Identities + Direct Cloud Bypass Identities!)
        caller_map: dict[str, dict[str, Any]] = {}
        for r in active_ledger:
            key = r["principal_email"]
            src_type = "external_gateway" if r["client_tool"] in ("litellm-proxy", "newapi-gateway") else "builtin_gateway"
            c = caller_map.setdefault(
                key,
                {"principal_email": key, "team": r["team"], "source_type": src_type, "calls": 0, "cost_usd": 0.0, "tokens": 0},
            )
            c["calls"] += 1
            c["cost_usd"] += float(r["cost_usd"])
            c["tokens"] += int(r["total_tokens"])

        for d in active_direct:
            r_meta = res_by_name.get(d["resource_name"], {})
            acct_label = r_meta.get("account_alias", "Azure Direct")
            key = f"⚡ 云端直连旁路 · {d['resource_name']}"
            c = caller_map.setdefault(
                key,
                {
                    "principal_email": key,
                    "team": f"未过网关直连 ({d['region']} · {acct_label[:16]})",
                    "source_type": "azure_monitor_direct",
                    "calls": 0,
                    "cost_usd": 0.0,
                    "tokens": 0,
                },
            )
            c["calls"] += d["requests_count"]
            c["cost_usd"] += float(d["cost_usd"])
            c["tokens"] += int(d["total_tokens"])

        by_caller = sorted(
            [{**v, "cost_usd": round(v["cost_usd"], 4)} for v in caller_map.values()],
            key=lambda x: (x["cost_usd"], x["tokens"]),
            reverse=True,
        )[:10]

        # Unified Region Breakdown
        region_map: dict[str, dict[str, Any]] = {}
        for r in active_ledger:
            reg = r["region"]
            rm = region_map.setdefault(reg, {"region": reg, "calls": 0, "tokens": 0, "cost_usd": 0.0, "cache_read_tokens": 0, "direct_calls": 0, "gateway_calls": 0})
            rm["calls"] += 1
            rm["gateway_calls"] += 1
            rm["tokens"] += int(r["total_tokens"])
            rm["cost_usd"] += float(r["cost_usd"])
            rm["cache_read_tokens"] += int(r["cache_read_tokens"])

        for d in active_direct:
            reg = d["region"]
            rm = region_map.setdefault(reg, {"region": reg, "calls": 0, "tokens": 0, "cost_usd": 0.0, "cache_read_tokens": 0, "direct_calls": 0, "gateway_calls": 0})
            rm["calls"] += d["requests_count"]
            rm["direct_calls"] += d["requests_count"]
            rm["tokens"] += int(d["total_tokens"])
            rm["cost_usd"] += float(d["cost_usd"])
            rm["cache_read_tokens"] += int(d["cache_read_tokens"])

        by_region = sorted(
            [{**v, "cost_usd": round(v["cost_usd"], 4)} for v in region_map.values()],
            key=lambda x: (x["cost_usd"], x["tokens"]),
            reverse=True,
        )

        # Unified Model 4D Breakdown (for Bar & Donut Charts)
        model_map: dict[str, dict[str, Any]] = {}
        for r in active_ledger:
            mn = r["model_name"]
            mm = model_map.setdefault(
                mn,
                {
                    "model_name": mn,
                    "calls": 0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                },
            )
            mm["calls"] += 1
            mm["uncached_input_tokens"] += int(r["uncached_input_tokens"])
            mm["cache_read_tokens"] += int(r["cache_read_tokens"])
            mm["cache_write_tokens"] += int(r["cache_write_tokens"])
            mm["output_tokens"] += int(r["output_tokens"])
            mm["total_tokens"] += int(r["total_tokens"])
            mm["cost_usd"] += float(r["cost_usd"])

        for d in active_direct:
            mn = d["model_name"]
            mm = model_map.setdefault(
                mn,
                {
                    "model_name": mn,
                    "calls": 0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                },
            )
            mm["calls"] += d["requests_count"]
            mm["uncached_input_tokens"] += int(d["uncached_input_tokens"])
            mm["cache_read_tokens"] += int(d["cache_read_tokens"])
            mm["output_tokens"] += int(d["output_tokens"])
            mm["total_tokens"] += int(d["total_tokens"])
            mm["cost_usd"] += float(d["cost_usd"])

        by_model = sorted(
            [{**v, "cost_usd": round(v["cost_usd"], 4)} for v in model_map.values()],
            key=lambda x: (x["cost_usd"], x["total_tokens"]),
            reverse=True,
        )[:10]

        # Multi-Account / Multi-Subscription Chargeback Breakdown
        acct_sub_map: dict[str, dict[str, Any]] = {}
        for r in active_ledger:
            rmeta = res_by_name.get(r["resource_name"], {})
            sub_name = rmeta.get("subscription_name", "Default Subscription")
            acct_alias = rmeta.get("account_alias", "Default Account")
            lbl = f"{acct_alias[:14]} · {sub_name[:22]}"
            slot = acct_sub_map.setdefault(lbl, {"label": lbl, "calls": 0, "tokens": 0, "cost_usd": 0.0})
            slot["calls"] += 1
            slot["tokens"] += int(r["total_tokens"])
            slot["cost_usd"] += float(r["cost_usd"])

        for d in active_direct:
            rmeta = res_by_name.get(d["resource_name"], {})
            sub_name = rmeta.get("subscription_name", "Default Subscription")
            acct_alias = rmeta.get("account_alias", "Default Account")
            lbl = f"{acct_alias[:14]} · {sub_name[:22]}"
            slot = acct_sub_map.setdefault(lbl, {"label": lbl, "calls": 0, "tokens": 0, "cost_usd": 0.0})
            slot["calls"] += d["requests_count"]
            slot["tokens"] += int(d["total_tokens"])
            slot["cost_usd"] += float(d["cost_usd"])

        by_account_sub = sorted(
            [{**v, "cost_usd": round(v["cost_usd"], 4)} for v in acct_sub_map.values()],
            key=lambda x: (x["cost_usd"], x["tokens"]),
            reverse=True,
        )

        # 24-Hour Hourly 3-Path Time-Series Trend (for Area Line & Stacked Bar Charts)
        current_hour = now_utc.replace(minute=0, second=0, microsecond=0)
        hourly_buckets: dict[str, dict[str, Any]] = {}
        for i in range(23, -1, -1):
            dt_h = current_hour - timedelta(hours=i)
            h_prefix = dt_h.strftime("%Y-%m-%dT%H")
            hourly_buckets[h_prefix] = {
                "hour_key": h_prefix,
                "label": dt_h.strftime("%H:00"),
                "direct_calls": 0,
                "builtin_calls": 0,
                "external_calls": 0,
                "direct_tokens": 0,
                "builtin_tokens": 0,
                "external_tokens": 0,
                "direct_cost_usd": 0.0,
                "builtin_cost_usd": 0.0,
                "external_cost_usd": 0.0,
            }

        if inc_builtin:
            for r in builtin_rows:
                hp = str(r["timestamp"])[:13]
                if hp in hourly_buckets:
                    hourly_buckets[hp]["builtin_calls"] += 1
                    hourly_buckets[hp]["builtin_tokens"] += int(r["total_tokens"])
                    hourly_buckets[hp]["builtin_cost_usd"] += float(r["cost_usd"])

        if inc_external:
            for r in external_rows:
                hp = str(r["timestamp"])[:13]
                if hp in hourly_buckets:
                    hourly_buckets[hp]["external_calls"] += 1
                    hourly_buckets[hp]["external_tokens"] += int(r["total_tokens"])
                    hourly_buckets[hp]["external_cost_usd"] += float(r["cost_usd"])

        if inc_direct:
            for d in net_direct_rows:
                hp = str(d["bucket_timestamp"])[:13]
                if hp in hourly_buckets:
                    hourly_buckets[hp]["direct_calls"] += d["requests_count"]
                    hourly_buckets[hp]["direct_tokens"] += int(d["total_tokens"])
                    hourly_buckets[hp]["direct_cost_usd"] += float(d["cost_usd"])

        timeseries_24h = []
        for b in hourly_buckets.values():
            b["direct_cost_usd"] = round(b["direct_cost_usd"], 4)
            b["builtin_cost_usd"] = round(b["builtin_cost_usd"], 4)
            b["external_cost_usd"] = round(b["external_cost_usd"], 4)
            b["total_calls"] = b["direct_calls"] + b["builtin_calls"] + b["external_calls"]
            b["total_tokens"] = b["direct_tokens"] + b["builtin_tokens"] + b["external_tokens"]
            b["total_cost_usd"] = round(b["direct_cost_usd"] + b["builtin_cost_usd"] + b["external_cost_usd"], 4)
            timeseries_24h.append(b)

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

        total_prompt = u_in + c_read + c_write
        cache_hit_rate = round((c_read / max(1, total_prompt)) * 100.0, 1)

        return {
            "path_filter": path_filter,
            "security_score": max(60, score),
            "security_findings": findings,
            "window_24h": {
                "total_requests": tot_reqs,
                "uncached_input_tokens": u_in,
                "cache_read_tokens": c_read,
                "cache_write_tokens": c_write,
                "output_tokens": out_toks,
                "reasoning_tokens": reas_toks,
                "total_tokens": tot_toks,
                "cache_hit_rate_pct": cache_hit_rate,
                "total_cost_usd": tot_cost,
                "baseline_cost_usd": base_cost,
                "cache_savings_usd": saved_cost,
                "blocked_or_error_count": blocked_cnt,
                "alerts_triggered": int(alerts_count),
            },
            "three_path_sources": three_path_sources,
            "top_callers": by_caller,
            "by_region": by_region,
            "by_model": by_model,
            "by_account_sub": by_account_sub,
            "timeseries_24h": timeseries_24h,
            "watermarks": self.get_deployment_watermarks(),
        }
