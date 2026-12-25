from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from .crypto_and_redaction import redact_sensitive_text
from .database import Database, utc_now_iso
from .pricing_and_telemetry import (
    TelemetryEngine,
    add_ledger_row_to_direct_dedup,
    deduplicate_bridge_ledger_rows,
    net_direct_bucket_tokens,
    new_direct_dedup_slot,
)


def is_simulated_row(row: dict[str, Any]) -> bool:
    rid = str(row.get("id") or "")
    email = str(row.get("principal_email") or "")
    prev = str(row.get("prompt_preview") or "")
    if email == "canary-sim@sandbox.local" or rid.startswith("req-seed-"):
        return True
    # `[Governed Sandbox Inference` also covers X-FG-Dry-Run rows (`[Governed Sandbox Inference] X-FG-Dry-Run simulated`)
    if any(tag in prev for tag in ("[Verified /v1/responses", "[Multi-Geo Burst Anomaly Probe]", "[Governed Sandbox Inference")):
        return True
    return False


class UnifiedLedgerAndTopologyEngine:
    """
    Powers:
      1) 5-Dimensional "All-in-One Unified Ledger (全链路一本账)" with complete 4D Token columns
         (Uncached Input, Cache Read, Cache Write, Output) across:
         - Key Usage Time & Zombie/Off-Hours Lifecycle (`by_key_lifecycle`)
         - Model 4D Economics & Latency (`by_model_4d`)
         - Time & Shift Heatmap (`by_time_shift`: Work-Hours vs Late-Night Off-Hours)
         - Subscription / Resource / Team Chargeback (`by_org_sub`)
         - Unified Chronological 4D Stream (`unified_stream` merging Gateway + External + Direct Cloud)
      2) Interactive Full-Link Dynamic Architecture Topology (`get_live_topology`)
      3) One-Click Simulated Drill Data Cleanup (`cleanup_simulated_drills`)
    """

    def __init__(self, db: Database, telemetry: TelemetryEngine, azure_ctl: Any, gh_copilot: Any) -> None:
        self.db = db
        self.telemetry = telemetry
        self.azure_ctl = azure_ctl
        self.gh_copilot = gh_copilot

    def cleanup_simulated_drills(self) -> dict[str, Any]:
        """Removes built-in drill/probe rows & drill alerts from Live DB and restores accidentally frozen default slot."""
        with self.db.connect() as conn:
            del_ledger = conn.execute(
                """
                DELETE FROM request_ledger
                WHERE principal_email = 'canary-sim@sandbox.local'
                   OR id LIKE 'req-seed-%'
                   OR prompt_preview LIKE '%Telemetry Probe]%'
                   OR prompt_preview LIKE '%Anomaly Probe]%'
                   OR prompt_preview = '[Governed Sandbox Inference]'
                """
            ).rowcount
            del_alerts = conn.execute(
                """
                DELETE FROM alert_events
                WHERE principal_email = 'canary-sim@sandbox.local'
                   OR rule_name = 'Connectivity Verification'
                   OR auto_action_taken = 'connectivity_probe_ok'
                """
            ).rowcount
            unfrozen = conn.execute(
                "UPDATE principals SET status = 'active', budget_exceeded_until = '' WHERE id = 'usr-admin-live' AND status = 'frozen'"
            ).rowcount
        return {
            "status": "cleaned",
            "deleted_simulated_ledger_rows": del_ledger,
            "deleted_drill_alerts": del_alerts,
            "unfrozen_default_admin": unfrozen,
        }

    def get_unified_ledger_analytics(
        self,
        *,
        window_hours: int = 168,
        include_simulated: bool = True,
        region_filter: str = "",
        model_filter: str = "",
        account_id: str | None = None,
        subscription_id: str | None = None,
        utc_offset_minutes: int | None = None,
        stream_limit: int = 200,
        workspace_mode: str = "azure_live",
    ) -> dict[str, Any]:
        win_h = max(1, min(8760, int(window_hours)))
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        cutoff_iso = (now_dt - timedelta(hours=win_h)).isoformat()
        utc_today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        utc_month = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        viewer_tz = (
            timezone(timedelta(minutes=max(-840, min(840, int(utc_offset_minutes)))))
            if utc_offset_minutes is not None
            else None
        )

        with self.db.connect() as conn:
            principals = [dict(r) for r in conn.execute("SELECT * FROM principals ORDER BY created_at ASC").fetchall()]
            all_resources = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM foundry_resources").fetchall()}
            sub_map = {r["subscription_id"]: dict(r) for r in conn.execute("SELECT * FROM subscription_registry").fetchall()}
            accts_map = {r["id"]: r["alias"] for r in conn.execute("SELECT id, alias FROM cloud_accounts").fetchall()}
            gw_nodes = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM gateway_nodes").fetchall()}
            dep_rows = [dict(r) for r in conn.execute("SELECT * FROM foundry_deployments").fetchall()]
            raw_ledger = [
                dict(r)
                for r in conn.execute("SELECT * FROM request_ledger WHERE timestamp >= ? ORDER BY timestamp DESC", (cutoff_iso,)).fetchall()
            ]
            all_time_key_stats = {
                r["principal_email"]: dict(r)
                for r in conn.execute(
                    """
                    SELECT principal_email,
                           MIN(timestamp) AS first_used_at,
                           MAX(timestamp) AS last_used_at,
                           COUNT(DISTINCT client_ip) AS distinct_ips,
                           COUNT(*) AS lifetime_calls
                    FROM request_ledger
                    GROUP BY principal_email
                    """
                ).fetchall()
            }
            day_spend_map = {
                r["principal_email"]: float(r["s"])
                for r in conn.execute(
                    "SELECT principal_email, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? GROUP BY principal_email",
                    (utc_today,),
                ).fetchall()
            }
            month_spend_map = {
                r["principal_email"]: float(r["s"])
                for r in conn.execute(
                    "SELECT principal_email, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? GROUP BY principal_email",
                    (utc_month,),
                ).fetchall()
            }
            raw_direct = [
                dict(r)
                for r in conn.execute("SELECT * FROM cloud_direct_metrics WHERE bucket_timestamp >= ? ORDER BY bucket_timestamp DESC", (cutoff_iso,)).fetchall()
            ]
            direct_tier_map = {
                r["bucket_id"]: (str(r["service_tier"] or "default"), int(r["max_prompt_tokens"] or 0))
                for r in conn.execute("SELECT bucket_id, service_tier, max_prompt_tokens FROM cloud_direct_bucket_tiers").fetchall()
            }

        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        scoped = bool(account_id or subscription_id or allowed_subs is not None)
        resources: dict[str, dict[str, Any]] = {}
        for rn, r_obj in all_resources.items():
            s_meta = sub_map.get(r_obj["subscription_id"], {})
            r_acct_id = s_meta.get("account_id", "acct-host-default")
            if allowed_subs is not None and r_obj["subscription_id"] not in allowed_subs:
                continue
            if account_id and r_acct_id != account_id:
                continue
            if subscription_id and r_obj["subscription_id"] != subscription_id:
                continue
            resources[rn] = r_obj

        dep_sku_map = {(d["resource_name"], d["deployment_name"]): str(d.get("sku") or "GlobalStandard") for d in dep_rows}
        dep_res_fallback = {
            d["deployment_name"]: (d["resource_name"], d["region"])
            for d in dep_rows
            if (not scoped or d["resource_name"] in resources)
        }

        simulated_count = sum(1 for r in raw_ledger if is_simulated_row(r))
        pre_ledger: list[dict[str, Any]] = []
        for r in raw_ledger:
            is_sim = is_simulated_row(r)
            if not include_simulated and is_sim:
                continue
            r = dict(r)
            r["is_simulated"] = is_sim
            if str(r["resource_name"]).startswith("newapi:"):
                nid = str(r["resource_name"]).split("newapi:", 1)[1]
                gn = gw_nodes.get(nid, {})
                gn_up = str(gn.get("upstream_resource_name") or "").strip()
                if gn_up and gn_up in all_resources:
                    r["resource_name"] = gn_up
                    if gn.get("upstream_region") and gn.get("upstream_region") != "multi-region":
                        r["region"] = gn["upstream_region"]
                elif r["deployment_name"] in dep_res_fallback:
                    r["resource_name"], r["region"] = dep_res_fallback[r["deployment_name"]]
            elif r["client_tool"] == "litellm-proxy" and r["resource_name"] not in all_resources and r["deployment_name"] in dep_res_fallback:
                r["resource_name"], r["region"] = dep_res_fallback[r["deployment_name"]]
            if scoped and r["resource_name"] not in resources:
                continue
            if region_filter and r["region"] != region_filter:
                continue
            if model_filter and r["model_name"] != model_filter and r["deployment_name"] != model_filter:
                continue
            pre_ledger.append(r)

        deduped_pre = deduplicate_bridge_ledger_rows(pre_ledger)

        filtered_ledger: list[dict[str, Any]] = []
        empty_probes_excluded = 0
        for r in deduped_pre:
            if int(r["status_code"]) < 400 and int(r["total_tokens"]) == 0:
                empty_probes_excluded += 1
                continue
            sku = dep_sku_map.get((r["resource_name"], r["deployment_name"]), "GlobalStandard")
            if int(r["status_code"]) < 400:
                c_calc = self.telemetry.calculate_cost(
                    r["model_name"],
                    {
                        "uncached_input_tokens": int(r["uncached_input_tokens"]),
                        "cache_read_tokens": int(r["cache_read_tokens"]),
                        "cache_write_tokens": int(r["cache_write_tokens"]),
                        "cache_write_long_tokens": int(r.get("cache_write_long_tokens") or 0),
                        "output_tokens": int(r["output_tokens"]),
                    },
                    sku=sku,
                    service_tier=str(r.get("service_tier") or "default"),
                )
            else:
                rates_i = self.telemetry.get_model_rates_info(r["model_name"])
                c_calc = {
                    "input_cost_usd": 0.0,
                    "cache_read_cost_usd": 0.0,
                    "cache_write_cost_usd": 0.0,
                    "cache_write_long_cost_usd": 0.0,
                    "output_cost_usd": 0.0,
                    "cost_usd": 0.0,
                    "baseline_cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "input_rate_per_1m": rates_i["input_per_1m"],
                    "cache_read_rate_per_1m": rates_i["cache_read_per_1m"],
                    "cache_write_rate_per_1m": rates_i["cache_write_per_1m"],
                    "cache_write_long_rate_per_1m": rates_i["cache_write_long_effective_per_1m"],
                    "output_rate_per_1m": rates_i["output_per_1m"],
                    "rate_source": rates_i["rate_source"],
                }
            r.update(c_calc)
            filtered_ledger.append(r)

        # Deduplicate direct Azure Monitor buckets against live/external gateway rows in matching (resource, deployment, hour)
        dedup_map: dict[tuple[str, str, str], dict[str, int]] = {}
        for r in filtered_ledger:
            is_live_b = str(r.get("prompt_preview") or "").startswith("[Live ")
            is_ext = r["client_tool"] in ("litellm-proxy", "newapi-gateway") and r["resource_name"] in resources
            if (is_live_b or is_ext) and int(r["status_code"]) < 400:
                hk = str(r["timestamp"])[:13]
                add_ledger_row_to_direct_dedup(
                    dedup_map.setdefault((r["resource_name"], r["deployment_name"], hk), new_direct_dedup_slot()), r
                )

        net_direct: list[dict[str, Any]] = []
        for d in raw_direct:
            if scoped and d["resource_name"] not in resources:
                continue
            if region_filter and d["region"] != region_filter:
                continue
            if model_filter and d["model_name"] != model_filter and d["deployment_name"] != model_filter:
                continue
            hk = str(d["bucket_timestamp"])[:13]
            ded = dedup_map.get((d["resource_name"], d["deployment_name"], hk))
            nt = net_direct_bucket_tokens(d, ded)
            reqs, p_tok, out_tok = nt["reqs"], nt["prompt"], nt["out"]
            u_in, cr_tok, cw_tok, cwl_tok = nt["uncached"], nt["cr"], nt["cw"], nt["cwl"]
            if reqs <= 0 and p_tok <= 0 and out_tok <= 0:
                continue
            if u_in + cr_tok + cw_tok + cwl_tok + out_tok <= 0:
                empty_probes_excluded += max(1, reqs)
                continue
            sku = dep_sku_map.get((d["resource_name"], d["deployment_name"]), "GlobalStandard")
            eff_r = max(1, reqs)
            d_tier, d_max_p = direct_tier_map.get(d["bucket_id"], ("default", 0))
            c_calc = self.telemetry.calculate_cost(
                d["model_name"],
                {
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": cw_tok,
                    "cache_write_long_tokens": cwl_tok,
                    "output_tokens": out_tok,
                },
                sku=sku,
                service_tier=d_tier,
                avg_prompt_per_call=p_tok / eff_r,
                max_prompt_per_call=d_max_p if d_max_p > 0 else None,
                calls_count=eff_r,
            )
            net_direct.append(
                {
                    **d,
                    "requests_count": max(1, reqs),
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": cw_tok,
                    "cache_write_long_tokens": cwl_tok,
                    "output_tokens": out_tok,
                    "total_tokens": u_in + cr_tok + cw_tok + cwl_tok + out_tok,
                    **c_calc,
                }
            )

        # --- Dimension 1: Unified Chronological 4D Stream (Gateway 5W1H + LiteLLM + NewAPI + Cloud Direct 15m Buckets) ---
        principal_by_email = {str(p["email"]).lower(): p for p in principals}
        unified_stream: list[dict[str, Any]] = []
        for r in filtered_ledger:
            if r["client_tool"] == "litellm-proxy":
                ch = "litellm_gateway"
                entry_hop = "LiteLLM 代理 (:4000)"
            elif r["client_tool"] == "newapi-gateway":
                ch = "newapi_gateway"
                entry_hop = "NewAPI 代理 (:3000)"
            else:
                ch = "builtin_gateway"
                entry_hop = "内置受控网关 (:8787/v1)"
            p_meta = principal_by_email.get(str(r["principal_email"]).lower(), {})
            key_badge = str(p_meta.get("gateway_key_masked") or p_meta.get("virtual_key_masked") or "受控子密钥")
            res_auth = str(resources.get(r["resource_name"], {}).get("security_mode") or r["auth_mode"] or "entra_rbac")
            fg_auth_label = (
                "IMDS/Entra 免密授信"
                if res_auth == "entra_rbac"
                else ("Key Vault 托管密钥" if res_auth == "key_vault" else "双槽轮换密钥")
            )
            single_p = (
                int(r["uncached_input_tokens"])
                + int(r["cache_read_tokens"])
                + int(r["cache_write_tokens"])
                + int(r.get("cache_write_long_tokens") or 0)
            )
            unified_stream.append(
                {
                    "id": r["id"],
                    "timestamp": r["timestamp"],
                    "channel": ch,
                    "actor_label": r["principal_email"],
                    "team_or_source": f"{r['team']} · {r['client_tool']}",
                    "client_ip": r["client_ip"],
                    "geo_location": r["geo_location"],
                    "auth_mode": r["auth_mode"],
                    "region": r["region"],
                    "resource_name": r["resource_name"],
                    "deployment_name": r["deployment_name"],
                    "model_name": r["model_name"],
                    # v6.6 provenance: client-requested model vs routed deployment, usage provenance, pricing source, probe flag
                    "requested_model": str(r.get("requested_model") or r["deployment_name"]),
                    "usage_source": str(r.get("usage_source") or ""),
                    "rate_source": str(r.get("rate_source") or ""),
                    "is_probe": bool(int(r.get("is_probe") or 0)),
                    "calls": 1,
                    "status_code": int(r["status_code"]),
                    "ttft_ms": int(r["ttft_ms"]),
                    "latency_ms": int(r["latency_ms"]),
                    "uncached_input_tokens": int(r["uncached_input_tokens"]),
                    "cache_read_tokens": int(r["cache_read_tokens"]),
                    "cache_write_tokens": int(r["cache_write_tokens"]),
                    "cache_write_long_tokens": int(r.get("cache_write_long_tokens") or 0),
                    "output_tokens": int(r["output_tokens"]),
                    "reasoning_tokens": int(r["reasoning_tokens"]),
                    "total_tokens": int(r["total_tokens"]),
                    "is_long_context": bool(r.get("is_long_context", False)),
                    "long_context_calls": int(r.get("long_context_calls") or (1 if r.get("is_long_context") else 0)),
                    "max_single_prompt_tokens": single_p,
                    "pricing_tier_label": str(r.get("pricing_tier_label") or ""),
                    "input_rate_per_1m": r["input_rate_per_1m"],
                    "cache_read_rate_per_1m": r["cache_read_rate_per_1m"],
                    "cache_write_rate_per_1m": r["cache_write_rate_per_1m"],
                    "cache_write_long_rate_per_1m": r.get("cache_write_long_rate_per_1m", r["cache_write_rate_per_1m"]),
                    "output_rate_per_1m": r["output_rate_per_1m"],
                    "cost_usd": round(float(r["cost_usd"]), 6),
                    "cache_savings_usd": round(float(r["cache_savings_usd"]), 6),
                    "is_simulated": bool(r["is_simulated"]),
                    "note": redact_sensitive_text(str(r.get("prompt_preview") or "")),
                    "hop_trace": {
                        "caller": f"{r['principal_email']} ({r['client_ip']})",
                        "key_masked": key_badge,
                        "entry_gateway": entry_hop,
                        "fg_plane": f"Foundry Guard · {fg_auth_label}",
                        "foundry_target": f"{r['resource_name']} ({r['region']}) · {r['model_name']}",
                    },
                }
            )

        for nd in net_direct:
            d_sec = resources.get(nd["resource_name"], {}).get("security_mode", "entra_rbac")
            unified_stream.append(
                {
                    "id": f"dir-{nd['bucket_id']}",
                    "timestamp": nd["bucket_timestamp"],
                    "channel": "azure_monitor_direct",
                    "actor_label": f"云端直连旁路 · {nd['resource_name']}",
                    "team_or_source": "Azure Monitor PT15M 零侵入聚合",
                    "client_ip": "Azure Cloud Edge",
                    "geo_location": nd["region"],
                    "auth_mode": d_sec,
                    "region": nd["region"],
                    "resource_name": nd["resource_name"],
                    "deployment_name": nd["deployment_name"],
                    "model_name": nd["model_name"],
                    "requested_model": nd["deployment_name"],
                    "usage_source": "upstream",
                    "rate_source": str(nd.get("rate_source") or ""),
                    "is_probe": False,
                    "calls": int(nd["requests_count"]),
                    "status_code": 200,
                    "ttft_ms": 0,
                    "latency_ms": 0,
                    "uncached_input_tokens": int(nd["uncached_input_tokens"]),
                    "cache_read_tokens": int(nd["cache_read_tokens"]),
                    "cache_write_tokens": int(nd.get("cache_write_tokens") or 0),
                    "cache_write_long_tokens": int(nd.get("cache_write_long_tokens") or 0),
                    "output_tokens": int(nd["output_tokens"]),
                    "reasoning_tokens": 0,
                    "total_tokens": int(nd["total_tokens"]),
                    "is_long_context": bool(nd.get("is_long_context", False)),
                    "long_context_calls": int(nd.get("long_context_calls") or 0),
                    "max_single_prompt_tokens": int(nd.get("max_single_prompt_tokens") or 0),
                    "pricing_tier_label": str(nd.get("pricing_tier_label") or ""),
                    "input_rate_per_1m": nd["input_rate_per_1m"],
                    "cache_read_rate_per_1m": nd["cache_read_rate_per_1m"],
                    "cache_write_rate_per_1m": nd["cache_write_rate_per_1m"],
                    "cache_write_long_rate_per_1m": nd.get("cache_write_long_rate_per_1m", nd["cache_write_rate_per_1m"]),
                    "output_rate_per_1m": nd["output_rate_per_1m"],
                    "cost_usd": round(float(nd["cost_usd"]), 6),
                    "cache_savings_usd": round(float(nd["cache_savings_usd"]), 6),
                    "is_simulated": False,
                    "note": "[Azure Monitor Direct 15m Bucket]",
                    "hop_trace": {
                        "caller": "云端 SDK / CLI 直连调用者",
                        "key_masked": "Entra RBAC / 云端原生凭证",
                        "entry_gateway": "绕过本地网关 (云端直连)",
                        "fg_plane": "Azure Monitor PT15M 旁路采集",
                        "foundry_target": f"{nd['resource_name']} ({nd['region']}) · {nd['model_name']}",
                    },
                }
            )
        unified_stream.sort(key=lambda x: x["timestamp"], reverse=True)

        # --- Dimension 2: Key Usage Time, Zombie Key Detection & Lifecycle Matrix (`by_key_lifecycle`) ---
        window_by_actor: dict[str, dict[str, Any]] = {}
        for row in unified_stream:
            ak = row["actor_label"]
            slot = window_by_actor.setdefault(
                ak,
                {
                    "calls": 0,
                    "off_hours_calls": 0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "first_in_window": row["timestamp"],
                    "last_in_window": row["timestamp"],
                },
            )
            slot["calls"] += row["calls"]
            parsed_dt = TelemetryEngine._parse_iso_utc(row["timestamp"])
            dt_call = parsed_dt.astimezone(viewer_tz) if viewer_tz is not None else parsed_dt.astimezone()
            if dt_call.hour < 8 or dt_call.hour >= 21:
                slot["off_hours_calls"] += row["calls"]
            slot["uncached_input_tokens"] += row["uncached_input_tokens"]
            slot["cache_read_tokens"] += row["cache_read_tokens"]
            slot["cache_write_tokens"] += row["cache_write_tokens"]
            slot["cache_write_long_tokens"] += row["cache_write_long_tokens"]
            slot["output_tokens"] += row["output_tokens"]
            slot["total_tokens"] += row["total_tokens"]
            slot["cost_usd"] += row["cost_usd"]
            slot["cache_savings_usd"] += row["cache_savings_usd"]
            if row["timestamp"] < slot["first_in_window"]:
                slot["first_in_window"] = row["timestamp"]
            if row["timestamp"] > slot["last_in_window"]:
                slot["last_in_window"] = row["timestamp"]

        by_key_lifecycle: list[dict[str, Any]] = []
        seen_principals: set[str] = set()
        scoped_res_names = set(resources.keys())
        for p in principals:
            email = p["email"]
            if email.endswith("@gateway-bridge.local") and email not in window_by_actor:
                continue
            if scoped and email not in window_by_actor:
                p_allowed_res = json.loads(p.get("allowed_resources_json") or '["*"]')
                if "*" in p_allowed_res or not any(rn in scoped_res_names for rn in p_allowed_res):
                    continue
            seen_principals.add(email)
            lt = all_time_key_stats.get(email, {})
            ws = window_by_actor.get(email, {})
            created_dt = TelemetryEngine._parse_iso_utc(p["created_at"])
            key_age_days = max(0, (now_dt - created_dt).days)
            last_used = lt.get("last_used_at") or ""
            idle_days = max(0, (now_dt - TelemetryEngine._parse_iso_utc(last_used)).days) if last_used else key_age_days

            if p["status"] == "frozen":
                health = "frozen"
                health_label = "已冻结阻断"
            elif idle_days >= 14 and int(lt.get("lifetime_calls") or 0) == 0:
                health = "zombie_never_used"
                health_label = f"签发 {key_age_days}d 从未调用"
            elif idle_days >= 14:
                health = "zombie_idle_14d"
                health_label = f"僵尸预警 · 闲置 {idle_days} 天"
            elif key_age_days >= 90:
                health = "rotation_due_90d"
                health_label = f"超 {key_age_days}d 建议换签"
            elif int(ws.get("off_hours_calls") or 0) > max(3, int(ws.get("calls") or 0) // 2):
                health = "off_hours_heavy"
                health_label = "夜间高频调用关注"
            else:
                health = "healthy_active"
                health_label = "活跃受控中"

            origin_desc = (
                "系统初始化本机网关默认槽位（仅在把客户端指向 :8787/v1 时使用）"
                if p["id"] == "usr-admin-live"
                else ("网关桥接专用服务身份" if email.endswith("@gateway-bridge.local") else f"{p['team']} · {p['role']}")
            )
            by_key_lifecycle.append(
                {
                    "principal_id": p["id"],
                    "key_label": p["virtual_key_masked"],
                    "principal_email": email,
                    "display_name": p["display_name"],
                    "origin_desc": origin_desc,
                    "key_type": "virtual_key",
                    "auth_mode": p["auth_mode"],
                    "created_at": p["created_at"],
                    "key_age_days": key_age_days,
                    "first_used_at": lt.get("first_used_at") or "",
                    "last_used_at": last_used,
                    "idle_days": idle_days,
                    "distinct_ips": int(lt.get("distinct_ips") or 0),
                    "health": health,
                    "health_label": health_label,
                    "calls": int(ws.get("calls") or 0),
                    "off_hours_calls": int(ws.get("off_hours_calls") or 0),
                    "uncached_input_tokens": int(ws.get("uncached_input_tokens") or 0),
                    "cache_read_tokens": int(ws.get("cache_read_tokens") or 0),
                    "cache_write_tokens": int(ws.get("cache_write_tokens") or 0),
                    "cache_write_long_tokens": int(ws.get("cache_write_long_tokens") or 0),
                    "output_tokens": int(ws.get("output_tokens") or 0),
                    "total_tokens": int(ws.get("total_tokens") or 0),
                    "cost_usd": round(float(ws.get("cost_usd") or 0.0), 4),
                    "cache_savings_usd": round(float(ws.get("cache_savings_usd") or 0.0), 4),
                    "spent_today_usd": round(day_spend_map.get(email, 0.0), 4),
                    "daily_budget_usd": float(p["daily_budget_usd"]),
                    "spent_month_usd": round(month_spend_map.get(email, 0.0), 4),
                    "monthly_budget_usd": float(p.get("monthly_budget_usd") or 500.0),
                }
            )

        # Include unproxied Direct Cloud or External Gateway actors in Key Lifecycle table so nothing is hidden!
        for actor_k, ws in window_by_actor.items():
            if actor_k in seen_principals:
                continue
            is_dir = actor_k.startswith("云端直连旁路")
            res_n = actor_k.split("·")[-1].strip() if is_dir else ""
            res_meta = resources.get(res_n, {})
            by_key_lifecycle.append(
                {
                    "principal_id": None,
                    "key_label": "Entra STS 免密直连" if res_meta.get("disable_local_auth") else "云端资源级凭证 / 外部网关",
                    "principal_email": actor_k,
                    "display_name": actor_k,
                    "origin_desc": "未经过本机网关 · 由 Azure Monitor 云端旁路自动捕获" if is_dir else "外部网关或演练探针身份",
                    "key_type": "cloud_direct" if is_dir else "external_token",
                    "auth_mode": res_meta.get("security_mode", "entra_rbac"),
                    "created_at": res_meta.get("created_at", ""),
                    "key_age_days": 0,
                    "first_used_at": ws["first_in_window"],
                    "last_used_at": ws["last_in_window"],
                    "idle_days": 0,
                    "distinct_ips": 1,
                    "health": "direct_bypass" if is_dir else "external_active",
                    "health_label": "云端直连免密受保" if (is_dir and res_meta.get("disable_local_auth")) else ("云端旁路直连" if is_dir else "外部同步"),
                    "calls": ws["calls"],
                    "off_hours_calls": ws["off_hours_calls"],
                    "uncached_input_tokens": ws["uncached_input_tokens"],
                    "cache_read_tokens": ws["cache_read_tokens"],
                    "cache_write_tokens": ws["cache_write_tokens"],
                    "cache_write_long_tokens": ws["cache_write_long_tokens"],
                    "output_tokens": ws["output_tokens"],
                    "total_tokens": ws["total_tokens"],
                    "cost_usd": round(ws["cost_usd"], 4),
                    "cache_savings_usd": round(ws["cache_savings_usd"], 4),
                    "spent_today_usd": round(ws["cost_usd"], 4),
                    "daily_budget_usd": 0.0,
                    "spent_month_usd": round(ws["cost_usd"], 4),
                    "monthly_budget_usd": 0.0,
                }
            )
        by_key_lifecycle.sort(key=lambda x: (x["cost_usd"], x["calls"]), reverse=True)

        # --- Dimension 3: Model 4D Matrix (`by_model_4d`) ---
        model_agg: dict[str, dict[str, Any]] = {}
        for row in unified_stream:
            mn = row["model_name"]
            slot = model_agg.setdefault(
                mn,
                {
                    "model_name": mn,
                    "resources": set(),
                    "calls": 0,
                    "long_context_calls": 0,
                    "max_single_prompt": 0,
                    "ttfts": [],
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "rates": self.telemetry.get_model_rates_info(mn),
                },
            )
            slot["resources"].add(f"{row['resource_name']} ({row['region']})")
            slot["calls"] += row["calls"]
            slot["long_context_calls"] += int(row.get("long_context_calls") or 0)
            row_max_p = int(row.get("max_single_prompt_tokens") or 0)
            if row_max_p > slot["max_single_prompt"]:
                slot["max_single_prompt"] = row_max_p
            if row["ttft_ms"] > 0:
                slot["ttfts"].append(row["ttft_ms"])
            slot["uncached_input_tokens"] += row["uncached_input_tokens"]
            slot["cache_read_tokens"] += row["cache_read_tokens"]
            slot["cache_write_tokens"] += row["cache_write_tokens"]
            slot["cache_write_long_tokens"] += row["cache_write_long_tokens"]
            slot["output_tokens"] += row["output_tokens"]
            slot["total_tokens"] += row["total_tokens"]
            slot["cost_usd"] += row["cost_usd"]
            slot["cache_savings_usd"] += row["cache_savings_usd"]

        by_model_4d = []
        for m in model_agg.values():
            ttfts_s = sorted(m["ttfts"])
            p50 = ttfts_s[len(ttfts_s) // 2] if ttfts_s else 0
            prompt_sum = m["uncached_input_tokens"] + m["cache_read_tokens"] + m["cache_write_tokens"] + m["cache_write_long_tokens"]
            avg_p = int(round(prompt_sum / max(1, m["calls"])))
            cliff_tok = int(m["rates"].get("context_cliff_tokens") or 0)
            l_mult = float(m["rates"].get("long_context_multiplier") or 1.0)
            peak_p_k = max(1, int(round(m["max_single_prompt"] / 1000.0))) if m["max_single_prompt"] > 0 else 0
            std_calls = max(0, m["calls"] - m["long_context_calls"])
            if m["long_context_calls"] > 0:
                tier_badge = f"⚡ 长程 >{cliff_tok // 1000}K: {m['long_context_calls']}笔 ({l_mult:g}x) · 标准: {std_calls}笔"
            elif cliff_tok > 0:
                tier_badge = (
                    f"标准档 ≤{cliff_tok // 1000}K (长程 0笔 · 单笔最高 {peak_p_k}K)"
                    if peak_p_k > 0
                    else f"标准档 ≤{cliff_tok // 1000}K (长程 0笔)"
                )
            else:
                tier_badge = "统一单价档"
            by_model_4d.append(
                {
                    "model_name": m["model_name"],
                    "resources": sorted(m["resources"]),
                    "calls": m["calls"],
                    "long_context_calls": m["long_context_calls"],
                    "avg_prompt_per_call": avg_p,
                    "pricing_tier_badge": tier_badge,
                    "p50_ttft_ms": p50,
                    "uncached_input_tokens": m["uncached_input_tokens"],
                    "cache_read_tokens": m["cache_read_tokens"],
                    "cache_write_tokens": m["cache_write_tokens"],
                    "cache_write_long_tokens": m["cache_write_long_tokens"],
                    "output_tokens": m["output_tokens"],
                    "total_tokens": m["total_tokens"],
                    "cache_hit_pct": round((m["cache_read_tokens"] / max(1, prompt_sum)) * 100.0, 1) if prompt_sum > 0 else 0.0,
                    "cost_usd": round(m["cost_usd"], 4),
                    "cache_savings_usd": round(m["cache_savings_usd"], 4),
                    "rates": m["rates"],
                }
            )
        by_model_4d.sort(key=lambda x: (x["cost_usd"], x["total_tokens"]), reverse=True)

        # --- Dimension 4: Time & Shift Off-Hours Split (`by_time_shift`) ---
        time_slots: dict[str, dict[str, Any]] = {}
        work_hours_cost = 0.0
        off_hours_cost = 0.0
        work_hours_calls = 0
        off_hours_calls = 0
        bucket_fmt = "%Y-%m-%d" if win_h > 48 else "%m-%d %H:00"

        for row in unified_stream:
            parsed_loc = TelemetryEngine._parse_iso_utc(row["timestamp"])
            dt_loc = parsed_loc.astimezone(viewer_tz) if viewer_tz is not None else parsed_loc.astimezone()
            is_off = dt_loc.hour < 8 or dt_loc.hour >= 21
            if is_off:
                off_hours_cost += row["cost_usd"]
                off_hours_calls += row["calls"]
            else:
                work_hours_cost += row["cost_usd"]
                work_hours_calls += row["calls"]

            b_lbl = dt_loc.strftime(bucket_fmt)
            ts = time_slots.setdefault(
                b_lbl,
                {
                    "period_label": b_lbl,
                    "shift_tag": "夜间/非工作时段" if (win_h <= 48 and is_off) else "日常时段",
                    "calls": 0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                },
            )
            ts["calls"] += row["calls"]
            ts["uncached_input_tokens"] += row["uncached_input_tokens"]
            ts["cache_read_tokens"] += row["cache_read_tokens"]
            ts["cache_write_tokens"] += row["cache_write_tokens"]
            ts["cache_write_long_tokens"] += row["cache_write_long_tokens"]
            ts["output_tokens"] += row["output_tokens"]
            ts["total_tokens"] += row["total_tokens"]
            ts["cost_usd"] += row["cost_usd"]
            ts["cache_savings_usd"] += row["cache_savings_usd"]

        by_time_shift = [
            {**v, "cost_usd": round(v["cost_usd"], 4), "cache_savings_usd": round(v["cache_savings_usd"], 4)}
            for v in time_slots.values()
        ]

        # --- Dimension 5: Subscription / Resource / Team Chargeback (`by_org_sub`) ---
        org_slots: dict[str, dict[str, Any]] = {}
        for row in unified_stream:
            res_meta = all_resources.get(row["resource_name"], {})
            sub_id = res_meta.get("subscription_id", "")
            s_entry = sub_map.get(sub_id, {})
            sub_name = s_entry.get("subscription_name") or (sub_id[:12] if sub_id else "未映射订阅")
            acct_alias = accts_map.get(s_entry.get("account_id", ""), "") or s_entry.get("account_alias", "")
            prefix_lbl = f"{acct_alias[:16]} · {sub_name}" if acct_alias and len(accts_map) > 1 else sub_name
            key_org = f"{prefix_lbl} · {row['resource_name']} ({row['region']})"
            oslot = org_slots.setdefault(
                key_org,
                {
                    "scope_label": key_org,
                    "subscription_name": sub_name,
                    "resource_name": row["resource_name"],
                    "region": row["region"],
                    "direct_calls": 0,
                    "governed_calls": 0,
                    "calls": 0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                },
            )
            oslot["calls"] += row["calls"]
            if row["channel"] == "azure_monitor_direct":
                oslot["direct_calls"] += row["calls"]
            else:
                oslot["governed_calls"] += row["calls"]
            oslot["uncached_input_tokens"] += row["uncached_input_tokens"]
            oslot["cache_read_tokens"] += row["cache_read_tokens"]
            oslot["cache_write_tokens"] += row["cache_write_tokens"]
            oslot["cache_write_long_tokens"] += row["cache_write_long_tokens"]
            oslot["output_tokens"] += row["output_tokens"]
            oslot["total_tokens"] += row["total_tokens"]
            oslot["cost_usd"] += row["cost_usd"]
            oslot["cache_savings_usd"] += row["cache_savings_usd"]

        by_org_sub = [
            {**v, "cost_usd": round(v["cost_usd"], 4), "cache_savings_usd": round(v["cache_savings_usd"], 4)}
            for v in org_slots.values()
        ]
        by_org_sub.sort(key=lambda x: (x["cost_usd"], x["total_tokens"]), reverse=True)

        foundry_total_usd = round(sum(r["cost_usd"] for r in unified_stream), 4)
        foundry_saved_usd = round(sum(r["cache_savings_usd"] for r in unified_stream), 4)
        gh_summary = self.gh_copilot.get_summary(workspace_mode=workspace_mode)
        gh_acr_usd = gh_summary["total_azure_acr_impact_usd"] if gh_summary.get("enabled") else 0.0

        return {
            "window_hours": win_h,
            "include_simulated": include_simulated,
            "simulated_rows_detected": simulated_count,
            "totals": {
                "calls": sum(r["calls"] for r in unified_stream),
                "empty_probes_excluded": empty_probes_excluded,
                "uncached_input_tokens": sum(r["uncached_input_tokens"] for r in unified_stream),
                "cache_read_tokens": sum(r["cache_read_tokens"] for r in unified_stream),
                "cache_write_tokens": sum(r["cache_write_tokens"] for r in unified_stream),
                "cache_write_long_tokens": sum(r["cache_write_long_tokens"] for r in unified_stream),
                "output_tokens": sum(r["output_tokens"] for r in unified_stream),
                "total_tokens": sum(r["total_tokens"] for r in unified_stream),
                "foundry_cost_usd": foundry_total_usd,
                "foundry_cache_savings_usd": foundry_saved_usd,
                "github_copilot_acr_usd": round(gh_acr_usd, 2),
                "combined_enterprise_ai_usd": round(foundry_total_usd + gh_acr_usd, 4),
                "work_hours_calls": work_hours_calls,
                "work_hours_cost_usd": round(work_hours_cost, 4),
                "off_hours_calls": off_hours_calls,
                "off_hours_cost_usd": round(off_hours_cost, 4),
            },
            "by_key_lifecycle": by_key_lifecycle,
            "by_model_4d": by_model_4d,
            "by_time_shift": by_time_shift,
            "by_org_sub": by_org_sub,
            "unified_stream": unified_stream[: max(1, min(10000, int(stream_limit)))],
            "github_copilot": gh_summary,
        }

    def get_live_topology(
        self,
        workspace_mode: str = "azure_live",
        window_hours: int = 24,
        account_id: str | None = None,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        """Builds real-time node & animated edge topology explaining the entire Foundry Guard + Copilot ecosystem."""
        pulse = self.telemetry.get_pulse_summary(
            path_filter="all",
            account_id=account_id,
            subscription_id=subscription_id,
            window_hours=window_hours,
        )
        inv = self.azure_ctl.sync_azure_inventory(
            force_refresh=False,
            account_id=account_id,
            subscription_id=subscription_id,
        )
        gh = self.gh_copilot.get_summary(workspace_mode=workspace_mode)
        win_h = max(1, min(8760, int(window_hours)))
        cutoff_iso = (datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=win_h)).isoformat()

        res_stats: dict[str, dict[str, Any]] = {}
        with self.db.connect() as conn:
            gw_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, name, engine, endpoint, synced_models_count, upstream_resource_name
                    FROM gateway_nodes
                    WHERE COALESCE(archived_at, '') = '' AND action != 'dry_run_prepared'
                    """
                ).fetchall()
            ]
            gw_map = {r["id"]: r for r in gw_rows}
            dep_res_map = {
                r["deployment_name"]: r["resource_name"]
                for r in conn.execute("SELECT deployment_name, resource_name FROM foundry_deployments").fetchall()
            }
            topo_tier_map = {
                r["bucket_id"]: (str(r["service_tier"] or "default"), int(r["max_prompt_tokens"] or 0))
                for r in conn.execute("SELECT bucket_id, service_tier, max_prompt_tokens FROM cloud_direct_bucket_tiers").fetchall()
            }
            raw_topo_ledger = [
                dict(r)
                for r in conn.execute(
                    "SELECT principal_email, timestamp, resource_name, deployment_name, model_name, client_tool, uncached_input_tokens, cache_read_tokens, cache_write_tokens, cache_write_long_tokens, output_tokens, total_tokens, cost_usd, status_code, prompt_preview FROM request_ledger WHERE timestamp >= ?",
                    (cutoff_iso,),
                ).fetchall()
                if int(r["status_code"]) < 400 and int(r["total_tokens"]) > 0
            ]
            deduped_topo_ledger = deduplicate_bridge_ledger_rows(raw_topo_ledger)

            topo_direct_dedup: dict[tuple[str, str, str], dict[str, int]] = {}
            for lr in deduped_topo_ledger:
                r_name = str(lr["resource_name"])
                if r_name.startswith("newapi:"):
                    nid = r_name.split("newapi:", 1)[1]
                    gn_up = str(gw_map.get(nid, {}).get("upstream_resource_name") or "").strip()
                    r_name = (gn_up if gn_up and "," not in gn_up else "") or dep_res_map.get(lr["deployment_name"], r_name)
                elif r_name == "litellm-external":
                    r_name = dep_res_map.get(lr["deployment_name"], r_name)
                if lr["client_tool"] == "litellm-proxy":
                    p_kind = "litellm"
                elif lr["client_tool"] == "newapi-gateway":
                    p_kind = "newapi"
                else:
                    p_kind = "builtin"
                st = res_stats.setdefault(
                    r_name,
                    {"calls": 0, "tokens": 0, "cost_usd": 0.0, "paths": set(), "models": {}},
                )
                st["calls"] += 1
                st["tokens"] += int(lr["total_tokens"])
                st["cost_usd"] += float(lr["cost_usd"])
                st["paths"].add(p_kind)
                m_key = str(lr["model_name"] or lr["deployment_name"])
                ms = st["models"].setdefault(m_key, {"model_name": m_key, "calls": 0, "tokens": 0, "cost_usd": 0.0})
                ms["calls"] += 1
                ms["tokens"] += int(lr["total_tokens"])
                ms["cost_usd"] += float(lr["cost_usd"])
                if str(lr["prompt_preview"] or "").startswith("[Live ") or p_kind in ("litellm", "newapi"):
                    dk = (r_name, str(lr["deployment_name"]), str(lr["timestamp"])[:13])
                    add_ledger_row_to_direct_dedup(topo_direct_dedup.setdefault(dk, new_direct_dedup_slot()), lr)

            for dr in conn.execute(
                "SELECT bucket_id, bucket_timestamp, resource_name, deployment_name, model_name, requests_count, prompt_tokens, cache_read_tokens, cache_write_tokens, cache_write_long_tokens, output_tokens, total_tokens FROM cloud_direct_metrics WHERE bucket_timestamp >= ?",
                (cutoff_iso,),
            ).fetchall():
                r_name = str(dr["resource_name"])
                st = res_stats.setdefault(
                    r_name,
                    {"calls": 0, "tokens": 0, "cost_usd": 0.0, "paths": set(), "models": {}},
                )
                dk = (r_name, str(dr["deployment_name"]), str(dr["bucket_timestamp"])[:13])
                dslot = topo_direct_dedup.get(dk)
                nt = net_direct_bucket_tokens(dict(dr), dslot)
                reqs_raw, p_raw, out_raw = nt["reqs"], nt["prompt"], nt["out"]
                u_in, cr_raw, cw_raw, cwl_raw = nt["uncached"], nt["cr"], nt["cw"], nt["cwl"]
                if reqs_raw <= 0 and p_raw <= 0 and out_raw <= 0:
                    continue
                eff_net = max(1, reqs_raw)
                net_tot_tok = u_in + cr_raw + cw_raw + cwl_raw + out_raw
                if net_tot_tok <= 0:
                    continue
                d_tier, d_max_p = topo_tier_map.get(dr["bucket_id"], ("default", 0))
                c_direct = self.telemetry.calculate_cost(
                    dr["model_name"],
                    {
                        "uncached_input_tokens": u_in,
                        "cache_read_tokens": cr_raw,
                        "cache_write_tokens": cw_raw,
                        "cache_write_long_tokens": cwl_raw,
                        "output_tokens": out_raw,
                    },
                    service_tier=d_tier,
                    avg_prompt_per_call=p_raw / eff_net,
                    max_prompt_per_call=d_max_p if d_max_p > 0 else None,
                    calls_count=eff_net,
                )
                st["calls"] += eff_net
                st["tokens"] += net_tot_tok
                st["cost_usd"] += float(c_direct["cost_usd"])
                st["paths"].add("direct")
                m_key = str(dr["model_name"] or dr["deployment_name"])
                ms = st["models"].setdefault(m_key, {"model_name": m_key, "calls": 0, "tokens": 0, "cost_usd": 0.0})
                ms["calls"] += eff_net
                ms["tokens"] += net_tot_tok
                ms["cost_usd"] += float(c_direct["cost_usd"])

        foundry_targets = []
        for r in inv["resources"]:
            if subscription_id and r.get("subscription_id") != subscription_id:
                continue
            st = res_stats.get(r["name"], {"calls": 0, "tokens": 0, "cost_usd": 0.0, "paths": set(), "models": {}})
            active_models = sorted(
                [
                    {
                        "model_name": mv["model_name"],
                        "calls": int(mv["calls"]),
                        "tokens": int(mv["tokens"]),
                        "cost_usd": round(float(mv["cost_usd"]), 4),
                    }
                    for mv in st["models"].values()
                    if mv["calls"] > 0 or mv["tokens"] > 0
                ],
                key=lambda x: (x["cost_usd"], x["tokens"], x["calls"]),
                reverse=True,
            )
            dep_cnt = sum(1 for d in inv["deployments"] if d["resource_name"] == r["name"])
            r_kind = str(r.get("kind") or "AIServices")
            is_empty_classic = bool(r_kind == "OpenAI" and dep_cnt == 0 and int(st["calls"]) == 0)
            foundry_targets.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "kind": r_kind,
                    "resource_kind_label": "经典 OpenAI" if r_kind == "OpenAI" else "Foundry",
                    "is_classic_empty_openai": is_empty_classic,
                    "region": r["region"],
                    "subscription_name": r.get("subscription_name", ""),
                    "security_mode": "entra_rbac" if int(r["disable_local_auth"]) == 1 else r["security_mode"],
                    "disable_local_auth": r["disable_local_auth"],
                    "active_client_tools": r.get("active_client_tools", []),
                    "deployments_count": dep_cnt,
                    "window_calls": int(st["calls"]),
                    "window_tokens": int(st["tokens"]),
                    "window_cost_usd": round(float(st["cost_usd"]), 4),
                    "active_paths": sorted(st["paths"]),
                    "active_models": active_models,
                }
            )
        foundry_targets.sort(
            key=lambda ft: (not ft["is_classic_empty_openai"], ft["window_calls"] > 0, ft["window_cost_usd"], ft["deployments_count"]),
            reverse=True,
        )

        s = pulse["three_path_sources"]
        litellm_nodes = [g for g in gw_rows if g.get("engine") == "litellm"]
        newapi_nodes = [g for g in gw_rows if g.get("engine") == "newapi"]
        return {
            "window_hours": window_hours,
            "clients": [
                {
                    "id": "cli-codex",
                    "name": "Codex App / Codex CLI",
                    "desc": "开发者本机终端或桌面编码助手（既可直连微软云，也可指向团队受控网关）",
                },
                {
                    "id": "cli-claude-ide",
                    "name": "Claude Code / Cursor / SDK",
                    "desc": "业务微服务、RAG 流水线与多协议 IDE 客户端（支持 OpenAI 与 Anthropic 协议）",
                },
            ],
            "paths": [
                {
                    "id": "direct",
                    "title": "路径 1 · 云端旁路直采 (Azure Monitor)",
                    "role_tag": "零侵入 · 免改客户端配置",
                    "how_it_works": "客户端直接发往微软云 Azure Foundry；平台通过只读 Monitoring Reader 权限拉回请求数、单笔最高输入长度、缓存命中率与折后账单。",
                    "calls": s["azure_monitor_direct"]["calls"],
                    "tokens": s["azure_monitor_direct"]["total_tokens"],
                    "cost_usd": s["azure_monitor_direct"]["cost_usd"],
                    "active": s["azure_monitor_direct"]["calls"] > 0,
                },
                {
                    "id": "builtin",
                    "title": "路径 2 · Foundry Guard 受控网关 (:8787/v1)",
                    "role_tag": "毫秒级 5W1H · 最小权限 · 秒级断流",
                    "how_it_works": "本平台自带的高性能反向代理（非本机大模型）。逐笔精确判定单次请求是否跨越 272K/200K 长程线，并执行身份与日预算校验。",
                    "calls": s["builtin_gateway"]["calls"],
                    "tokens": s["builtin_gateway"]["tokens"],
                    "cost_usd": s["builtin_gateway"]["cost_usd"],
                    "active": s["builtin_gateway"]["calls"] > 0,
                },
                {
                    "id": "litellm",
                    "title": f"路径 3 · LiteLLM 代理网关 ({len(litellm_nodes)} 节点)",
                    "role_tag": "后端 API 与 Agent 统一路由",
                    "how_it_works": "独立统计 LiteLLM 代理节点（/spend/logs 拉取 + Webhook 推送）的请求、四维缓存与单笔长程阶梯费用。",
                    "calls": s["litellm_gateway"]["calls"],
                    "tokens": s["litellm_gateway"]["tokens"],
                    "cost_usd": s["litellm_gateway"]["cost_usd"],
                    "active": s["litellm_gateway"]["calls"] > 0 or len(litellm_nodes) > 0,
                    "nodes": litellm_nodes,
                },
                {
                    "id": "newapi",
                    "title": f"路径 4 · NewAPI 渠道网关 ({len(newapi_nodes)} 节点)",
                    "role_tag": "团队门户与多渠道额度分发",
                    "how_it_works": "独立统计 NewAPI 渠道节点（/api/log 游标同步 + 免密桥接）的调用明细与成本，与 LiteLLM 完全解耦。",
                    "calls": s["newapi_gateway"]["calls"],
                    "tokens": s["newapi_gateway"]["tokens"],
                    "cost_usd": s["newapi_gateway"]["cost_usd"],
                    "active": s["newapi_gateway"]["calls"] > 0 or len(newapi_nodes) > 0,
                    "nodes": newapi_nodes,
                },
            ],
            "foundry_targets": foundry_targets,
            "github_copilot_track": {
                "enabled": gh["enabled"],
                "title": "独立 SaaS 核算轨 · GitHub Copilot (EMEU 企业席位 & 超额 ACR)",
                "desc": "EMEU 账号直连 api.githubcopilot.com（不走 Azure Foundry）；平台通过官方 Billing API 监控 $19/$39 席位闲置率、300/1000 Credit 燃尽与溢出至 Azure ACR 的 $0.04/次超额账单。",
                "total_seats": gh["total_seats"],
                "zombie_seats_30d": gh["zombie_seats_30d"],
                "total_azure_acr_impact_usd": gh["total_azure_acr_impact_usd"],
            },
        }
