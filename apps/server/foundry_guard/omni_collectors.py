from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import threading
import time
from typing import Any

import httpx

from .alerts_and_guardrails import AlertAndGuardrailEngine
from .database import UNMAPPED_GATEWAY_TEAM, Database, unverified_gateway_identity, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine
from .security_and_azure import (
    AzureFoundryControlEngine,
    build_resilient_http_client,
    resolve_reachable_gateway_endpoint,
    try_newapi_root_session_login,
)

logger = logging.getLogger("foundry_guard.collectors")

# Generic Foundry model metrics emitted for partner / non-OpenAI deployments (e.g. Anthropic Claude on
# `<res>.services.ai.azure.com/anthropic`). Verified on a live AIServices resource (2026-12-25): Claude deployments
# report ModelRequests / InputTokens / OutputTokens but no AzureOpenAIRequests. Anthropic prompt-cache writes surface as
# ephemeral5mInputTokens / ephemeral1hInputTokens.
FOUNDRY_MODEL_METRICS: tuple[str, ...] = (
    "ModelRequests",
    "InputTokens",
    "OutputTokens",
    "ephemeral5mInputTokens",
    "ephemeral1hInputTokens",
)

# Azure OpenAI two-tier prompt-cache WRITE metrics (GPT-5.6+ / GPT-6.x): default 30-minute TTL write (SHORT tier) and
# `prompt_cache_options.ttl = "12h"` extended write (LONG tier). Fetched in their own call and merged by this allow-list
# only, so a 400 (older regions / API versions without these metrics) never drops any other series.
AOAI_CACHE_WRITE_METRICS: tuple[str, ...] = (
    "AzureOpenAIContextTokensCachedWrite",
    "AzureOpenAIContextTokensCachedWrite12h",
)


def select_foundry_model_series(cell: dict[str, Any]) -> tuple[bool, dict[str, int]]:
    """Decide per (deployment, bucket) whether to read the generic Foundry model metrics instead of AzureOpenAI*.

    Uses the Foundry series only when the bucket carries no AzureOpenAI* data at all, so OpenAI deployments (which may
    also appear in the generic series) are never double counted. Anthropic semantics: `InputTokens` is the uncached
    input; cache reads (cacheReadInputTokens) and cache writes (ephemeral5m = SHORT tier, ephemeral1h = LONG tier) are
    reported separately.
    """
    has_aoai = int(cell.get("reqs") or 0) > 0 or int(cell.get("prompt") or 0) > 0 or int(cell.get("output") or 0) > 0
    fm = {
        "reqs": int(cell.get("fm_reqs") or 0),
        "uncached_in": int(cell.get("fm_in") or 0),
        "output": int(cell.get("fm_out") or 0),
        "cache_write_short": int(cell.get("fm_cache_write_short") or 0),
        "cache_write_long": int(cell.get("fm_cache_write_long") or 0),
    }
    has_fm = fm["reqs"] > 0 or fm["uncached_in"] > 0 or fm["output"] > 0
    return (has_fm and not has_aoai), fm


def _parse_gateway_timestamp_utc(raw_ts: Any) -> str | None:
    """
    Parses LiteLLM `startTime` / `created_at` (ISO-8601 with `Z`, `+08:00`, space separator or naive) into a UTC
    `YYYY-MM-DDTHH:MM:SS+00:00` string. Naive timestamps are treated as UTC. Returns None when unparseable.
    """
    if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool):
        try:
            ts_num = float(raw_ts)
            if ts_num > 1e12:  # epoch milliseconds
                ts_num /= 1000.0
            if ts_num > 1_000_000_000:
                return datetime.fromtimestamp(ts_num, tz=timezone.utc).replace(microsecond=0).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
        return None
    if not isinstance(raw_ts, str):
        return None
    norm = raw_ts.strip()
    if len(norm) < 10:
        return None
    if norm.endswith(("Z", "z")):
        norm = norm[:-1] + "+00:00"
    if len(norm) > 10 and norm[10] == " ":
        norm = norm[:10] + "T" + norm[11:]
    # Python 3.10 fromisoformat only accepts 0/3/6 fractional digits -> normalize fractional seconds to 6 digits
    m_frac = re.match(r"^(.*T\d{2}:\d{2}:\d{2})\.(\d+)(.*)$", norm)
    if m_frac:
        norm = f"{m_frac.group(1)}.{(m_frac.group(2) + '000000')[:6]}{m_frac.group(3)}"
    # Accept compact offsets like +0800 -> +08:00
    m_off = re.match(r"^(.*[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)([+-]\d{2})(\d{2})$", norm)
    if m_off:
        norm = f"{m_off.group(1)}{m_off.group(2)}:{m_off.group(3)}"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return dt.replace(microsecond=0).isoformat()


def _parse_foundry_resource_from_url(api_base: str) -> str:
    if not api_base:
        return "external-gateway-upstream"
    m_bridge = re.search(r"/res/([a-zA-Z0-9_\-]+)(?:/v1)?(?:$|[/?])", api_base)
    if m_bridge:
        return m_bridge.group(1)
    m = re.search(r"https?://([a-zA-Z0-9\-]+)\.(?:cognitiveservices|openai|services\.ai)\.azure\.com", api_base)
    return m.group(1) if m else api_base[:40]


class OmniTelemetryCollector:
    """
    Unifies all 3 real-world enterprise traffic paths without blind spots:
      Path 1: Direct-to-Azure calls (bypassing gateway, e.g. native Codex `-sts`) via Azure Monitor Metrics API
      Path 2: Built-in Governed Proxy (`:8787/v1`) in-process ledger
      Path 3: Remote/External LiteLLM (`:4000`) & NewAPI (`:3000`) via Active Pull Poller + Webhook Push Receiver
    """

    def __init__(
        self,
        db: Database,
        azure_ctl: AzureFoundryControlEngine,
        telemetry: TelemetryEngine,
        alerts: AlertAndGuardrailEngine,
    ) -> None:
        self.db = db
        self.azure_ctl = azure_ctl
        self.telemetry = telemetry
        self.alerts = alerts
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._worker: threading.Thread | None = None
        self.started_at_mono = time.monotonic()
        self.started_at_iso = utc_now_iso()
        self._last_monitor_sync_mono: float = 0.0
        self._synced_lookback_hours: int = 0
        self.last_monitor_sync_iso: str | None = None
        self.last_gateway_poll_iso: str | None = None
        self.last_collector_note: str = "ready"

    # --- Path 1: Zero-Intrusive Azure Monitor Direct Metrics Sync (Multi-Account Aware) ---
    def sync_azure_monitor_metrics(self, force: bool = False, lookback_hours: int = 24) -> dict[str, Any]:
        target_hours = max(24, min(168, int(lookback_hours)))
        cfg = self.db.get_setting("connection_settings")
        if self.azure_ctl.mode == "twin" or cfg.get("workspace_mode") == "demo_sandbox":
            return {"status": "skipped_demo_mode", "buckets_upserted": 0}

        consent = self.db.get_setting("consent_policy")
        if consent and not consent.get("l1_azure_monitor_metrics", True):
            return {"status": "consent_disabled", "buckets_upserted": 0}

        now_mono = time.monotonic()
        if (
            not force
            and self._last_monitor_sync_mono > 0
            and (now_mono - self._last_monitor_sync_mono < 120.0)
            and self._synced_lookback_hours >= target_hours
        ):
            return {"status": "cached_fresh", "last_synced_at": self.last_monitor_sync_iso, "buckets_upserted": 0}

        if not self._lock.acquire(blocking=False):
            return {"status": "already_running", "buckets_upserted": 0}

        try:
            allowed_subs = self.db.get_effective_allowed_subscription_ids()
            with self.db.connect() as conn:
                all_res = [dict(r) for r in conn.execute("SELECT * FROM foundry_resources").fetchall()]
                resources = [r for r in all_res if (allowed_subs is None or r["subscription_id"] in allowed_subs)]
                dep_models = {
                    (r["resource_name"], r["deployment_name"]): r["model_name"]
                    for r in conn.execute("SELECT resource_name, deployment_name, model_name FROM foundry_deployments").fetchall()
                }
                sub_acct_map = {
                    r["subscription_id"]: (r["account_id"], str(r["tenant_id"] or ""))
                    for r in conn.execute("SELECT subscription_id, account_id, tenant_id FROM subscription_registry").fetchall()
                }
                accts_by_id = {
                    r["id"]: dict(r)
                    for r in conn.execute("SELECT * FROM cloud_accounts WHERE enabled = 1").fetchall()
                }

            if not resources:
                return {"status": "no_resources", "buckets_upserted": 0}

            now_utc = datetime.now(timezone.utc)
            next_q = ((now_utc.minute // 15) + 1) * 15
            aligned_end = now_utc.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=next_q)
            is_incremental = not force and self._synced_lookback_hours >= target_hours
            start_utc = (aligned_end - timedelta(minutes=45)) if is_incremental else (aligned_end - timedelta(hours=target_hours))
            start_iso_clean = start_utc.isoformat()
            timespan = f"{start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}/{aligned_end.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            synced_iso = now_utc.replace(microsecond=0).isoformat()
            upserted_rows: list[tuple[Any, ...]] = []
            upserted_bucket_meta: list[tuple[str, str, int]] = []
            queried_resources: list[str] = []

            with build_resilient_http_client() as http:
                for res in resources:
                    sub_id = res["subscription_id"]
                    rg = res["resource_group"]
                    r_name = res["name"]
                    reg = res["region"]
                    acct_id, sub_tid = sub_acct_map.get(sub_id, ("acct-host-default", ""))
                    acct_obj = accts_by_id.get(acct_id)

                    if acct_id == "acct-host-default" or not acct_obj:
                        arm_token = self.azure_ctl.get_bearer_token(
                            "https://management.azure.com",
                            subscription_id=sub_id,
                            tenant_override=sub_tid,
                        )
                        arm_base = "https://management.azure.com"
                    else:
                        arm_token = self.azure_ctl.multi_acct.get_account_token(
                            acct_obj,
                            scope_kind="arm",
                            subscription_id=sub_id,
                            tenant_override=sub_tid,
                        )
                        arm_base = self.azure_ctl.multi_acct.get_cloud_endpoints(acct_obj["cloud_env"])["arm_base"]

                    if not arm_token:
                        continue

                    url = (
                        f"{arm_base}/subscriptions/{sub_id}/resourceGroups/{rg}"
                        f"/providers/Microsoft.CognitiveServices/accounts/{r_name}/providers/microsoft.insights/metrics"
                    )
                    try:
                        resp = http.get(
                            url,
                            headers={"Authorization": f"Bearer {arm_token}"},
                            params={
                                "api-version": "2021-05-01",
                                "timespan": timespan,
                                "interval": "PT15M",
                                "metricnames": "AzureOpenAIRequests,ProcessedPromptTokens,GeneratedTokens,cacheReadInputTokens,AzureOpenAIContextTokensCacheMatchRate",
                                "aggregation": "Total,Average,Maximum",
                                "$filter": "ModelDeploymentName eq '*'",
                            },
                        )
                        if resp.status_code == 400:
                            # Fallback for sovereign/legacy regions without AzureOpenAIContextTokensCacheMatchRate
                            resp = http.get(
                                url,
                                headers={"Authorization": f"Bearer {arm_token}"},
                                params={
                                    "api-version": "2021-05-01",
                                    "timespan": timespan,
                                    "interval": "PT15M",
                                    "metricnames": "AzureOpenAIRequests,ProcessedPromptTokens,GeneratedTokens,cacheReadInputTokens",
                                    "aggregation": "Total,Maximum",
                                    "$filter": "ModelDeploymentName eq '*'",
                                },
                            )
                        if resp.status_code != 200:
                            continue
                        payload = resp.json()
                        queried_resources.append(r_name)
                        # Foundry partner / non-OpenAI models (e.g. Anthropic Claude) do NOT emit AzureOpenAI* metrics;
                        # their usage lives in the generic Foundry model metrics. Fetched separately so a 400 on older
                        # regions never drops the OpenAI series above.
                        try:
                            resp_fm = http.get(
                                url,
                                headers={"Authorization": f"Bearer {arm_token}"},
                                params={
                                    "api-version": "2021-05-01",
                                    "timespan": timespan,
                                    "interval": "PT15M",
                                    "metricnames": ",".join(FOUNDRY_MODEL_METRICS),
                                    "aggregation": "Total",
                                    "$filter": "ModelDeploymentName eq '*'",
                                },
                            )
                            if resp_fm.status_code == 200:
                                # Only merge the generic Foundry series we asked for, never re-add AzureOpenAI* series.
                                fm_series = [
                                    m
                                    for m in (resp_fm.json().get("value", []) or [])
                                    if ((m.get("name") or {}).get("value", "")) in FOUNDRY_MODEL_METRICS
                                ]
                                payload = {"value": list(payload.get("value", [])) + fm_series}
                        except Exception:
                            pass
                        # Azure OpenAI 30m / 12h cache-write series (own call; allow-list merge; failures are ignored).
                        try:
                            resp_cw = http.get(
                                url,
                                headers={"Authorization": f"Bearer {arm_token}"},
                                params={
                                    "api-version": "2021-05-01",
                                    "timespan": timespan,
                                    "interval": "PT15M",
                                    "metricnames": ",".join(AOAI_CACHE_WRITE_METRICS),
                                    "aggregation": "Total",
                                    "$filter": "ModelDeploymentName eq '*'",
                                },
                            )
                            if resp_cw.status_code == 200:
                                cw_series = [
                                    m
                                    for m in (resp_cw.json().get("value", []) or [])
                                    if ((m.get("name") or {}).get("value", "")) in AOAI_CACHE_WRITE_METRICS
                                ]
                                payload = {"value": list(payload.get("value", [])) + cw_series}
                        except Exception:
                            pass
                    except httpx.HTTPError as exc:
                        self.last_collector_note = f"monitor_timeout:{r_name}:{exc.__class__.__name__}"
                        logger.warning("Azure Monitor metrics fetch skipped on %s (%s)", r_name, exc.__class__.__name__)
                        continue
                    except Exception:
                        continue

                    # Pivot by (deployment_name, timestamp) — captures Total, CacheMatchRate Average %, AND single-request Maximum prompt length!
                    buckets: dict[tuple[str, str], dict[str, float]] = {}
                    for m_obj in payload.get("value", []):
                        m_name = (m_obj.get("name") or {}).get("value", "")
                        for ts_series in m_obj.get("timeseries", []):
                            meta_vals = ts_series.get("metadatavalues") or []
                            dep_name = next(
                                (mv.get("value") for mv in meta_vals if (mv.get("name") or {}).get("value", "").lower() == "modeldeploymentname"),
                                "unmapped",
                            )
                            for pt in ts_series.get("data", []):
                                raw_ts = str(pt.get("timeStamp") or "")
                                norm_ts = raw_ts.replace("Z", "+00:00") if raw_ts.endswith("Z") else raw_ts
                                if m_name == "AzureOpenAIContextTokensCacheMatchRate":
                                    avg_pct = float(pt.get("average") or 0.0)
                                    if avg_pct <= 0.0:
                                        continue
                                    cell = buckets.setdefault(
                                        (dep_name, norm_ts),
                                        {"reqs": 0, "prompt": 0, "max_prompt": 0, "cache_read": 0, "output": 0, "cache_rate_sum": 0.0, "cache_rate_cnt": 0},
                                    )
                                    cell["cache_rate_sum"] += min(100.0, max(0.0, avg_pct))
                                    cell["cache_rate_cnt"] += 1
                                    continue

                                val = int(round(float(pt.get("total") or 0.0)))
                                if val <= 0:
                                    continue
                                cell = buckets.setdefault(
                                    (dep_name, norm_ts),
                                    {"reqs": 0, "prompt": 0, "max_prompt": 0, "cache_read": 0, "output": 0, "cache_rate_sum": 0.0, "cache_rate_cnt": 0},
                                )
                                if m_name == "AzureOpenAIRequests":
                                    cell["reqs"] += val
                                elif m_name == "ProcessedPromptTokens":
                                    cell["prompt"] += val
                                    pt_max = int(round(float(pt.get("maximum") or 0.0)))
                                    if pt_max > cell["max_prompt"]:
                                        cell["max_prompt"] = pt_max
                                elif m_name == "GeneratedTokens":
                                    cell["output"] += val
                                elif m_name == "cacheReadInputTokens":
                                    cell["cache_read"] += val
                                elif m_name == "ModelRequests":
                                    cell["fm_reqs"] = cell.get("fm_reqs", 0) + val
                                elif m_name == "InputTokens":
                                    cell["fm_in"] = cell.get("fm_in", 0) + val
                                elif m_name == "OutputTokens":
                                    cell["fm_out"] = cell.get("fm_out", 0) + val
                                elif m_name == "ephemeral5mInputTokens":
                                    cell["fm_cache_write_short"] = cell.get("fm_cache_write_short", 0) + val
                                elif m_name == "ephemeral1hInputTokens":
                                    cell["fm_cache_write_long"] = cell.get("fm_cache_write_long", 0) + val
                                elif m_name == "AzureOpenAIContextTokensCachedWrite":
                                    cell["aoai_cw_short"] = cell.get("aoai_cw_short", 0) + val
                                elif m_name == "AzureOpenAIContextTokensCachedWrite12h":
                                    cell["aoai_cw_long"] = cell.get("aoai_cw_long", 0) + val

                    for (dep_name, norm_ts), vals in buckets.items():
                        reqs_i = int(vals["reqs"])
                        prompt_i = int(vals["prompt"])
                        max_prompt_i = int(vals.get("max_prompt") or 0)
                        cache_read_i = int(vals["cache_read"])
                        output_i = int(vals["output"])
                        # OpenAI semantics: ProcessedPromptTokens INCLUDES cache reads and both cache-write tiers.
                        cache_write_i = int(vals.get("aoai_cw_short") or 0)
                        cache_write_long_i = int(vals.get("aoai_cw_long") or 0)
                        uncached_override: int | None = None
                        use_fm, fm_vals = select_foundry_model_series(vals)
                        if use_fm:
                            # Per-deployment exclusive choice: a bucket is read EITHER from AzureOpenAI* OR from the
                            # generic Foundry model metrics, never both, so OpenAI deployments can't be double counted.
                            # Claude semantics: InputTokens = uncached only; prompt = uncached + read + 5m + 1h writes.
                            reqs_i = fm_vals["reqs"]
                            uncached_override = fm_vals["uncached_in"]
                            cache_write_i = fm_vals["cache_write_short"]
                            cache_write_long_i = fm_vals["cache_write_long"]
                            output_i = fm_vals["output"]
                            prompt_i = uncached_override + cache_read_i + cache_write_i + cache_write_long_i
                        if reqs_i == 0 and prompt_i == 0 and output_i == 0:
                            continue
                        if not use_fm and cache_read_i == 0 and prompt_i > 0 and vals["cache_rate_cnt"] > 0:
                            match_pct = vals["cache_rate_sum"] / vals["cache_rate_cnt"]
                            cache_read_i = min(prompt_i, int(round(prompt_i * (match_pct / 100.0))))
                        model_name = dep_models.get((r_name, dep_name), dep_name)
                        uncached_in = (
                            uncached_override
                            if uncached_override is not None
                            else max(0, prompt_i - cache_read_i - cache_write_i - cache_write_long_i)
                        )
                        eff_calls = max(1, reqs_i)
                        cost_res = self.telemetry.calculate_cost(
                            model_name,
                            {
                                "uncached_input_tokens": uncached_in,
                                "cache_read_tokens": cache_read_i,
                                "cache_write_tokens": cache_write_i,
                                "cache_write_long_tokens": cache_write_long_i,
                                "output_tokens": output_i,
                            },
                            avg_prompt_per_call=prompt_i / eff_calls,
                            max_prompt_per_call=max_prompt_i if max_prompt_i > 0 else None,
                            calls_count=eff_calls,
                        )
                        bucket_id = hashlib.sha256(f"{r_name}:{dep_name}:{norm_ts}".encode()).hexdigest()[:20]
                        upserted_bucket_meta.append((bucket_id, "default", max_prompt_i))
                        upserted_rows.append(
                            (
                                bucket_id,
                                norm_ts,
                                reg,
                                r_name,
                                dep_name,
                                model_name,
                                max(1, reqs_i),
                                prompt_i,
                                cache_read_i,
                                output_i,
                                prompt_i + output_i,
                                cost_res["cost_usd"],
                                synced_iso,
                                cache_write_i,
                                cache_write_long_i,
                            )
                        )

            if queried_resources or upserted_rows:
                with self.db.connect() as conn:
                    if not is_incremental:
                        for r_clean in queried_resources:
                            conn.execute(
                                "DELETE FROM cloud_direct_metrics WHERE resource_name = ? AND bucket_timestamp >= ?",
                                (r_clean, start_iso_clean),
                            )
                    if upserted_rows:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO cloud_direct_metrics (
                                bucket_id, bucket_timestamp, region, resource_name, deployment_name,
                                model_name, requests_count, prompt_tokens, cache_read_tokens,
                                output_tokens, total_tokens, estimated_cost_usd, synced_at,
                                cache_write_tokens, cache_write_long_tokens
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            upserted_rows,
                        )
                    if upserted_bucket_meta:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO cloud_direct_bucket_tiers (
                                bucket_id, service_tier, max_prompt_tokens
                            ) VALUES (?, ?, ?)
                            """,
                            upserted_bucket_meta,
                        )
            if queried_resources:
                self.db.log_meta_cost(
                    feature_key="azure_monitor_metrics_sync",
                    provider="azure_monitor",
                    model_or_sku="PT15M_metrics_api",
                    usage_qty=len(queried_resources),
                    unit_type="api_calls",
                    estimated_cost_usd=len(queried_resources) * 0.00001,
                )

            self._last_monitor_sync_mono = time.monotonic()
            self._synced_lookback_hours = max(self._synced_lookback_hours, target_hours)
            self.last_monitor_sync_iso = synced_iso
            self.last_collector_note = f"synced_{len(upserted_rows)}_buckets"
            return {
                "status": "ok",
                "buckets_upserted": len(upserted_rows),
                "last_synced_at": synced_iso,
            }
        finally:
            self._lock.release()

    # --- Path 3A: LiteLLM Standard Webhook Push Receiver ---
    def ingest_litellm_webhook(self, payload: dict[str, Any] | list[dict[str, Any]], node_id: str = "litellm-webhook") -> dict[str, Any]:
        entries = payload if isinstance(payload, list) else [payload]
        ingested: list[str] = []
        skipped_dup = 0
        alerts_triggered: list[dict[str, Any]] = []

        for item in entries:
            if not isinstance(item, dict):
                continue
            # Skip LiteLLM daily summary objects if returned without request-level IDs
            raw_id = str(item.get("request_id") or item.get("id") or item.get("call_id") or "")
            if not raw_id:
                if "spend" in item and "date" in item and "model" not in item:
                    continue
                raw_id = hashlib.sha256(str(item).encode()).hexdigest()[:16]
            ext_uid = f"litellm:{raw_id}"

            with self.db.connect() as conn:
                if conn.execute("SELECT 1 FROM ingested_external_logs WHERE external_uid = ?", (ext_uid,)).fetchone():
                    skipped_dup += 1
                    continue
                res_region_map = {r["name"]: r["region"] for r in conn.execute("SELECT name, region FROM foundry_resources").fetchall()}
                gw_node = conn.execute("SELECT * FROM gateway_nodes WHERE id = ?", (node_id,)).fetchone()
                dep_lookup = {
                    r["deployment_name"]: (r["resource_name"], r["region"], r["model_name"])
                    for r in conn.execute("SELECT deployment_name, resource_name, region, model_name FROM foundry_deployments").fetchall()
                }

            meta = item.get("metadata") or (item.get("litellm_params") or {}).get("metadata") or {}
            if not isinstance(meta, dict):
                meta = {}
            # Server-side key identity ONLY (set by LiteLLM from the authenticated key FG issued) -> may map to a principal.
            srv_alias = str(meta.get("user_api_key_alias") or "")
            srv_user_id = str(meta.get("user_api_key_user_id") or "")
            srv_key_hash = str(meta.get("user_api_key_hash") or meta.get("user_api_key") or item.get("api_key") or "")
            mapped_p = self.db.resolve_principal_from_litellm_key(
                key_alias=srv_alias,
                key_user_id=srv_user_id,
                key_hash=srv_key_hash,
            )
            if mapped_p:
                email, team = mapped_p
            else:
                # Client-supplied free text (`user`, request `metadata.principal_email`, ...) is spoofable -> never a real principal.
                raw_claim = str(
                    item.get("user")
                    or meta.get("user_api_key_user_email")
                    or meta.get("principal_email")
                    or srv_alias
                    or srv_user_id
                    or ""
                )
                email = unverified_gateway_identity(raw_claim, fallback="litellm-caller")
                team = UNMAPPED_GATEWAY_TEAM
            client_ip = str(meta.get("requester_ip_address") or item.get("requester_ip_address") or "10.0.0.1")
            dep_name = str(item.get("model") or item.get("model_group") or "gpt-5.4").replace("azure/", "").replace("openai/", "")
            model_name = dep_lookup[dep_name][2] if dep_name in dep_lookup else dep_name
            api_base = str(item.get("api_base") or (item.get("litellm_params") or {}).get("api_base") or "")
            res_name = _parse_foundry_resource_from_url(api_base)
            if res_name not in res_region_map:
                gw_single_res = str(gw_node["upstream_resource_name"] or "").strip() if gw_node else ""
                if gw_single_res and gw_single_res in res_region_map:
                    res_name = gw_single_res
                elif dep_name in dep_lookup:
                    res_name = dep_lookup[dep_name][0]
            region = res_region_map.get(
                res_name,
                dep_lookup.get(dep_name, ("", "eastus2", ""))[1],
            )

            # Extract usage across LiteLLM webhook / spend-log shapes
            resp_obj = item.get("response") or item.get("response_obj") or {}
            usage = resp_obj.get("usage") if isinstance(resp_obj, dict) and isinstance(resp_obj.get("usage"), dict) else {}
            if not usage and ("prompt_tokens" in item or "total_tokens" in item):
                usage = {
                    "prompt_tokens": int(item.get("prompt_tokens") or 0),
                    "prompt_tokens_details": {"cached_tokens": int(item.get("cache_read_input_tokens") or 0)},
                    "completion_tokens": int(item.get("completion_tokens") or 0),
                }

            status_code = 200 if str(item.get("status", "success")).lower() != "failure" else 500
            call_type = str(item.get("call_type") or "").lower()
            tot_est_tok = (
                int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
                + int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
                + int(item.get("total_tokens") or 0)
            )
            is_mgmt_or_empty_probe = (
                call_type in ("health_check", "key_generate", "model_new", "model_delete", "model_info", "pass_through_endpoint")
                or (status_code < 400 and tot_est_tok == 0)
            )
            if is_mgmt_or_empty_probe:
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO ingested_external_logs (
                            external_uid, node_id, ledger_id, ingested_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (ext_uid, node_id, "skipped_zero_token_probe", utc_now_iso()),
                    )
                skipped_dup += 1
                continue

            latency_ms = int(float(item.get("response_time") or 0.85) * (1000 if float(item.get("response_time") or 0.85) < 60 else 1))
            ttft_ms = max(40, int(latency_ms * 0.28))
            raw_ts = item.get("startTime") or item.get("created_at")
            override_ts = _parse_gateway_timestamp_utc(raw_ts)

            rec = self.telemetry.record_invocation(
                principal_email=email,
                team=team,
                client_ip=client_ip,
                geo_location=None,
                user_agent="litellm-proxy",
                auth_mode="key_vault",
                region=region,
                resource_name=res_name,
                deployment_name=dep_name,
                model_name=model_name,
                wire_api="responses",
                status_code=status_code,
                ttft_ms=ttft_ms,
                latency_ms=max(50, latency_ms),
                usage=usage,
                prompt_preview=f"[Synced from LiteLLM Gateway · {node_id}]",
                override_timestamp=override_ts,
            )
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ingested_external_logs (
                        external_uid, node_id, ledger_id, ingested_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (ext_uid, node_id, rec["id"], utc_now_iso()),
                )
            ingested.append(rec["id"])
            alerts_triggered.extend(self.alerts.evaluate_post_invocation(rec))

        return {"ingested_count": len(ingested), "skipped_duplicates": skipped_dup, "alerts_triggered": alerts_triggered}

    # --- Path 3B: Active Pull Poller for Remote LiteLLM (/spend/logs) & NewAPI (/api/log) with Cursor Pagination ---
    def poll_external_gateways(self, target_node_id: str | None = None) -> dict[str, Any]:
        with self.db.connect() as conn:
            sql = """
                SELECT g.*, COALESCE(c.admin_key, '') AS admin_key
                FROM gateway_nodes g
                LEFT JOIN gateway_node_credentials c ON g.id = c.node_id
            """
            params: tuple[Any, ...] = ()
            if target_node_id:
                sql += " WHERE g.id = ?"
                params = (target_node_id,)
            else:
                sql += " WHERE COALESCE(g.archived_at, '') = '' AND g.action NOT IN ('dry_run_prepared', 'provisioning_async')"
            nodes = [dict(r) for r in conn.execute(sql, params).fetchall()]

        if not nodes:
            return {"polled_nodes": 0, "total_ingested": 0, "details": []}

        total_ingested = 0
        details: list[dict[str, Any]] = []
        now_iso = utc_now_iso()

        with build_resilient_http_client() as http:
            for node in nodes:
                nid = node["id"]
                endpoint = resolve_reachable_gateway_endpoint(str(node["endpoint"]).rstrip("/"))
                raw_enc_key = str(node.get("admin_key") or "").strip()
                admin_key = self.db.decrypt_secret(raw_enc_key) if raw_enc_key else ""
                headers = {"Accept": "application/json"}
                if admin_key:
                    headers["Authorization"] = f"Bearer {admin_key}"

                node_ingested = 0
                status_note = "ok"
                try:
                    if node["engine"] == "litellm":
                        resp = http.get(f"{endpoint}/spend/logs?summarize=false", headers=headers)
                        if resp.status_code == 200:
                            logs_payload = resp.json()
                            items = logs_payload if isinstance(logs_payload, list) else logs_payload.get("data", [])
                            res = self.ingest_litellm_webhook(items[:250], node_id=nid)
                            node_ingested = int(res["ingested_count"])
                        else:
                            status_note = f"http_{resp.status_code}"
                    else:
                        headers["New-Api-User"] = "1"
                        http_ok_newapi = False
                        tried_root_cookie = False
                        page_idx = 0
                        while page_idx < 5:
                            resp = http.get(f"{endpoint}/api/log/?p={page_idx}&size=100&type=2", headers=headers)
                            if resp.status_code != 200:
                                if resp.status_code in (401, 403) and not tried_root_cookie and node.get("target_type") == "local":
                                    tried_root_cookie = True
                                    sb = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
                                    disc_pw = self.azure_ctl._discover_authoritative_local_gateway_secrets("newapi", int(node["port"]), sb)
                                    if try_newapi_root_session_login(http, endpoint, disc_pw.get("root_password", "")):
                                        continue
                                status_note = f"http_{resp.status_code}"
                                break
                            body = resp.json()
                            if isinstance(body, dict) and body.get("success") is False:
                                if not tried_root_cookie and node.get("target_type") == "local":
                                    tried_root_cookie = True
                                    sb = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else (Path.cwd() / ".foundry-guard-data")
                                    disc_pw = self.azure_ctl._discover_authoritative_local_gateway_secrets("newapi", int(node["port"]), sb)
                                    if try_newapi_root_session_login(http, endpoint, disc_pw.get("root_password", "")):
                                        continue
                                status_note = f"api_rejected:{str(body.get('message') or 'unauthenticated')[:48]}"
                                break
                            http_ok_newapi = True
                            data_obj = body.get("data")
                            items = data_obj.get("items", []) if isinstance(data_obj, dict) else (data_obj if isinstance(data_obj, list) else [])
                            if not items:
                                break
                            page_added, hit_existing = self._ingest_newapi_log_items(
                                items,
                                nid,
                                upstream_res=str(node.get("upstream_resource_name") or ""),
                                upstream_reg=str(node.get("upstream_region") or ""),
                            )
                            node_ingested += page_added
                            if hit_existing or len(items) < 100:
                                break
                            page_idx += 1

                        # QuantumNous NewAPI v0.11+ fallback: when /api/log/ requires browser session cookie (returns 200 + success:false),
                        # read `logs LEFT JOIN channels` directly from the local NewAPI Postgres container!
                        if not http_ok_newapi and node.get("target_type") == "local" and self.azure_ctl.mode != "twin":
                            state_base = (
                                Path(self.db.db_path).resolve().parent
                                if self.db.db_path != ":memory:"
                                else (Path.cwd() / ".foundry-guard-data")
                            )
                            local_dir = state_base / f"gateway-newapi-{node['port']}"
                            dk_prefix = self.azure_ctl._docker_cmd_prefix()
                            if (local_dir / "docker-compose.yml").is_file() and dk_prefix:
                                pg_log_sql = (
                                    "SELECT COALESCE(json_agg(t), '[]'::json) FROM ("
                                    "SELECT l.id, l.created_at, l.type, l.user_id, l.username, l.token_id, l.token_name, l.model_name, "
                                    "l.prompt_tokens, l.completion_tokens, l.channel, COALESCE(c.name, '') AS channel_name, "
                                    "l.other, l.ip, l.use_time "
                                    "FROM logs l LEFT JOIN channels c ON l.channel = c.id "
                                    "WHERE l.type = 2 ORDER BY l.id DESC LIMIT 200"
                                    ") t;"
                                )
                                pg_proc = subprocess.run(
                                    [*dk_prefix, "compose", "exec", "-T", "postgres", "psql", "-U", "newapi", "-d", "newapi", "-t", "-A", "-c", pg_log_sql],
                                    cwd=str(local_dir),
                                    capture_output=True,
                                    text=True,
                                    timeout=8,
                                    check=False,
                                )
                                if pg_proc.returncode == 0 and (pg_proc.stdout or "").strip():
                                    raw_lines = [ln.strip() for ln in pg_proc.stdout.splitlines() if ln.strip().startswith("[")]
                                    if raw_lines:
                                        pg_items = json.loads(raw_lines[-1])
                                        if isinstance(pg_items, list) and pg_items:
                                            pg_added, _ = self._ingest_newapi_log_items(
                                                pg_items,
                                                nid,
                                                upstream_res=str(node.get("upstream_resource_name") or ""),
                                                upstream_reg=str(node.get("upstream_region") or ""),
                                            )
                                            node_ingested += pg_added
                                        status_note = "ok"
                except httpx.HTTPError as exc:
                    status_note = f"unreachable:{exc.__class__.__name__}"
                except Exception as exc:
                    status_note = f"parse_err:{exc.__class__.__name__}"

                enc_to_keep = self.db.encrypt_secret(admin_key) if admin_key else raw_enc_key
                with self.db.connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO gateway_node_credentials (node_id, admin_key, callback_url, last_polled_at, ingested_count)
                        VALUES (?, ?, '', ?, ?)
                        ON CONFLICT(node_id) DO UPDATE SET
                            last_polled_at = excluded.last_polled_at,
                            ingested_count = gateway_node_credentials.ingested_count + ?
                        """,
                        (nid, enc_to_keep, now_iso, node_ingested, node_ingested),
                    )
                total_ingested += node_ingested
                details.append({"node_id": nid, "engine": node["engine"], "status": status_note, "ingested": node_ingested})

        poll_status_map = self.db.get_setting("gateway_poll_status") or {}
        for d_item in details:
            poll_status_map[d_item["node_id"]] = {"status": d_item["status"], "polled_at": now_iso}
        self.db.set_setting("gateway_poll_status", poll_status_map)
        self.last_gateway_poll_iso = now_iso
        return {"polled_nodes": len(nodes), "total_ingested": total_ingested, "polled_at": now_iso, "details": details}

    def _ingest_newapi_log_items(
        self,
        items: list[dict[str, Any]],
        node_id: str,
        upstream_res: str = "",
        upstream_reg: str = "",
    ) -> tuple[int, bool]:
        count = 0
        hit_existing = False
        with self.db.connect() as conn:
            res_region_map = {r["name"]: r["region"] for r in conn.execute("SELECT name, region FROM foundry_resources").fetchall()}
            dep_lookup = {
                r["deployment_name"]: (r["resource_name"], r["region"], r["model_name"])
                for r in conn.execute("SELECT deployment_name, resource_name, region, model_name FROM foundry_deployments").fetchall()
            }

        for item in items:
            if not isinstance(item, dict):
                continue
            log_id = item.get("id")
            if log_id is None:
                continue
            ext_uid = f"newapi:{node_id}:{log_id}"
            with self.db.connect() as conn:
                if conn.execute("SELECT 1 FROM ingested_external_logs WHERE external_uid = ?", (ext_uid,)).fetchone():
                    hit_existing = True
                    continue

            raw_uname = str(item.get("username") or "")
            raw_tname = str(item.get("token_name") or "")
            # Only tokens FG itself minted (`fg:<email>` under NewAPI user 1, or the stored numeric token id) map to a principal.
            mapped_np = self.db.resolve_principal_from_newapi_token(
                token_name=raw_tname,
                token_id=item.get("token_id"),
                node_id=node_id,
                newapi_user_id=item.get("user_id"),
            )
            if mapped_np:
                email, mapped_team = mapped_np
                team_label = f"{mapped_team} · NewAPI"
            else:
                # Arbitrary NewAPI token names / usernames are user-chosen free text -> never a real principal.
                email = unverified_gateway_identity(raw_tname or raw_uname, fallback="newapi-user")
                team_label = UNMAPPED_GATEWAY_TEAM
            ip_addr = str(item.get("ip") or "10.0.0.2")
            model_name = str(item.get("model_name") or "gpt-5.4")
            prompt_toks = int(item.get("prompt_tokens") or 0)
            comp_toks = int(item.get("completion_tokens") or 0)
            cache_read = 0
            other_raw = item.get("other")
            if isinstance(other_raw, str) and other_raw.strip().startswith("{"):
                try:
                    other_obj = json.loads(other_raw)
                    cache_read = int(other_obj.get("cache_tokens") or other_obj.get("prompt_cache_hit_tokens") or 0)
                except Exception:
                    cache_read = 0
            elif isinstance(other_raw, dict):
                cache_read = int(other_raw.get("cache_tokens") or other_raw.get("prompt_cache_hit_tokens") or 0)

            ch_name_raw = str(item.get("channel_name") or item.get("channel") or "")
            ch_res_cand = ""
            for pfx in ("foundry-guard-bridge-", "fg-bridge-", "azure-foundry-", "foundry-"):
                if ch_name_cand := (ch_name_raw[len(pfx):] if ch_name_raw.startswith(pfx) else ""):
                    if ch_name_cand in res_region_map:
                        ch_res_cand = ch_name_cand
                        break
            mapped_res, mapped_reg, mapped_model = dep_lookup.get(model_name, ("", "", model_name))
            resolved_model_name = mapped_model or model_name
            single_up_res = upstream_res if upstream_res in res_region_map else ""
            final_res = ch_res_cand or single_up_res or mapped_res or f"newapi:{node_id}"
            final_reg = (
                res_region_map.get(final_res)
                or (upstream_reg if upstream_reg and upstream_reg != "multi-region" else "")
                or mapped_reg
                or "eastus2"
            )

            use_time_s = float(item.get("use_time") or 1.0)
            latency_ms = max(60, int(use_time_s * 1000))
            created_unix = item.get("created_at")
            override_ts = (
                datetime.fromtimestamp(int(created_unix), tz=timezone.utc).replace(microsecond=0).isoformat()
                if isinstance(created_unix, (int, float)) and created_unix > 1_000_000_000
                else None
            )

            rec = self.telemetry.record_invocation(
                principal_email=email,
                team=team_label,
                client_ip=ip_addr,
                geo_location=None,
                user_agent="newapi-gateway",
                auth_mode="key_vault",
                region=final_reg,
                resource_name=final_res,
                deployment_name=model_name,
                model_name=resolved_model_name,
                wire_api="chat",
                status_code=200,
                ttft_ms=int(latency_ms * 0.3),
                latency_ms=latency_ms,
                usage={
                    "prompt_tokens": prompt_toks,
                    "prompt_tokens_details": {"cached_tokens": cache_read},
                    "completion_tokens": comp_toks,
                },
                prompt_preview=f"[Synced from Remote NewAPI · {node_id}]",
                override_timestamp=override_ts,
            )
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ingested_external_logs (
                        external_uid, node_id, ledger_id, ingested_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (ext_uid, node_id, rec["id"], utc_now_iso()),
                )
            self.alerts.evaluate_post_invocation(rec)
            count += 1
        return count, hit_existing

    def reconcile_entra_tokens_and_gateways(self) -> None:
        """Supervised 40-minute Entra ID STS auto-renewal & hot-push to azure_direct LiteLLM nodes."""
        try:
            with self.db.connect() as conn:
                entra_res = [
                    dict(r)
                    for r in conn.execute("SELECT id, name FROM foundry_resources WHERE security_mode = 'entra_rbac'").fetchall()
                ]
                direct_nodes = [
                    dict(r)
                    for r in conn.execute("SELECT id FROM gateway_nodes WHERE engine = 'litellm' AND upstream_mode = 'azure_direct'").fetchall()
                ]
            for r in entra_res:
                self.azure_ctl.refresh_entra_sts_token(r["id"])
            for dn in direct_nodes:
                self.azure_ctl.sync_channels_to_gateway(dn["id"])
        except Exception as exc:
            logger.debug("Entra token reconciliation warning: %s", exc)

    # --- Long-Running Background Daemon Loop ---
    def start_background_loop(self, interval_seconds: int = 120) -> None:
        if os.environ.get("FG_AZURE_MODE") == "twin" or os.environ.get("FG_DISABLE_BG_COLLECTOR") == "true":
            return
        if self._worker and self._worker.is_alive():
            return

        self._stop_evt.clear()

        def _loop() -> None:
            cycle_count = 0
            if not self._stop_evt.wait(1.5):
                try:
                    self.sync_azure_monitor_metrics(force=False)
                    self.poll_external_gateways()
                    self.reconcile_entra_tokens_and_gateways()
                except Exception as exc:
                    logger.warning("Initial collector cycle warning: %s", exc)

            while not self._stop_evt.wait(interval_seconds):
                cycle_count += 1
                try:
                    self.sync_azure_monitor_metrics(force=False)
                    self.poll_external_gateways()
                    # Every ~36 minutes (18 cycles * 120s), renew Entra STS tokens & hot-push to gateways
                    if cycle_count % 18 == 0:
                        self.reconcile_entra_tokens_and_gateways()
                    if cycle_count % 720 == 0:
                        retention_days = int(os.environ.get("FG_LEDGER_RETENTION_DAYS", "90"))
                        self.db.prune_retention(retention_days=retention_days)
                except Exception as exc:
                    logger.warning("Background collector cycle warning: %s", exc)

        self._worker = threading.Thread(target=_loop, name="fg-omni-collector", daemon=True)
        self._worker.start()

    def stop_background_loop(self) -> None:
        self._stop_evt.set()

    def get_daemon_status(self) -> dict[str, Any]:
        sys_name = platform.system()
        supervisor = os.environ.get("FG_SUPERVISOR_MODE", "foreground_terminal")
        if sys_name == "Darwin" and os.path.exists(os.path.expanduser("~/Library/LaunchAgents/com.foundryguard.server.plist")):
            supervisor = os.environ.get("FG_SUPERVISOR_MODE", "macos_launchd_service")
        elif sys_name == "Linux" and (
            os.path.exists("/etc/systemd/system/foundry-guard.service")
            or os.path.exists(os.path.expanduser("~/.config/systemd/user/foundry-guard.service"))
        ):
            supervisor = os.environ.get("FG_SUPERVISOR_MODE", "linux_systemd_service")

        # Host VM Memory, Swap, Disk, SQLite Size & Docker IMDS Isolation Telemetry (Zero-Config Auto-Sensing)
        mem_total_mb = 0
        mem_avail_mb = 0
        swap_total_mb = 0
        try:
            if os.path.exists("/proc/meminfo"):
                for ln in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ln.startswith("MemTotal:"):
                        mem_total_mb = int(ln.split()[1]) // 1024
                    elif ln.startswith("MemAvailable:"):
                        mem_avail_mb = int(ln.split()[1]) // 1024
                    elif ln.startswith("SwapTotal:"):
                        swap_total_mb = int(ln.split()[1]) // 1024
        except Exception:
            pass

        disk_free_gb = 0.0
        disk_used_pct = 0.0
        db_size_mb = 0.0
        try:
            target_p = Path(self.db.db_path).resolve().parent if self.db.db_path != ":memory:" else Path.cwd()
            du = shutil.disk_usage(str(target_p))
            disk_free_gb = round(du.free / (1024 ** 3), 1)
            disk_used_pct = round((du.used / max(1, du.total)) * 100.0, 1)
            if self.db.db_path != ":memory:" and Path(self.db.db_path).exists():
                db_bytes = sum(
                    Path(f"{self.db.db_path}{sfx}").stat().st_size
                    for sfx in ("", "-wal", "-shm")
                    if Path(f"{self.db.db_path}{sfx}").exists()
                )
                db_size_mb = round(db_bytes / (1024 ** 2), 2)
        except Exception:
            pass

        imds_docker_isolated = sys_name != "Linux"
        if sys_name == "Linux":
            marker_f = Path("/run/foundry-guard-imds-shield")
            if marker_f.exists():
                imds_docker_isolated = True
            elif shutil.which("iptables"):
                try:
                    ip_p = subprocess.run(["iptables", "-S", "DOCKER-USER"], capture_output=True, text=True, timeout=2, check=False)
                    imds_docker_isolated = "169.254.169.254" in (ip_p.stdout or "")
                except Exception:
                    imds_docker_isolated = False

        return {
            "pid": os.getpid(),
            "os": sys_name.lower(),
            "arch": platform.machine(),
            "supervisor_mode": supervisor,
            "bind_host": os.environ.get("FG_HOST", "127.0.0.1"),
            "bind_port": int(os.environ.get("FG_PORT", "8787")),
            "started_at": self.started_at_iso,
            "uptime_seconds": int(time.monotonic() - self.started_at_mono),
            "background_collector_alive": bool(self._worker and self._worker.is_alive()),
            "last_azure_monitor_sync_at": self.last_monitor_sync_iso,
            "last_external_gateway_poll_at": self.last_gateway_poll_iso,
            "last_collector_note": self.last_collector_note,
            "host_health": {
                "mem_total_mb": mem_total_mb,
                "mem_avail_mb": mem_avail_mb,
                "swap_total_mb": swap_total_mb,
                "disk_free_gb": disk_free_gb,
                "disk_used_pct": disk_used_pct,
                "sqlite_size_mb": db_size_mb,
                "imds_docker_isolated": imds_docker_isolated,
            },
            "service_commands": {
                "install_autostart": "./service-ctl.sh install --host 0.0.0.0 --port 8787",
                "status": "./service-ctl.sh status",
                "logs": "./service-ctl.sh logs",
                "restart": "./service-ctl.sh restart",
                "uninstall": "./service-ctl.sh uninstall",
            },
        }
