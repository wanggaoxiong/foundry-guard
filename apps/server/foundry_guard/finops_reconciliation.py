"""
FinOps Reconciliation: Foundry Guard ESTIMATED spend (request_ledger, price-table based) vs Azure Cost Management
ACTUAL billed cost, per Foundry resource (`microsoft.cognitiveservices/accounts`) and per UTC day.

Notes / honest caveats surfaced to the UI:
  - Cost Management data typically lags 24–48h (sometimes longer for some agreement types), so the most recent
    1–2 days will usually show `actual = null` or partial amounts.
  - `actual` is reported in the subscription's BILLING currency (e.g. CNY / EUR); we never convert it. Rows whose
    currency is not USD are flagged `currency_mismatch = true` and get `delta_pct = null`.
  - Azure actual includes ALL traffic to the resource (including calls that bypass Foundry Guard), while the estimate
    only covers traffic recorded in `request_ledger` (simulated/drill rows excluded, gateway bridge hops de-duplicated).
  - Requires the `Cost Management Reader` role (or Reader + billing read) for the managed identity / principal.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .database import Database

logger = logging.getLogger("foundry_guard.finops_reconciliation")

COST_MGMT_API_VERSION = "2023-11-01"
ARM_SCOPE = "https://management.azure.com"
LATENCY_NOTE = "Azure Cost Management 数据通常延迟 24–48 小时（部分协议类型更久），最近 1–2 天的实际账单可能为空或不完整。"
ROLE_HINT_403 = "需要为托管身份授予 Cost Management Reader"

HttpPost = Callable[[str, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]


def _default_http_post(url: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    import httpx

    resp = httpx.post(url, headers=headers, json=body, timeout=20.0)
    try:
        data = resp.json()
    except Exception:
        data = {"raw": resp.text[:300]}
    return resp.status_code, data if isinstance(data, dict) else {"raw": data}


def build_cost_query_body(date_from: str, date_to: str, include_usd: bool = True) -> dict[str, Any]:
    aggregation: dict[str, Any] = {"totalCost": {"name": "Cost", "function": "Sum"}}
    if include_usd:
        aggregation["totalCostUSD"] = {"name": "CostUSD", "function": "Sum"}
    return {
        "type": "ActualCost",
        "timeframe": "Custom",
        "timePeriod": {"from": f"{date_from}T00:00:00Z", "to": f"{date_to}T23:59:59Z"},
        "dataset": {
            "granularity": "Daily",
            "aggregation": aggregation,
            "grouping": [{"type": "Dimension", "name": "ResourceId"}],
            "filter": {
                "dimensions": {
                    "name": "ResourceType",
                    "operator": "In",
                    "values": ["microsoft.cognitiveservices/accounts"],
                }
            },
        },
    }


def _usage_date_to_iso(raw: Any) -> str:
    s = str(raw or "").strip()
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    return s


def parse_cost_management_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parses a Cost Management query result into [{date, resource_id, resource_name, cost, cost_usd, currency}]."""
    props = (payload or {}).get("properties") or {}
    cols = [str((c or {}).get("name") or "").lower() for c in (props.get("columns") or [])]

    def _idx(*names: str) -> int:
        for n in names:
            if n.lower() in cols:
                return cols.index(n.lower())
        return -1

    i_cost = _idx("Cost", "PreTaxCost", "totalCost")
    i_usd = _idx("CostUSD", "PreTaxCostUSD", "totalCostUSD")
    i_date = _idx("UsageDate", "BillingMonth", "Date")
    i_rid = _idx("ResourceId")
    i_cur = _idx("Currency", "BillingCurrency")
    out: list[dict[str, Any]] = []
    for row in props.get("rows") or []:
        if not isinstance(row, list):
            continue
        try:
            rid = str(row[i_rid]) if i_rid >= 0 else ""
            out.append(
                {
                    "date": _usage_date_to_iso(row[i_date]) if i_date >= 0 else "",
                    "resource_id": rid,
                    "resource_name": rid.rstrip("/").split("/")[-1] if rid else "",
                    "cost": float(row[i_cost] or 0.0) if i_cost >= 0 else 0.0,
                    "cost_usd": float(row[i_usd]) if i_usd >= 0 and row[i_usd] is not None else None,
                    "currency": str(row[i_cur] or "") if i_cur >= 0 else "",
                }
            )
        except (IndexError, TypeError, ValueError):
            continue
    return out


def _effective_subscriptions(db: Database) -> list[str]:
    allowed = db.get_effective_allowed_subscription_ids()
    with db.connect() as conn:
        known = [str(r["subscription_id"]) for r in conn.execute("SELECT DISTINCT subscription_id FROM foundry_resources").fetchall()]
    subs = sorted(allowed) if allowed is not None else sorted(set(known))
    return [s for s in subs if s and s.strip()]


def _ledger_estimates(db: Database, date_from: str, date_to: str) -> dict[tuple[str, str], float]:
    date_to_exclusive = (datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    from .ledger_and_topology import is_simulated_row
    from .pricing_and_telemetry import deduplicate_bridge_ledger_rows

    with db.connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, timestamp, principal_email, client_tool, status_code, resource_name, region,
                       deployment_name, model_name, prompt_preview, cost_usd
                FROM request_ledger
                WHERE timestamp >= ? AND timestamp < ?
                """,
                (date_from, date_to_exclusive),
            ).fetchall()
        ]
    rows = [r for r in rows if not is_simulated_row(r)]
    try:
        rows = deduplicate_bridge_ledger_rows(rows)
    except Exception as exc:  # defensive: never fail the reconciliation because of dedup heuristics
        logger.warning("bridge dedup failed in reconciliation: %s", exc)
    agg: dict[tuple[str, str], float] = {}
    for r in rows:
        day = str(r.get("timestamp") or "")[:10]
        res = str(r.get("resource_name") or "").strip().lower()
        if not day or not res:
            continue
        agg[(day, res)] = agg.get((day, res), 0.0) + float(r.get("cost_usd") or 0.0)
    return agg


def build_finops_reconciliation(
    db: Database,
    azure_ctl: Any,
    days: int = 30,
    *,
    http_post: HttpPost | None = None,
    today: datetime | None = None,
) -> dict[str, Any]:
    days = max(1, min(int(days or 30), 90))
    now = today or datetime.now(timezone.utc)
    date_to = now.strftime("%Y-%m-%d")
    date_from = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    post = http_post or _default_http_post

    with db.connect() as conn:
        res_rows = [dict(r) for r in conn.execute("SELECT name, subscription_id FROM foundry_resources").fetchall()]
    fg_names = {str(r["name"]).lower(): str(r["name"]) for r in res_rows}
    sub_by_res = {str(r["name"]).lower(): str(r["subscription_id"]) for r in res_rows}

    subs = _effective_subscriptions(db)
    errors: list[dict[str, Any]] = []
    actual: dict[tuple[str, str], dict[str, Any]] = {}
    subs_ok = 0

    for sub in subs:
        tok = None
        try:
            tok = azure_ctl.get_bearer_token(ARM_SCOPE, subscription_id=sub) if azure_ctl is not None else None
        except Exception as exc:
            errors.append({"subscription_id": sub, "status": 0, "message": f"获取 ARM 令牌失败: {exc.__class__.__name__}"})
            continue
        if not tok:
            errors.append({"subscription_id": sub, "status": 0, "message": "无法获取 ARM 令牌（演示模式、未登录或托管身份不可用）"})
            continue
        url = f"https://management.azure.com/subscriptions/{sub}/providers/Microsoft.CostManagement/query?api-version={COST_MGMT_API_VERSION}"
        headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
        include_usd = True
        pages = 0
        sub_failed = False
        next_url: str | None = url
        while next_url and pages < 10:
            body = build_cost_query_body(date_from, date_to, include_usd=include_usd)
            try:
                status, data = post(next_url, headers, body)
            except Exception as exc:
                errors.append({"subscription_id": sub, "status": 0, "message": f"Cost Management 请求失败: {exc.__class__.__name__}"})
                sub_failed = True
                break
            if status == 400 and include_usd and pages == 0:
                # Some agreement types reject CostUSD -> retry with billing-currency Cost only
                include_usd = False
                continue
            if status in (401, 403):
                errors.append({"subscription_id": sub, "status": status, "message": ROLE_HINT_403})
                sub_failed = True
                break
            if status == 429:
                errors.append({"subscription_id": sub, "status": status, "message": "Cost Management 限流 (429)，请稍后重试"})
                sub_failed = True
                break
            if status != 200:
                msg = str(((data or {}).get("error") or {}).get("message") or (data or {}).get("raw") or "")[:200]
                errors.append({"subscription_id": sub, "status": status, "message": f"Cost Management 返回 HTTP {status}: {msg}"})
                sub_failed = True
                break
            for item in parse_cost_management_rows(data):
                key = (item["date"], item["resource_name"].lower())
                cur = actual.setdefault(key, {"cost": 0.0, "cost_usd": None, "currency": item["currency"], "subscription_id": sub})
                cur["cost"] += item["cost"]
                if item["cost_usd"] is not None:
                    cur["cost_usd"] = (cur["cost_usd"] or 0.0) + item["cost_usd"]
                if item["currency"] and not cur["currency"]:
                    cur["currency"] = item["currency"]
            pages += 1
            next_url = str(((data or {}).get("properties") or {}).get("nextLink") or "") or None
        if not sub_failed:
            subs_ok += 1

    estimates = _ledger_estimates(db, date_from, date_to)
    keys = sorted(set(actual.keys()) | set(estimates.keys()), key=lambda k: (k[0], k[1]), reverse=True)
    out_rows: list[dict[str, Any]] = []
    tot_est = 0.0
    tot_actual_by_cur: dict[str, float] = {}
    tot_usd_comparable_actual = 0.0
    tot_usd_comparable_est = 0.0
    for day, res_l in keys:
        a = actual.get((day, res_l))
        est = round(estimates.get((day, res_l), 0.0), 6)
        currency = str((a or {}).get("currency") or "")
        a_val = round(float(a["cost"]), 6) if a else None
        mismatch = bool(a and currency and currency.upper() != "USD")
        delta = None
        if a is not None and not mismatch and a_val and a_val > 0:
            delta = round((est - a_val) / a_val * 100.0, 1)
        out_rows.append(
            {
                "date": day,
                "resource_name": fg_names.get(res_l, res_l),
                "subscription_id": str((a or {}).get("subscription_id") or sub_by_res.get(res_l, "")),
                "actual": a_val,
                "actual_currency": currency,
                "actual_usd_reported": round(float(a["cost_usd"]), 6) if a and a.get("cost_usd") is not None else None,
                "estimated_usd": est,
                "delta_pct": delta,
                "currency_mismatch": mismatch,
                "in_fg_inventory": res_l in fg_names,
            }
        )
        tot_est += est
        if a_val is not None:
            cur_key = currency.upper() or "UNKNOWN"
            tot_actual_by_cur[cur_key] = round(tot_actual_by_cur.get(cur_key, 0.0) + a_val, 6)
            if not mismatch:
                tot_usd_comparable_actual += a_val
                tot_usd_comparable_est += est

    tot_delta = (
        round((tot_usd_comparable_est - tot_usd_comparable_actual) / tot_usd_comparable_actual * 100.0, 1)
        if tot_usd_comparable_actual > 0
        else None
    )
    return {
        "available": subs_ok > 0,
        "days": days,
        "from": date_from,
        "to": date_to,
        "rows": out_rows[:2000],
        "totals": {
            "actual_by_currency": tot_actual_by_cur,
            "estimated_usd": round(tot_est, 4),
            "delta_pct": tot_delta,
        },
        "errors": errors,
        "latency_note": LATENCY_NOTE,
        "subscriptions_queried": len(subs),
        "notes": [
            "实际账单按订阅计费币种原样展示，不做汇率换算；非 USD 行不计算偏差。",
            "Azure 实际账单包含绕过 Foundry Guard 的直连调用；估算仅覆盖经 Foundry Guard 记录的请求（已排除演练数据、去重网关桥接）。",
        ],
    }
