from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .database import Database, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine
from .schemas import GitHubCopilotConfigUpdate


PLAN_INCLUDED_PRU = {
    "business": 300,
    "enterprise": 1000,
}

PLAN_SEAT_PRICE_USD = {
    "business": 19.0,
    "enterprise": 39.0,
}

OVERAGE_PRU_RATE_USD = 0.04


class GitHubCopilotGovernanceEngine:
    """
    Zero-Config Multi-Account + Enterprise ACR Connector for GitHub Copilot:
      1. Auto-discovers ALL local `gh auth` keyring accounts (e.g. both personal & EMEU `*_microsoft` accounts)
         and probes `/copilot_internal/user` for live Seat Plan, Mega-Credit Pool (e.g. 1,000,000 AI Credits),
         used/remaining %, and reset date — requiring ZERO Enterprise Owner / Org Admin PAT!
      2. Strictly read-only (`mode=ro`, zero prompt/turn text) aggregates local Copilot client 4D tokens & AIU
         from `~/.copilot/session-store.db` (`assistant_usage_events`) and computes Commercial Customer Shadow FinOps!
      3. Optional Org/Enterprise Billing API (`/orgs|enterprises/.../copilot/billing/seats`) + Azure Cost Management ACR reconciliation.
    """

    def __init__(self, db: Database, azure_ctl: Any, session_store_path: Path | None = None) -> None:
        self.db = db
        self.azure_ctl = azure_ctl
        self.session_store_path = session_store_path
        self._probe_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def get_config(self) -> dict[str, Any]:
        raw = dict(self.db.get_setting("github_copilot_settings") or {})
        has_tok = bool(raw.get("github_token"))
        if has_tok:
            raw["github_token"] = "••••••••"
        raw["has_github_token"] = has_tok
        return raw

    def update_config(self, req: GitHubCopilotConfigUpdate) -> dict[str, Any]:
        prev = self.db.get_setting("github_copilot_settings") or {}
        merged = req.model_dump()
        if not merged.get("preferred_gh_user") and prev.get("preferred_gh_user"):
            merged["preferred_gh_user"] = prev["preferred_gh_user"]
        if merged["github_token"] in ("", "••••••••") and prev.get("github_token"):
            merged["github_token"] = prev["github_token"]
        merged["updated_at"] = utc_now_iso()
        self.db.set_setting("github_copilot_settings", merged)
        self._probe_cache.clear()
        self.db.log_business_event("github_copilot_config_updated", detail=f"{req.scope_type}:{req.org_or_enterprise or merged.get('preferred_gh_user') or 'local'}")
        return self.get_config()

    @staticmethod
    def _clean_gh_env() -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}

    def _discover_gh_keyring_logins(self) -> list[str]:
        gh_bin = shutil.which("gh")
        if not gh_bin:
            return []
        try:
            proc = subprocess.run(
                [gh_bin, "auth", "status"],
                env=self._clean_gh_env(),
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            combined = f"{proc.stdout}\n{proc.stderr}"
            found: list[str] = []
            for m in re.finditer(r"account\s+([A-Za-z0-9_.-]+)", combined):
                acct = m.group(1).strip()
                if acct and acct not in found:
                    found.append(acct)
            return found[:5]
        except Exception:
            return []

    def _get_gh_token_for_user(self, username: str = "") -> str:
        gh_bin = shutil.which("gh")
        if not gh_bin:
            return ""
        cmd = [gh_bin, "auth", "token"]
        if username:
            cmd.extend(["--user", username])
        try:
            proc = subprocess.run(cmd, env=self._clean_gh_env(), capture_output=True, text=True, timeout=4, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except Exception:
            pass
        return ""

    def _probe_copilot_user_quota(self, token: str, cache_key: str, force: bool = False) -> dict[str, Any] | None:
        if not token:
            return None
        now_m = time.monotonic()
        cached = self._probe_cache.get(cache_key)
        if not force and cached and (now_m - cached[0] < 180.0):
            return cached[1]
        try:
            with httpx.Client(timeout=4.5) as http:
                r = http.get(
                    "https://api.github.com/copilot_internal/user",
                    headers={"Authorization": f"token {token}", "Accept": "application/json"},
                )
                if r.status_code != 200:
                    u = http.get(
                        "https://api.github.com/user",
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                    )
                    if u.status_code == 200:
                        login_fallback = str(u.json().get("login") or cache_key)
                        minimal = {
                            "login": login_fallback,
                            "copilot_plan": "none",
                            "access_type_sku": "no_copilot_seat",
                            "organizations": [],
                            "token_based_billing": False,
                            "quota_reset_date": "",
                            "entitlement": 0,
                            "credits_used": 0,
                            "remaining": 0,
                            "used_pct": 0.0,
                            "remaining_pct": 0.0,
                            "overage_count": 0,
                            "overage_permitted": False,
                            "is_internal_mega_pool": False,
                        }
                        self._probe_cache[cache_key] = (now_m, minimal)
                        return minimal
                    return None
                d = r.json()
                qs = d.get("quota_snapshots") or {}
                prem = qs.get("premium_interactions") or {}
                chat_q = qs.get("chat") or {}
                active_snap = prem if float(prem.get("entitlement") or 0) > 0 or bool(prem.get("unlimited")) else chat_q
                entitlement = int(round(float(active_snap.get("entitlement") or 0)))
                remaining = int(round(float(active_snap.get("remaining") or active_snap.get("quota_remaining") or 0)))
                credits_used = int(round(float(active_snap.get("credits_used") or max(0, entitlement - remaining))))
                rem_pct = round(
                    float(
                        active_snap.get("percent_remaining")
                        if active_snap.get("percent_remaining") is not None
                        else (100.0 if active_snap.get("unlimited") else 0.0)
                    ),
                    1,
                )
                used_pct = round(max(0.0, min(100.0, (credits_used / entitlement) * 100.0 if entitlement > 0 else 0.0)), 1)
                parsed = {
                    "login": str(d.get("login") or cache_key),
                    "copilot_plan": str(d.get("copilot_plan") or "unknown"),
                    "access_type_sku": str(d.get("access_type_sku") or ""),
                    "organizations": list(d.get("organization_login_list") or []),
                    "token_based_billing": bool(d.get("token_based_billing") or prem.get("token_based_billing")),
                    "quota_reset_date": str(d.get("quota_reset_date") or ""),
                    "entitlement": entitlement,
                    "credits_used": credits_used,
                    "remaining": remaining,
                    "used_pct": used_pct,
                    "remaining_pct": rem_pct,
                    "unlimited_chat": bool(chat_q.get("unlimited", False)),
                    "overage_count": int(prem.get("overage_count") or 0),
                    "overage_permitted": bool(prem.get("overage_permitted", False)),
                    "is_internal_mega_pool": entitlement >= 10000,
                }
                self._probe_cache[cache_key] = (now_m, parsed)
                return parsed
        except Exception:
            return None

    def _read_local_copilot_usage(self, store_override: Path | None = None) -> dict[str, Any]:
        """
        Strictly read-only (`mode=ro`) numeric aggregation over `~/.copilot/session-store.db` -> `assistant_usage_events`.
        NEVER reads `turns` or prompt/response text.
        """
        db_file = store_override or self.session_store_path
        if db_file is None:
            if os.environ.get("IGNORE_RUNTIME_SETTINGS") == "1":
                return {"available": False, "cycle_label": "", "totals": {}, "by_model": []}
            db_file = Path.home() / ".copilot" / "session-store.db"

        if not db_file.exists():
            return {"available": False, "cycle_label": "", "totals": {}, "by_model": []}

        now = datetime.now(timezone.utc)
        month_start_iso = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%d")
        tel = TelemetryEngine(self.db)

        try:
            conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_usage_events'"
                ).fetchone()
                if not has_tbl:
                    return {"available": False, "cycle_label": "", "totals": {}, "by_model": []}

                rows = conn.execute(
                    """
                    SELECT
                        COALESCE(NULLIF(copilot_usage_model, ''), model) AS mdl,
                        COALESCE(reasoning_effort, '') AS effort,
                        COUNT(*) AS calls,
                        SUM(COALESCE(input_tokens, 0)) AS raw_in,
                        SUM(COALESCE(cache_read_tokens, 0)) AS cr_tok,
                        SUM(COALESCE(cache_write_tokens, 0)) AS cw_tok,
                        SUM(COALESCE(output_tokens, 0)) AS out_tok,
                        SUM(COALESCE(reasoning_tokens, 0)) AS reas_tok,
                        SUM(COALESCE(request_multiplier, 1.0)) AS pru_sum,
                        SUM(COALESCE(total_nano_aiu, 0)) / 1e9 AS aiu_sum,
                        AVG(CASE WHEN time_to_first_token_ms > 0 THEN time_to_first_token_ms END) AS avg_ttft
                    FROM assistant_usage_events
                    WHERE substr(COALESCE(created_at, ''), 1, 10) >= ?
                    GROUP BY mdl, effort
                    ORDER BY aiu_sum DESC, calls DESC
                    """,
                    (month_start_iso,),
                ).fetchall()
                cycle_label = f"{month_start_iso} 至今 (当月计费周期)"
                if not rows:
                    rows = conn.execute(
                        """
                        SELECT
                            COALESCE(NULLIF(copilot_usage_model, ''), model) AS mdl,
                            COALESCE(reasoning_effort, '') AS effort,
                            COUNT(*) AS calls,
                            SUM(COALESCE(input_tokens, 0)) AS raw_in,
                            SUM(COALESCE(cache_read_tokens, 0)) AS cr_tok,
                            SUM(COALESCE(cache_write_tokens, 0)) AS cw_tok,
                            SUM(COALESCE(output_tokens, 0)) AS out_tok,
                            SUM(COALESCE(reasoning_tokens, 0)) AS reas_tok,
                            SUM(COALESCE(request_multiplier, 1.0)) AS pru_sum,
                            SUM(COALESCE(total_nano_aiu, 0)) / 1e9 AS aiu_sum,
                            AVG(CASE WHEN time_to_first_token_ms > 0 THEN time_to_first_token_ms END) AS avg_ttft
                        FROM assistant_usage_events
                        GROUP BY mdl, effort
                        ORDER BY aiu_sum DESC, calls DESC
                        """
                    ).fetchall()
                    cycle_label = "本机历史累计"
            finally:
                conn.close()
        except Exception:
            return {"available": False, "cycle_label": "", "totals": {}, "by_model": []}

        by_model: list[dict[str, Any]] = []
        tot_calls = 0
        tot_u_in = 0
        tot_cr = 0
        tot_cw = 0
        tot_out = 0
        tot_pru = 0.0
        tot_aiu = 0.0
        tot_eq_foundry_usd = 0.0

        for r in rows:
            calls = int(r["calls"] or 0)
            raw_in = int(r["raw_in"] or 0)
            cr = int(r["cr_tok"] or 0)
            cw = int(r["cw_tok"] or 0)
            # In Copilot usage events, input_tokens is total prompt tokens (including cache_read_tokens)
            u_in = max(0, raw_in - cr - cw) if raw_in >= (cr + cw) else raw_in
            out_t = int(r["out_tok"] or 0)
            pru = round(float(r["pru_sum"] or calls), 2)
            aiu = round(float(r["aiu_sum"] or 0.0), 2)
            mdl_name = str(r["mdl"] or "unknown")
            eq_cost = tel.calculate_cost(
                mdl_name,
                {
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr,
                    "cache_write_tokens": cw,
                    "output_tokens": out_t,
                },
                avg_prompt_per_call=(u_in + cr + cw) / max(1, calls),
            )
            prompt_tot = u_in + cr + cw
            by_model.append(
                {
                    "model": mdl_name,
                    "reasoning_effort": str(r["effort"] or "std"),
                    "calls": calls,
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr,
                    "cache_write_tokens": cw,
                    "output_tokens": out_t,
                    "cache_hit_pct": round((cr / max(1, prompt_tot)) * 100.0, 1) if prompt_tot > 0 else 0.0,
                    "ai_credits": aiu,
                    "classic_pru": pru,
                    "avg_ttft_ms": int(round(float(r["avg_ttft"] or 0))),
                    "equivalent_foundry_usd": round(float(eq_cost["cost_usd"]), 2),
                }
            )
            tot_calls += calls
            tot_u_in += u_in
            tot_cr += cr
            tot_cw += cw
            tot_out += out_t
            tot_pru += pru
            tot_aiu += aiu
            tot_eq_foundry_usd += float(eq_cost["cost_usd"])

        return {
            "available": len(by_model) > 0,
            "cycle_label": cycle_label,
            "totals": {
                "calls": tot_calls,
                "uncached_input_tokens": tot_u_in,
                "cache_read_tokens": tot_cr,
                "cache_write_tokens": tot_cw,
                "output_tokens": tot_out,
                "total_tokens": tot_u_in + tot_cr + tot_cw + tot_out,
                "ai_credits": round(tot_aiu, 2),
                "classic_pru": round(tot_pru, 2),
                "equivalent_foundry_usd": round(tot_eq_foundry_usd, 2),
            },
            "by_model": by_model[:15],
        }

    @staticmethod
    def _build_commercial_shadow_eval(
        personal_quota: dict[str, Any] | None,
        local_usage: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Helps internal mega-credit holders (e.g. Microsoft 1,000,000 AI Credits) evaluate what the SAME
        observed workload would cost an external commercial customer on Enterprise ($39/1000 PRU),
        Business ($19/300 PRU), or self-hosted Azure Foundry API!
        """
        lt = local_usage.get("totals") or {}
        pq = personal_quota or {}
        credits_used = int(pq.get("credits_used") or round(float(lt.get("ai_credits") or 0)))
        entitlement = int(pq.get("entitlement") or 1000)
        # Convert token-based AIU (~10 AIU per standard turn) to classic PRU if local multiplier table isn't present
        observed_pru = float(lt.get("classic_pru") or 0.0)
        if observed_pru <= 0 and credits_used > 0:
            observed_pru = round(credits_used / 10.0, 1) if pq.get("token_based_billing") and entitlement >= 10000 else float(credits_used)

        ent_over_pru = max(0.0, observed_pru - 1000.0)
        ent_1seat_usd = round(39.0 + ent_over_pru * OVERAGE_PRU_RATE_USD, 2)
        biz_over_pru = max(0.0, observed_pru - 300.0)
        biz_1seat_usd = round(19.0 + biz_over_pru * OVERAGE_PRU_RATE_USD, 2)
        eq_foundry_usd = round(float(lt.get("equivalent_foundry_usd") or (observed_pru * 0.065)), 2)
        actual_internal_overage_usd = round(int(pq.get("overage_count") or 0) * OVERAGE_PRU_RATE_USD, 2)

        if eq_foundry_usd > 0 and ent_1seat_usd < eq_foundry_usd * 0.75:
            verdict = "高频交互式 Agent 编程在商业版 Copilot Enterprise ($39+PRU) 下比纯 API 按量直连更省成本；批量无人值守任务建议接自家 Azure Foundry。"
        else:
            verdict = "重度长上下文批处理可结合自家 Azure Foundry Prompt Cache (1折缓存读) 分流，避免单席位超额 PRU 持续冲高客户 ACR。"

        return {
            "observed_ai_credits": credits_used,
            "observed_classic_pru": round(observed_pru, 1),
            "internal_actual_overage_usd": actual_internal_overage_usd,
            "external_enterprise_1seat_usd": ent_1seat_usd,
            "external_enterprise_overage_usd": round(ent_over_pru * OVERAGE_PRU_RATE_USD, 2),
            "external_business_1seat_usd": biz_1seat_usd,
            "self_hosted_foundry_cached_usd": eq_foundry_usd,
            "verdict": verdict,
        }

    def _resolve_gh_token_and_login(self, cfg: dict[str, Any], force_refresh: bool = False) -> tuple[str, str, list[dict[str, Any]], dict[str, Any] | None]:
        """Discovers all local `gh` accounts + probes `/copilot_internal/user`, auto-preferring Enterprise/EMEU accounts!"""
        if cfg.get("auth_mode") == "pat_token" and cfg.get("github_token"):
            tok = str(cfg["github_token"]).strip()
            pq = self._probe_copilot_user_quota(tok, "configured_pat", force=force_refresh)
            acct_list = [
                {
                    "login": pq["login"],
                    "copilot_plan": pq["copilot_plan"],
                    "organizations": pq["organizations"],
                    "entitlement": pq["entitlement"],
                    "credits_used": pq["credits_used"],
                    "used_pct": pq["used_pct"],
                    "selected": True,
                }
            ] if pq else []
            return tok, "configured_pat", acct_list, pq

        logins = self._discover_gh_keyring_logins()
        preferred = str(cfg.get("preferred_gh_user") or "").strip()
        probed_accounts: list[tuple[str, str, dict[str, Any]]] = []

        if logins:
            for lg in logins:
                tok = self._get_gh_token_for_user(lg)
                if not tok:
                    continue
                pq = self._probe_copilot_user_quota(tok, f"gh:{lg}", force=force_refresh)
                if pq:
                    probed_accounts.append((lg, tok, pq))
        else:
            tok = self._get_gh_token_for_user("")
            if tok:
                pq = self._probe_copilot_user_quota(tok, "gh:default", force=force_refresh)
                if pq:
                    probed_accounts.append((pq["login"], tok, pq))

        if not probed_accounts:
            return "", "none", [], None

        # Pick explicit user preference if matched; else auto-select Enterprise/Business or highest AI Credit entitlement!
        chosen = next((item for item in probed_accounts if item[0] == preferred or item[2]["login"] == preferred), None)
        if chosen is None:
            chosen = max(
                probed_accounts,
                key=lambda item: (
                    1 if item[2]["copilot_plan"] in ("enterprise", "business") else 0,
                    item[2]["entitlement"],
                ),
            )

        selected_login = chosen[2]["login"]
        discovered_cards = [
            {
                "login": pq["login"],
                "copilot_plan": pq["copilot_plan"],
                "organizations": pq["organizations"],
                "entitlement": pq["entitlement"],
                "credits_used": pq["credits_used"],
                "used_pct": pq["used_pct"],
                "selected": pq["login"] == selected_login,
            }
            for _lg, _tk, pq in probed_accounts
        ]
        return chosen[1], "host_gh_cli", discovered_cards, chosen[2]

    def _query_azure_acr_github_spend(self, subscription_id: str) -> float | None:
        if not subscription_id or self.azure_ctl is None:
            return None
        arm_tok = self.azure_ctl.get_bearer_token("https://management.azure.com")
        if not arm_tok:
            return None
        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT00:00:00Z")
        today_end = now.strftime("%Y-%m-%dT23:59:59Z")
        url = f"https://management.azure.com/subscriptions/{subscription_id}/providers/Microsoft.CostManagement/query?api-version=2023-11-01"
        body = {
            "type": "ActualCost",
            "timeframe": "Custom",
            "timePeriod": {"from": month_start, "to": today_end},
            "dataset": {
                "granularity": "None",
                "aggregation": {"totalCost": {"name": "Cost", "function": "Sum"}},
                "grouping": [{"type": "Dimension", "name": "ServiceName"}],
            },
        }
        try:
            resp = httpx.post(url, headers={"Authorization": f"Bearer {arm_tok}", "Content-Type": "application/json"}, json=body, timeout=7.0)
            if resp.status_code == 200:
                rows = (resp.json().get("properties") or {}).get("rows") or []
                gh_cost = 0.0
                for row in rows:
                    row_str = " ".join(str(x).lower() for x in row)
                    if "github" in row_str or "copilot" in row_str:
                        gh_cost += float(row[0] or 0.0)
                return round(gh_cost, 2)
        except Exception:
            pass
        return None

    def get_summary(
        self,
        workspace_mode: str = "azure_live",
        force_refresh: bool = False,
        preferred_gh_user_override: str = "",
    ) -> dict[str, Any]:
        raw_cfg = dict(self.db.get_setting("github_copilot_settings") or {})
        if preferred_gh_user_override:
            raw_cfg["preferred_gh_user"] = preferred_gh_user_override
            self.db.set_setting("github_copilot_settings", {**raw_cfg, "updated_at": utc_now_iso()})
        enabled = bool(raw_cfg.get("enabled", False))
        plan_tier = str(raw_cfg.get("plan_tier") or "enterprise")
        included_pru = PLAN_INCLUDED_PRU.get(plan_tier, 1000)
        seat_price = PLAN_SEAT_PRICE_USD.get(plan_tier, 39.0)
        org_slug = str(raw_cfg.get("org_or_enterprise") or "").strip()
        scope_type = str(raw_cfg.get("scope_type") or "org")

        # Demo Sandbox Mode -> Rich Realistic EMEU Seat, Mega-Credit Snapshot & Local 4D/AIU Demonstration!
        if workspace_mode == "demo_sandbox" or os.environ.get("FG_AZURE_MODE") == "twin":
            demo_pq = {
                "login": "alice_emeu",
                "copilot_plan": "enterprise",
                "access_type_sku": "copilot_enterprise_seat_quota",
                "organizations": ["contoso-emeu"],
                "token_based_billing": True,
                "quota_reset_date": "2026-12-01",
                "entitlement": 1000000,
                "credits_used": 85945,
                "remaining": 914055,
                "used_pct": 8.6,
                "remaining_pct": 91.4,
                "unlimited_chat": True,
                "overage_count": 0,
                "overage_permitted": True,
                "is_internal_mega_pool": True,
            }
            demo_local = self._read_local_copilot_usage()
            if not demo_local.get("available"):
                demo_local = {
                    "available": True,
                    "cycle_label": "Demo 本月计费周期",
                    "totals": {
                        "calls": 412,
                        "uncached_input_tokens": 1820000,
                        "cache_read_tokens": 9450000,
                        "cache_write_tokens": 620000,
                        "output_tokens": 195000,
                        "total_tokens": 12085000,
                        "ai_credits": 4280.5,
                        "classic_pru": 438.0,
                        "equivalent_foundry_usd": 11.85,
                    },
                    "by_model": [
                        {
                            "model": "gpt-6.2-sol",
                            "reasoning_effort": "high",
                            "calls": 220,
                            "uncached_input_tokens": 960000,
                            "cache_read_tokens": 5800000,
                            "cache_write_tokens": 310000,
                            "output_tokens": 112000,
                            "cache_hit_pct": 82.0,
                            "ai_credits": 2410.2,
                            "classic_pru": 220.0,
                            "avg_ttft_ms": 285,
                            "equivalent_foundry_usd": 6.92,
                        },
                        {
                            "model": "claude-opus-5",
                            "reasoning_effort": "medium",
                            "calls": 192,
                            "uncached_input_tokens": 860000,
                            "cache_read_tokens": 3650000,
                            "cache_write_tokens": 310000,
                            "output_tokens": 83000,
                            "cache_hit_pct": 75.7,
                            "ai_credits": 1870.3,
                            "classic_pru": 218.0,
                            "avg_ttft_ms": 340,
                            "equivalent_foundry_usd": 4.93,
                        },
                    ],
                }
            seats_list = [
                {
                    "login": "alice_emeu",
                    "plan": "enterprise",
                    "editor": "GitHub Copilot App / VS Code",
                    "last_activity_at": utc_now_iso(),
                    "idle_days": 0,
                    "included_pru": 1000,
                    "used_pru": 1340,
                    "overage_pru": 340,
                    "overage_acr_usd": round(340 * OVERAGE_PRU_RATE_USD, 2),
                    "status": "overage_acr_billing",
                },
                {
                    "login": "bob_emeu",
                    "plan": "enterprise",
                    "editor": "Copilot CLI / JetBrains",
                    "last_activity_at": utc_now_iso(),
                    "idle_days": 1,
                    "included_pru": 1000,
                    "used_pru": 780,
                    "overage_pru": 0,
                    "overage_acr_usd": 0.0,
                    "status": "healthy_active",
                },
                {
                    "login": "charlie_contractor_emeu",
                    "plan": "business",
                    "editor": "None (Inactive)",
                    "last_activity_at": (datetime.now(timezone.utc) - timedelta(days=38)).replace(microsecond=0).isoformat(),
                    "idle_days": 38,
                    "included_pru": 300,
                    "used_pru": 0,
                    "overage_pru": 0,
                    "overage_acr_usd": 0.0,
                    "status": "zombie_reclaimable_30d",
                },
            ]
            base_seats_usd = 39.0 + 39.0 + 19.0
            overage_usd = round(340 * OVERAGE_PRU_RATE_USD, 2)
            return {
                "enabled": True,
                "data_source": "demo_emeu_sandbox",
                "detected_github_user": demo_pq["login"],
                "discovered_accounts": [
                    {
                        "login": "alice_emeu",
                        "copilot_plan": "enterprise",
                        "organizations": ["contoso-emeu"],
                        "entitlement": 1000000,
                        "credits_used": 85945,
                        "used_pct": 8.6,
                        "selected": True,
                    }
                ],
                "personal_seat_quota": demo_pq,
                "local_client_usage": demo_local,
                "commercial_shadow_eval": self._build_commercial_shadow_eval(demo_pq, demo_local),
                "boundary_explanation": "GitHub Copilot (EMEU) 走 GitHub 官方 SaaS 通道，不经过本地 :8787 网关；但其席位月费与超额高级请求 ($0.04/次) 会直接汇入绑定的 Azure 订阅产生 ACR 消费。",
                "plan_tier": plan_tier,
                "org_or_enterprise": org_slug or "contoso-emeu",
                "total_seats": 3,
                "active_seats_30d": 2,
                "zombie_seats_30d": 1,
                "reclaimable_monthly_usd": 19.0,
                "base_seat_commitment_usd": base_seats_usd,
                "total_included_pru": 2300,
                "total_used_pru": 2120,
                "total_overage_pru": 340,
                "overage_acr_usd": overage_usd,
                "total_azure_acr_impact_usd": round(base_seats_usd + overage_usd, 2),
                "monthly_overage_cap_usd": float(raw_cfg.get("monthly_overage_cap_usd") or 500.0),
                "seats": seats_list,
                "config": self.get_config(),
            }

        # Live Mode -> Zero-Config Multi-Account Personal Quota + Local 4D/AIU + Optional Org Billing!
        gh_tok, tok_source, discovered_accounts, personal_quota = self._resolve_gh_token_and_login(
            raw_cfg, force_refresh=force_refresh
        )
        local_usage = self._read_local_copilot_usage()
        shadow_eval = self._build_commercial_shadow_eval(personal_quota, local_usage)
        detected_gh_user = str(personal_quota["login"]) if personal_quota else ""
        seats_list = []

        if personal_quota and personal_quota.get("entitlement", 0) > 0:
            orgs_str = ", ".join(personal_quota.get("organizations") or []) or personal_quota.get("copilot_plan")
            api_note = f"已自动连接 {detected_gh_user} ({orgs_str}) 实时席位额度快照"
        else:
            api_note = "已读取本机 GitHub 登录态（可切换上方企业账号查看实时 AI Credit 快照）"

        if gh_tok and enabled and org_slug:
            try:
                with httpx.Client(timeout=5.0, headers={"Authorization": f"Bearer {gh_tok}", "Accept": "application/vnd.github+json"}) as http:
                    ep = (
                        f"https://api.github.com/enterprises/{org_slug}/copilot/billing/seats?per_page=100"
                        if scope_type == "enterprise"
                        else f"https://api.github.com/orgs/{org_slug}/copilot/billing/seats?per_page=100"
                    )
                    s_resp = http.get(ep)
                    if s_resp.status_code == 200:
                        s_body = s_resp.json()
                        now_dt = datetime.now(timezone.utc)
                        for st in s_body.get("seats") or []:
                            assignee = (st.get("assignee") or {}).get("login") or "member"
                            last_act = st.get("last_activity_at")
                            idle_d = 99
                            if last_act:
                                try:
                                    dt_a = datetime.fromisoformat(str(last_act).replace("Z", "+00:00"))
                                    idle_d = max(0, (now_dt - dt_a).days)
                                except Exception:
                                    idle_d = 0
                            st_plan = "enterprise" if str(st.get("plan_type") or plan_tier).lower().startswith("ent") else "business"
                            seats_list.append(
                                {
                                    "login": assignee,
                                    "plan": st_plan,
                                    "editor": str(st.get("last_activity_editor") or "Unrecorded"),
                                    "last_activity_at": last_act or "",
                                    "idle_days": idle_d,
                                    "included_pru": PLAN_INCLUDED_PRU[st_plan],
                                    "used_pru": 0,
                                    "overage_pru": 0,
                                    "overage_acr_usd": 0.0,
                                    "status": "zombie_reclaimable_30d" if idle_d >= 30 else "healthy_active",
                                }
                            )
                        api_note = f"已从 GitHub {scope_type} ({org_slug}) 同步 {len(seats_list)} 个组织席位"
                    elif s_resp.status_code in (401, 403, 404):
                        api_note = f"个人席位配额已实时读取；全组织席位表需组织管理员 manage_billing:copilot 权限 (HTTP {s_resp.status_code})。"
            except Exception as exc:
                api_note = f"GitHub 组织账单接口网络受限 ({exc.__class__.__name__})"

        override_cnt = int(raw_cfg.get("assigned_seats_override") or 0)
        total_seats = len(seats_list) if seats_list else (override_cnt if enabled else (1 if personal_quota and personal_quota.get("entitlement", 0) > 0 else 0))
        zombie_cnt = sum(1 for s in seats_list if s["idle_days"] >= 30)
        active_cnt = max(0, total_seats - zombie_cnt)
        base_seats_usd = round((len(seats_list) or override_cnt) * seat_price, 2) if enabled else 0.0

        acr_sub_id = str(raw_cfg.get("azure_acr_subscription_id") or "")
        observed_acr = self._query_azure_acr_github_spend(acr_sub_id) if (enabled and acr_sub_id) else None
        overage_acr_usd = round(max(0.0, (observed_acr - base_seats_usd)), 2) if (observed_acr is not None and observed_acr > base_seats_usd) else 0.0
        total_acr_usd = observed_acr if observed_acr is not None else base_seats_usd

        return {
            "enabled": enabled,
            "data_source": tok_source,
            "detected_github_user": detected_gh_user,
            "discovered_accounts": discovered_accounts,
            "personal_seat_quota": personal_quota,
            "local_client_usage": local_usage,
            "commercial_shadow_eval": shadow_eval,
            "api_status_note": api_note,
            "boundary_explanation": "EMEU 企业版 GitHub Copilot 直连 GitHub SaaS，不走 Azure Foundry 推理接口；但企业绑定 Azure 订阅计费后，席位月费 ($19/$39) 与耗尽额度后的超额请求 ($0.04/次) 均会计入微软云 ACR 账单。",
            "plan_tier": plan_tier,
            "org_or_enterprise": org_slug or (", ".join(personal_quota.get("organizations") or []) if personal_quota else ""),
            "total_seats": total_seats,
            "active_seats_30d": active_cnt,
            "zombie_seats_30d": zombie_cnt,
            "reclaimable_monthly_usd": round(zombie_cnt * seat_price, 2),
            "base_seat_commitment_usd": base_seats_usd,
            "total_included_pru": (personal_quota["entitlement"] if (personal_quota and not seats_list and override_cnt == 0) else total_seats * included_pru),
            "total_used_pru": (personal_quota["credits_used"] if (personal_quota and not seats_list) else sum(s["used_pru"] for s in seats_list)),
            "total_overage_pru": int(round(overage_acr_usd / OVERAGE_PRU_RATE_USD)) if overage_acr_usd > 0 else (int(personal_quota.get("overage_count") or 0) if personal_quota else 0),
            "overage_acr_usd": overage_acr_usd,
            "total_azure_acr_impact_usd": round(total_acr_usd, 2),
            "monthly_overage_cap_usd": float(raw_cfg.get("monthly_overage_cap_usd") or 500.0),
            "seats": seats_list,
            "config": self.get_config(),
        }
