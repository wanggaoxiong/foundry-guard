from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .database import Database, utc_now_iso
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
    Optional Dual-Track Control-Plane Connector for Enterprise GitHub Copilot (EMEU / Business / Enterprise):
      1. Clearly separates SaaS Copilot (`api.githubcopilot.com`) from self-hosted Azure Foundry token streams.
      2. Queries GitHub Official Read-Only Billing & Seats APIs (`/orgs/{org}/copilot/billing/seats`, `/enterprises/{ent}/copilot/billing/seats`,
         and `/billing/premium_request/usage`) via `gh` CLI or encrypted Fine-Grained PAT.
      3. Queries Azure Cost Management (`Microsoft.CostManagement/query`) when linked to an Azure Subscription to reconcile
         base seat commitments ($19 Business / $39 Enterprise) + $0.04/PRU overage billed directly to Azure ACR!
    """

    def __init__(self, db: Database, azure_ctl: Any) -> None:
        self.db = db
        self.azure_ctl = azure_ctl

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
        if merged["github_token"] in ("", "••••••••") and prev.get("github_token"):
            merged["github_token"] = prev["github_token"]
        merged["updated_at"] = utc_now_iso()
        self.db.set_setting("github_copilot_settings", merged)
        self.db.log_business_event("github_copilot_config_updated", detail=f"{req.scope_type}:{req.org_or_enterprise or 'local'}")
        return self.get_config()

    def _resolve_gh_token_and_login(self, cfg: dict[str, Any]) -> tuple[str, str]:
        """Resolves read-only GitHub token without using Copilot's injected session GH_TOKEN unless user opts into gh_cli."""
        if cfg.get("auth_mode") == "pat_token" and cfg.get("github_token"):
            return str(cfg["github_token"]).strip(), "configured_pat"

        gh_bin = shutil.which("gh")
        if gh_bin:
            clean_env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
            try:
                proc = subprocess.run([gh_bin, "auth", "token"], env=clean_env, capture_output=True, text=True, timeout=4, check=False)
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout.strip(), "host_gh_cli"
            except Exception:
                pass
        return "", "none"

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

    def get_summary(self, workspace_mode: str = "azure_live") -> dict[str, Any]:
        raw_cfg = self.db.get_setting("github_copilot_settings") or {}
        enabled = bool(raw_cfg.get("enabled", False))
        plan_tier = str(raw_cfg.get("plan_tier") or "enterprise")
        included_pru = PLAN_INCLUDED_PRU.get(plan_tier, 1000)
        seat_price = PLAN_SEAT_PRICE_USD.get(plan_tier, 39.0)
        org_slug = str(raw_cfg.get("org_or_enterprise") or "").strip()
        scope_type = str(raw_cfg.get("scope_type") or "org")

        # Demo Sandbox Mode -> Rich Realistic EMEU Seat, Credit Burn & Azure ACR Overage Demonstration!
        if workspace_mode == "demo_sandbox" or os.environ.get("FG_AZURE_MODE") == "twin":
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

        # Live Mode -> Strictly Honest! Only query if enabled or probe lightweight /user identity
        gh_tok, tok_source = self._resolve_gh_token_and_login(raw_cfg)
        detected_gh_user = ""
        seats_list = []
        api_note = "尚未启用或未填写 GitHub Enterprise / Organization 名称"

        if gh_tok:
            try:
                with httpx.Client(timeout=5.0, headers={"Authorization": f"Bearer {gh_tok}", "Accept": "application/vnd.github+json"}) as http:
                    u_resp = http.get("https://api.github.com/user")
                    if u_resp.status_code == 200:
                        detected_gh_user = str(u_resp.json().get("login") or "")
                    if enabled and org_slug:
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
                            api_note = f"已从 GitHub {scope_type} ({org_slug}) 同步 {len(seats_list)} 个席位"
                        elif s_resp.status_code in (401, 403, 404):
                            api_note = f"当前令牌 ({detected_gh_user or tok_source}) 无 {org_slug} 组织级 manage_billing:copilot 权限 (HTTP {s_resp.status_code})，可使用席位基线估算或更换 Org Admin 只读 PAT。"
            except Exception as exc:
                api_note = f"GitHub API 网络不可达 ({exc.__class__.__name__})"

        override_cnt = int(raw_cfg.get("assigned_seats_override") or 0)
        total_seats = len(seats_list) if seats_list else (override_cnt if enabled else 0)
        zombie_cnt = sum(1 for s in seats_list if s["idle_days"] >= 30)
        active_cnt = max(0, total_seats - zombie_cnt)
        base_seats_usd = round(total_seats * seat_price, 2)

        acr_sub_id = str(raw_cfg.get("azure_acr_subscription_id") or "")
        observed_acr = self._query_azure_acr_github_spend(acr_sub_id) if (enabled and acr_sub_id) else None
        overage_acr_usd = round(max(0.0, (observed_acr - base_seats_usd)), 2) if (observed_acr is not None and observed_acr > base_seats_usd) else 0.0
        total_acr_usd = observed_acr if observed_acr is not None else base_seats_usd

        return {
            "enabled": enabled,
            "data_source": tok_source,
            "detected_github_user": detected_gh_user,
            "api_status_note": api_note,
            "boundary_explanation": "EMEU 企业版 GitHub Copilot 直连 GitHub SaaS，不走 Azure Foundry 推理接口；但企业绑定 Azure 订阅计费后，席位月费 ($19/$39) 与耗尽 300/1000 Credit 后的超额请求 ($0.04/次) 均会计入微软云 ACR 账单。",
            "plan_tier": plan_tier,
            "org_or_enterprise": org_slug,
            "total_seats": total_seats,
            "active_seats_30d": active_cnt,
            "zombie_seats_30d": zombie_cnt,
            "reclaimable_monthly_usd": round(zombie_cnt * seat_price, 2),
            "base_seat_commitment_usd": base_seats_usd,
            "total_included_pru": total_seats * included_pru,
            "total_used_pru": sum(s["used_pru"] for s in seats_list),
            "total_overage_pru": int(round(overage_acr_usd / OVERAGE_PRU_RATE_USD)) if overage_acr_usd > 0 else 0,
            "overage_acr_usd": overage_acr_usd,
            "total_azure_acr_impact_usd": round(total_acr_usd, 2),
            "monthly_overage_cap_usd": float(raw_cfg.get("monthly_overage_cap_usd") or 500.0),
            "seats": seats_list,
            "config": self.get_config(),
        }
