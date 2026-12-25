from __future__ import annotations

import ipaddress
import json
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

import httpx

from .crypto_and_redaction import redact_sensitive_text, validate_safe_outbound_url
from .database import Database, utc_now_iso
from .security_and_azure import AzureFoundryControlEngine


def _ip_in_allowlist(ip_str: str, allowlist: list[str]) -> bool:
    if not allowlist:
        return False
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return ip_str in allowlist
    for entry in allowlist:
        clean = entry.strip()
        if not clean:
            continue
        try:
            if "/" in clean:
                if ip_obj in ipaddress.ip_network(clean, strict=False):
                    return True
            elif ip_obj == ipaddress.ip_address(clean):
                return True
        except ValueError:
            if ip_str == clean:
                return True
    return False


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
        # 5-Minute Alert Deduplication Cooldown keyed on (rule_name, severity, principal_email) so 100% critical escalations are NEVER swallowed by 80% warnings!
        if dedup_window_minutes > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(minutes=dedup_window_minutes)).replace(microsecond=0).isoformat()
            with self.db.connect() as conn:
                dup = conn.execute(
                    """
                    SELECT id, created_at FROM alert_events
                    WHERE rule_name = ? AND severity = ? AND COALESCE(principal_email, '') = COALESCE(?, '') AND created_at >= ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (rule_name, severity, principal_email, cutoff_iso),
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
        consent = self.db.get_setting("consent_policy")
        clean_detail = redact_sensitive_text(detail)
        teams_card = self.build_teams_adaptive_card(severity, title, clean_detail, principal_email, auto_action_taken)
        delivery_results: dict[str, str] = {}

        if "teams" in channels:
            webhook = notif_cfg.get("teams_webhook_url", "").strip()
            if webhook:
                try:
                    safe_wh = validate_safe_outbound_url(webhook, "Teams Webhook")
                    resp = httpx.post(safe_wh, json=teams_card, timeout=4.0)
                    delivery_results["teams"] = f"sent_http_{resp.status_code}"
                except Exception as exc:
                    delivery_results["teams"] = f"webhook_error:{exc.__class__.__name__}"
            else:
                delivery_results["teams"] = "adaptive_card_staged_local"

        if "sms" in channels:
            sms_hook = notif_cfg.get("sms_webhook_url", "").strip()
            sms_to = notif_cfg.get("sms_to", "+8613800138000")
            if not consent.get("l2_sms_paid_channel", False):
                delivery_results["sms"] = "gated_l2_sms_consent_disabled"
            elif sms_hook:
                sms_body = {"to": sms_to, "message": f"[FoundryGuard {severity.upper()}] {title} — {auto_action_taken}"}
                try:
                    safe_sms = validate_safe_outbound_url(sms_hook, "SMS Webhook")
                    resp = httpx.post(safe_sms, json=sms_body, timeout=4.0)
                    delivery_results["sms"] = f"sent_http_{resp.status_code}"
                    self.db.log_meta_cost(
                        feature_key="sms_security_alert",
                        provider="sms_webhook",
                        model_or_sku="enterprise_sms",
                        usage_qty=1,
                        unit_type="message",
                        estimated_cost_usd=0.01,
                    )
                except Exception as exc:
                    delivery_results["sms"] = f"sms_error:{exc.__class__.__name__}"
            else:
                delivery_results["sms"] = f"queued_for_{sms_to}"

        if "email" in channels:
            smtp_host = notif_cfg.get("smtp_host", "").strip()
            smtp_port = int(notif_cfg.get("smtp_port") or 587)
            smtp_user = notif_cfg.get("smtp_user", "").strip()
            smtp_pass = notif_cfg.get("smtp_password", "").strip()
            smtp_use_tls = bool(notif_cfg.get("smtp_use_tls", True))
            email_to = notif_cfg.get("email_to", "secops@contoso.com").strip()
            smtp_from = (notif_cfg.get("smtp_from") or smtp_user or "noreply@foundry-guard.local").strip()
            if smtp_host:
                try:
                    msg = EmailMessage()
                    msg["Subject"] = f"[Foundry Guard] {title}"
                    msg["From"] = smtp_from
                    msg["To"] = email_to
                    msg.set_content(f"{clean_detail}\n\nAuto-Mitigation: {auto_action_taken}")
                    if smtp_port == 465:
                        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=6) as smtp_ssl:
                            if smtp_user and smtp_pass:
                                smtp_ssl.login(smtp_user, smtp_pass)
                            smtp_ssl.send_message(msg)
                    else:
                        with smtplib.SMTP(smtp_host, smtp_port, timeout=6) as smtp:
                            if smtp_use_tls:
                                smtp.starttls()
                            if smtp_user and smtp_pass:
                                smtp.login(smtp_user, smtp_pass)
                            smtp.send_message(msg)
                    delivery_results["email"] = f"sent_to_{email_to}"
                except Exception as exc:
                    delivery_results["email"] = f"smtp_error:{exc.__class__.__name__}"
            else:
                delivery_results["email"] = f"staged_local_unconfigured_smtp:{email_to}"

        evt_id = f"alt-{secrets.token_hex(5)}"
        now_iso = utc_now_iso()
        actually_sent = [ch for ch, st in delivery_results.items() if str(st).startswith("sent_")]
        payload_preview = {
            "requested_channels": channels,
            "actually_sent_channels": actually_sent,
            "delivery_results": delivery_results,
            "teams_adaptive_card": teams_card,
        }

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO alert_events (
                    id, rule_name, severity, title, detail, principal_email,
                    channels_dispatched_json, auto_action_taken, payload_preview_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evt_id,
                    rule_name,
                    severity,
                    title,
                    clean_detail,
                    principal_email,
                    json.dumps(actually_sent),
                    auto_action_taken,
                    json.dumps(payload_preview, ensure_ascii=False),
                    now_iso,
                ),
            )
        for ch in (actually_sent or ["local_audit"]):
            self.db.log_ops_reach(channel=ch, template_key=rule_name, alert_id=evt_id)

        return {
            "id": evt_id,
            "rule_name": rule_name,
            "severity": severity,
            "title": title,
            "detail": detail,
            "principal_email": principal_email,
            "channels": actually_sent,
            "requested_channels": channels,
            "auto_action_taken": auto_action_taken,
            "delivery_results": delivery_results,
            "created_at": now_iso,
        }

    @staticmethod
    def summarize_delivery_badge(channels_dispatched: list[str], payload_preview: dict[str, Any]) -> dict[str, str]:
        """Builds an honest, human-readable delivery status badge from actual per-channel results."""
        results = payload_preview.get("delivery_results") or {}
        sent = [ch for ch, st in results.items() if str(st).startswith("sent_")]
        errors = [ch for ch, st in results.items() if "error" in str(st)]
        if sent:
            return {"state": "delivered", "label": f"已外发: {', '.join(sent)}"}
        if errors:
            return {"state": "error", "label": f"投递失败: {', '.join(errors)}"}
        # Legacy rows before v4.6 had no delivery_results or only staged_local
        return {"state": "local_only", "label": "仅本地审计 (未配外部通道)"}

    def apply_retention_sweep(self) -> dict[str, int]:
        """Enforces automatic archival & table-bound retention across alerts, rotations, and benchmark runs."""
        policy = self.db.get_setting("alert_retention_policy") or {}
        auto_on_ack = bool(policy.get("auto_archive_on_ack", True))
        stale_days = max(1, int(policy.get("auto_archive_stale_days") or 7))
        purge_days = max(7, int(policy.get("purge_archived_after_days") or 90))
        max_rotations = max(10, int(policy.get("max_rotation_logs_keep") or 50))
        max_benchmarks = max(5, int(policy.get("max_benchmark_runs_keep") or 30))

        now = datetime.now(timezone.utc)
        now_iso = now.replace(microsecond=0).isoformat()
        stale_cutoff = (now - timedelta(days=stale_days)).replace(microsecond=0).isoformat()
        purge_cutoff = (now - timedelta(days=purge_days)).replace(microsecond=0).isoformat()

        with self.db.connect() as conn:
            acked_archived = 0
            if auto_on_ack:
                acked_archived = conn.execute(
                    "UPDATE alert_events SET archived_at = COALESCE(NULLIF(acted_at, ''), ?) WHERE acted_at != '' AND COALESCE(archived_at, '') = ''",
                    (now_iso,),
                ).rowcount
            stale_archived = conn.execute(
                "UPDATE alert_events SET archived_at = ? WHERE COALESCE(archived_at, '') = '' AND created_at < ?",
                (now_iso, stale_cutoff),
            ).rowcount
            purged_alerts = conn.execute(
                "DELETE FROM alert_events WHERE COALESCE(archived_at, '') != '' AND archived_at < ?",
                (purge_cutoff,),
            ).rowcount
            trimmed_rotations = conn.execute(
                """
                DELETE FROM rotation_events
                WHERE id NOT IN (SELECT id FROM rotation_events ORDER BY created_at DESC LIMIT ?)
                """,
                (max_rotations,),
            ).rowcount
            trimmed_benchmarks = conn.execute(
                """
                DELETE FROM benchmark_runs
                WHERE id NOT IN (SELECT id FROM benchmark_runs ORDER BY created_at DESC LIMIT ?)
                """,
                (max_benchmarks,),
            ).rowcount
        return {
            "acked_archived": acked_archived,
            "stale_archived": stale_archived,
            "purged_alerts": purged_alerts,
            "trimmed_rotations": trimmed_rotations,
            "trimmed_benchmarks": trimmed_benchmarks,
        }

    def acknowledge_alert(
        self, alert_id: str, actor_email: str = "admin@local.foundry", archive: bool | None = None
    ) -> dict[str, Any]:
        now_iso = utc_now_iso()
        if archive is None:
            policy = self.db.get_setting("alert_retention_policy") or {}
            archive = bool(policy.get("auto_archive_on_ack", True))
        arch_ts = now_iso if archive else ""
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM alert_events WHERE id = ?", (alert_id,)).fetchone()
            if not row:
                raise KeyError(f"Alert {alert_id} not found")
            conn.execute(
                """
                UPDATE alert_events
                SET opened_at = COALESCE(NULLIF(opened_at, ''), ?),
                    acted_at = ?,
                    acknowledged_by = ?,
                    archived_at = ?
                WHERE id = ?
                """,
                (now_iso, now_iso, actor_email, arch_ts, alert_id),
            )
            conn.execute(
                "UPDATE telemetry_ops_reach SET opened_at = ?, acted_at = ? WHERE alert_id = ?",
                (now_iso, now_iso, alert_id),
            )
            return dict(conn.execute("SELECT * FROM alert_events WHERE id = ?", (alert_id,)).fetchone())

    def unarchive_alert(self, alert_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM alert_events WHERE id = ?", (alert_id,)).fetchone()
            if not row:
                raise KeyError(f"Alert {alert_id} not found")
            conn.execute("UPDATE alert_events SET archived_at = '', acted_at = '' WHERE id = ?", (alert_id,))
            return dict(conn.execute("SELECT * FROM alert_events WHERE id = ?", (alert_id,)).fetchone())

    def archive_all_active_alerts(self, actor_email: str = "admin@local.foundry") -> dict[str, int]:
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            cnt = conn.execute(
                """
                UPDATE alert_events
                SET opened_at = COALESCE(NULLIF(opened_at, ''), ?),
                    acted_at = COALESCE(NULLIF(acted_at, ''), ?),
                    acknowledged_by = COALESCE(NULLIF(acknowledged_by, ''), ?),
                    archived_at = ?
                WHERE COALESCE(archived_at, '') = ''
                """,
                (now_iso, now_iso, actor_email, now_iso),
            ).rowcount
        return {"archived_count": cnt}

    def purge_archived_alerts(self, older_than_days: int = 0) -> dict[str, int]:
        with self.db.connect() as conn:
            if older_than_days <= 0:
                cnt = conn.execute("DELETE FROM alert_events WHERE COALESCE(archived_at, '') != ''").rowcount
            else:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).replace(microsecond=0).isoformat()
                cnt = conn.execute(
                    "DELETE FROM alert_events WHERE COALESCE(archived_at, '') != '' AND archived_at <= ?",
                    (cutoff,),
                ).rowcount
        return {"purged_count": cnt}

    def evaluate_post_invocation(self, invocation: dict[str, Any]) -> list[dict[str, Any]]:
        """Runs active guardrail rules immediately after recording an invocation (Stage-aware + CIDR allowlist-aware)."""
        triggered: list[dict[str, Any]] = []
        email = invocation["principal_email"]
        now = datetime.now(timezone.utc)
        rollout_stage = self.db.get_setting("governance_stage").get("rollout_stage", "stage_2_guardrail")
        observe_only = rollout_stage == "stage_1_observe"

        with self.db.connect() as conn:
            rules = [dict(r) for r in conn.execute("SELECT * FROM alert_rules WHERE enabled = 1").fetchall()]
            principal = conn.execute("SELECT * FROM principals WHERE email = ?", (email,)).fetchone()
            resource = conn.execute("SELECT * FROM foundry_resources WHERE name = ?", (invocation["resource_name"],)).fetchone()

        allowed_ips = json.loads(principal["allowed_ips_json"]) if principal and principal["allowed_ips_json"] else []

        for rule in rules:
            channels = json.loads(rule["channels_json"])
            window_cutoff = (now - timedelta(minutes=int(rule["window_minutes"]))).replace(microsecond=0).isoformat()

            # 1. Multi-IP / Cross-Geo Token Theft Detection (ignores corporate NAT allowlisted IPs & internal gateway bridge hops)
            if rule["metric_type"] == "multi_ip_anomaly":
                if email.endswith("@gateway-bridge.local") or (principal and principal["role"] == "service-principal"):
                    continue
                # Client-asserted (unverified) gateway identities are spoofable free text -> never drive theft alerts/freezes
                if str(email).startswith("unverified:"):
                    continue
                if _ip_in_allowlist(invocation["client_ip"], allowed_ips):
                    continue
                with self.db.connect() as conn:
                    ip_rows = conn.execute(
                        "SELECT DISTINCT client_ip FROM request_ledger WHERE principal_email = ? AND timestamp >= ?",
                        (email, window_cutoff),
                    ).fetchall()
                non_allowlisted_ips = [r["client_ip"] for r in ip_rows if not _ip_in_allowlist(r["client_ip"], allowed_ips)]
                distinct_ips = len(non_allowlisted_ips)
                if distinct_ips >= int(rule["threshold"]):
                    action = "stage_1_observe_logged" if observe_only else "logged_only"
                    if not observe_only and rule["auto_freeze"] and principal:
                        with self.db.connect() as conn:
                            conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (email,))
                        action = f"auto_froze_principal:{email}"
                    if not observe_only and rule["auto_rotate_keys"] and resource:
                        try:
                            rot_res = self.azure_engine.rotate_dual_keys_zero_downtime(resource["id"], trigger_source="guardrail_multi_ip")
                            action += "+rotated_foundry_keys" if (rot_res or {}).get("slot_flipped") else "+rotation_attempted_slot_unchanged"
                        except ValueError:
                            # Another rotation is already running for this resource (per-resource lock).
                            action += "+rotation_skipped_in_progress"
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

            # 2. Natural UTC-Day Budget Cap Protection (decoupled from permanent security freeze — auto-resets at 00:00Z!)
            elif rule["metric_type"] == "daily_budget_pct" and principal:
                utc_today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
                next_utc_midnight = (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat()
                with self.db.connect() as conn:
                    spent = float(
                        conn.execute(
                            "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE principal_email = ? AND timestamp >= ?",
                            (email, utc_today_start),
                        ).fetchone()["s"]
                    )
                budget = max(0.01, float(principal["daily_budget_usd"]))
                pct = (spent / budget) * 100.0
                if pct >= float(rule["threshold"]):
                    action = "warning_notified"
                    if pct >= 100.0 and not observe_only and rule["auto_freeze"]:
                        with self.db.connect() as conn:
                            conn.execute(
                                "UPDATE principals SET budget_exceeded_until = ? WHERE email = ?",
                                (next_utc_midnight, email),
                            )
                        action = f"budget_capped_until_utc_midnight:{email}"
                    evt = self.dispatch_alert(
                        rule_name=rule["name"],
                        severity="critical" if pct >= 100.0 else "warning",
                        title=f"单日预算水位告警：{email} 已消耗 {pct:.1f}% (${spent:.4f} / ${budget:.2f})",
                        detail=f"触发模型：{invocation['region']}/{invocation['deployment_name']}（次日 UTC 00:00 自动恢复配额）。",
                        principal_email=email,
                        channels=channels,
                        auto_action_taken=action,
                    )
                    if not evt.get("deduplicated"):
                        triggered.append(evt)

            # 3. Consecutive 401 Brute-Force Surge (ignores benign 403 model_not_permitted IDE capability probes!)
            elif rule["metric_type"] == "auth_failure_burst" and invocation["status_code"] == 401:
                with self.db.connect() as conn:
                    fails = conn.execute(
                        """
                        SELECT COUNT(*) AS cnt FROM request_ledger
                        WHERE client_ip = ? AND status_code = 401 AND timestamp >= ?
                        """,
                        (invocation["client_ip"], window_cutoff),
                    ).fetchone()["cnt"]
                if fails >= int(rule["threshold"]):
                    action = "stage_1_observe_logged" if observe_only else "ip_auth_burst_alerted"
                    if not observe_only and rule["auto_freeze"] and principal:
                        with self.db.connect() as conn:
                            conn.execute("UPDATE principals SET status = 'frozen' WHERE email = ?", (email,))
                        action = f"auto_froze_principal:{email}"
                    evt = self.dispatch_alert(
                        rule_name=rule["name"],
                        severity="critical",
                        title=f"鉴权暴力探测激增：源 IP {invocation['client_ip']} 在 {rule['window_minutes']} 分钟内连续 401 失败 {fails} 次",
                        detail=f"目标模型 {invocation['deployment_name']}（{invocation['geo_location']}）。",
                        principal_email=email,
                        channels=channels,
                        auto_action_taken=action,
                    )
                    if not evt.get("deduplicated"):
                        triggered.append(evt)

        return triggered
