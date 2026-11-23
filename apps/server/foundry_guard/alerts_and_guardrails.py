from __future__ import annotations

import json
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

import httpx

from .database import Database, utc_now_iso
from .security_and_azure import AzureFoundryControlEngine


class AlertAndGuardrailEngine:
    """
    Evaluates real-time security & cost guardrails on every invocation,
    dispatches Email / SMS / Microsoft Teams Adaptive Cards, and triggers
    millisecond Kill-Switch (Principal Freeze or Emergency Dual-Key Rotation).
    """

    def __init__(self, db: Database, azure_engine: AzureFoundryControlEngine) -> None:
        self.db = db
        self.azure_engine = azure_engine

    def build_teams_adaptive_card(self, severity: str, title: str, detail: str, principal_email: str | None, action_taken: str) -> dict[str, Any]:
        color = "attention" if severity == "critical" else "warning"
        return {
            "type": "message",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "content": {
                        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                        "type": "AdaptiveCard",
                        "version": "1.5",
                        "body": [
                            {"type": "TextBlock", "text": f"Foundry Guard · {severity.upper()}", "weight": "Bolder", "color": color},
                            {"type": "TextBlock", "text": title, "size": "Medium", "weight": "Bolder", "wrap": True},
                            {"type": "TextBlock", "text": detail, "wrap": True, "isSubtle": True},
                            {
                                "type": "FactSet",
                                "facts": [
                                    {"title": "Principal", "value": principal_email or "System / Resource"},
                                    {"title": "Auto-Mitigation", "value": action_taken},
                                    {"title": "Timestamp (UTC)", "value": utc_now_iso()},
                                ],
                            },
                        ],
                    },
                }
            ],
        }

    def dispatch_alert(
        self,
        *,
        rule_name: str,
        severity: str,
        title: str,
        detail: str,
        principal_email: str | None,
        channels: list[str],
        auto_action_taken: str,
        dedup_window_minutes: int = 5,
    ) -> dict[str, Any]:
        # 5-Minute Alert Deduplication Cooldown: suppress repeated identical alerts within active window
        if dedup_window_minutes > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(minutes=dedup_window_minutes)).replace(microsecond=0).isoformat()
            with self.db.connect() as conn:
                dup = conn.execute(
                    """
                    SELECT id, created_at FROM alert_events
                    WHERE rule_name = ? AND COALESCE(principal_email, '') = COALESCE(?, '') AND created_at >= ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (rule_name, principal_email, cutoff_iso),
                ).fetchone()
            if dup:
                return {
                    "id": dup["id"],
                    "deduplicated": True,
                    "rule_name": rule_name,
                    "severity": severity,
                    "title": title,
                    "principal_email": principal_email,
                    "auto_action_taken": auto_action_taken,
                    "created_at": dup["created_at"],
                }

        notif_cfg = self.db.get_setting("notification_channels")
        teams_card = self.build_teams_adaptive_card(severity, title, detail, principal_email, auto_action_taken)
        delivery_results: dict[str, str] = {}

        if "teams" in channels:
            webhook = notif_cfg.get("teams_webhook_url", "").strip()
            if webhook:
                try:
                    resp = httpx.post(webhook, json=teams_card, timeout=4.0)
                    delivery_results["teams"] = f"sent_http_{resp.status_code}"
                except Exception as exc:
                    delivery_results["teams"] = f"webhook_error:{exc.__class__.__name__}"
            else:
                delivery_results["teams"] = "adaptive_card_staged_local"

        if "sms" in channels:
            sms_hook = notif_cfg.get("sms_webhook_url", "").strip()
            sms_to = notif_cfg.get("sms_to", "+8613800138000")
            sms_body = {"to": sms_to, "message": f"[FoundryGuard {severity.upper()}] {title} — {auto_action_taken}"}
            if sms_hook:
                try:
                    resp = httpx.post(sms_hook, json=sms_body, timeout=4.0)
                    delivery_results["sms"] = f"sent_http_{resp.status_code}"
                except Exception as exc:
                    delivery_results["sms"] = f"sms_error:{exc.__class__.__name__}"
            else:
                delivery_results["sms"] = f"queued_for_{sms_to}"

        if "email" in channels:
            smtp_host = notif_cfg.get("smtp_host", "").strip()
            email_to = notif_cfg.get("email_to", "secops@contoso.com")
            if smtp_host:
                try:
                    msg = EmailMessage()
                    msg["Subject"] = f"[Foundry Guard] {title}"
                    msg["From"] = "noreply@foundry-guard.local"
                    msg["To"] = email_to
                    msg.set_content(f"{detail}\n\nAuto-Mitigation: {auto_action_taken}")
                    with smtplib.SMTP(smtp_host, 25, timeout=4) as smtp:
                        smtp.send_message(msg)
                    delivery_results["email"] = f"sent_to_{email_to}"
                except Exception as exc:
                    delivery_results["email"] = f"smtp_error:{exc.__class__.__name__}"
            else:
                delivery_results["email"] = f"logged_for_{email_to}"

        evt_id = f"alt-{secrets.token_hex(5)}"
        now_iso = utc_now_iso()
        payload_preview = {
            "delivery_results": delivery_results,
            "teams_adaptive_card": teams_card,
        }

        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO alert_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    evt_id,
                    rule_name,
                    severity,
                    title,
                    detail,
                    principal_email,
                    json.dumps(channels),
                    auto_action_taken,
                    json.dumps(payload_preview, ensure_ascii=False),
                    now_iso,
                ),
            )

        return {
            "id": evt_id,
            "rule_name": rule_name,
            "severity": severity,
            "title": title,
            "detail": detail,
            "principal_email": principal_email,
            "channels": channels,
            "auto_action_taken": auto_action_taken,
            "delivery_results": delivery_results,
            "created_at": now_iso,
        }

    def evaluate_post_invocation(self, invocation: dict[str, Any]) -> list[dict[str, Any]]:
        """Runs active guardrail rules immediately after recording an invocation."""
        triggered: list[dict[str, Any]] = []
        email = invocation["principal_email"]
        now = datetime.now(timezone.utc)

        with self.db.connect() as conn:
            rules = [dict(r) for r in conn.execute("SELECT * FROM alert_rules WHERE enabled = 1").fetchall()]
            principal = conn.execute("SELECT * FROM principals WHERE email = ?", (email,)).fetchone()
            resource = conn.execute("SELECT * FROM foundry_resources WHERE name = ?", (invocation["resource_name"],)).fetchone()

        for rule in rules:
            channels = json.loads(rule["channels_json"])
            window_cutoff = (now - timedelta(minutes=int(rule["window_minutes"]))).replace(microsecond=0).isoformat()

            # 1. Multi-IP / Cross-Geo Token Theft Detection
            if rule["metric_type"] == "multi_ip_anomaly":
                with self.db.connect() as conn:
                    distinct_ips = conn.execute(
                        "SELECT COUNT(DISTINCT client_ip) AS cnt FROM request_ledger WHERE principal_email = ? AND timestamp >= ?",
                        (email, window_cutoff),
                    ).fetchone()["cnt"]
                if distinct_ips >= int(rule["threshold"]):
                    action = "logged_only"
                    if rule["auto_freeze"] and principal:
                        with self.db.connect() as conn:
                            conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (email,))
                        action = f"auto_froze_principal:{email}"
                    if rule["auto_rotate_keys"] and resource:
                        self.azure_engine.rotate_dual_keys_zero_downtime(resource["id"], trigger_source="guardrail_multi_ip")
                        action += "+rotated_foundry_keys"
                    evt = self.dispatch_alert(
                        rule_name=rule["name"],
                        severity="critical",
                        title=f"检测到疑似 Token 盗刷：{email} 在 {rule['window_minutes']} 分钟内跨 {distinct_ips} 个独立 IP 并发调用",
                        detail=f"最近请求来自 {invocation['client_ip']} ({invocation['geo_location']})，目标 {invocation['region']}/{invocation['deployment_name']}。",
                        principal_email=email,
                        channels=channels,
                        auto_action_taken=action,
                        dedup_window_minutes=int(rule["window_minutes"]),
                    )
                    if not evt.get("deduplicated"):
                        triggered.append(evt)

            # 2. Daily Budget Cap Protection
            elif rule["metric_type"] == "daily_budget_pct" and principal:
                day_cutoff = (now - timedelta(hours=24)).replace(microsecond=0).isoformat()
                with self.db.connect() as conn:
                    spent = float(
                        conn.execute(
                            "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE principal_email = ? AND timestamp >= ?",
                            (email, day_cutoff),
                        ).fetchone()["s"]
                    )
                budget = max(0.01, float(principal["daily_budget_usd"]))
                pct = (spent / budget) * 100.0
                if pct >= float(rule["threshold"]):
                    action = "warning_notified"
                    if pct >= 100.0 and rule["auto_freeze"]:
                        with self.db.connect() as conn:
                            conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (email,))
                        action = f"budget_exceeded_auto_froze:{email}"
                    evt = self.dispatch_alert(
                        rule_name=rule["name"],
                        severity="critical" if pct >= 100.0 else "warning",
                        title=f"单日预算水位告警：{email} 已消耗 {pct:.1f}% (${spent:.4f} / ${budget:.2f})",
                        detail=f"触发模型：{invocation['region']}/{invocation['deployment_name']}。",
                        principal_email=email,
                        channels=channels,
                        auto_action_taken=action,
                    )
                    triggered.append(evt)

            # 3. Consecutive 401/403 Brute-Force Surge
            elif rule["metric_type"] == "auth_failure_burst" and invocation["status_code"] in (401, 403):
                with self.db.connect() as conn:
                    fails = conn.execute(
                        """
                        SELECT COUNT(*) AS cnt FROM request_ledger
                        WHERE principal_email = ? AND status_code IN (401, 403) AND timestamp >= ?
                        """,
                        (email, window_cutoff),
                    ).fetchone()["cnt"]
                if fails >= int(rule["threshold"]):
                    action = "logged_only"
                    if rule["auto_freeze"] and principal:
                        with self.db.connect() as conn:
                            conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (email,))
                        action = f"auto_froze_principal:{email}"
                    if rule["auto_rotate_keys"] and resource:
                        self.azure_engine.rotate_dual_keys_zero_downtime(resource["id"], trigger_source="guardrail_auth_burst")
                        action += "+emergency_key_rotation"
                    evt = self.dispatch_alert(
                        rule_name=rule["name"],
                        severity="critical",
                        title=f"越权/鉴权失败激增：{email} 在 {rule['window_minutes']} 分钟内连续失败 {fails} 次",
                        detail=f"源 IP {invocation['client_ip']} ({invocation['geo_location']}) 尝试访问 {invocation['deployment_name']}。",
                        principal_email=email,
                        channels=channels,
                        auto_action_taken=action,
                    )
                    triggered.append(evt)

        return triggered
