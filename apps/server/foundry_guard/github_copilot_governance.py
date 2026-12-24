from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .crypto_and_redaction import validate_safe_outbound_url
from .database import Database, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine
from .schemas import CopilotRemoteSyncRequest, GitHubCopilotConfigUpdate


PLAN_INCLUDED_PRU = {
    "free": 0,
    "basic": 0,
    "pro": 300,
    "individual": 300,
    "business": 300,
    "enterprise": 1000,
}

PLAN_SEAT_PRICE_USD = {
    "free": 0.0,
    "basic": 0.0,
    "pro": 10.0,
    "individual": 10.0,
    "business": 19.0,
    "enterprise": 39.0,
}

# Legacy premium-request (PRU) overage rate — only meaningful for legacy annual plans that have not moved to AI Credits.
OVERAGE_PRU_RATE_USD = 0.04

# GitHub AI Credits (token-based billing, effective 2026-06-01): 1 credit = $0.01; Business ($19) / Enterprise ($39)
# seats include equal-value credits pooled org-wide; overage is billed at per-model token rates.
AI_CREDIT_USD = 0.01
GITHUB_BILLING_API_VERSION = "2026-03-10"
BOUNDARY_EXPLANATION = (
    "Copilot 专账仅核算 GitHub Copilot 席位费 ($19/$39，含等值 AI Credits 共享池) 与超出共享池后按模型 token 价目产生的费用，"
    "不包含 Azure Foundry 模型 API 推理账单。席位额度快照来自非官方 copilot_internal 接口，仅供参考。"
)
LEGACY_PLAN_NOTE = "旧版年付合同仍可能按高级请求 (PRU) 计费；2026-06-01 起新计费按 AI Credits（1 credit = $0.01，按模型 token 价目）结算。"

logger = logging.getLogger("foundry_guard.github_copilot")

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,99}$")


def _norm_key(k: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _pick_num(d: dict[str, Any], *aliases: str) -> float:
    for a in aliases:
        if a in d and d[a] is not None:
            try:
                return float(d[a])
            except (TypeError, ValueError):
                continue
    return 0.0


def parse_ai_credit_usage(payload: Any) -> dict[str, Any]:
    """
    Defensive parser for GitHub billing `.../settings/billing/ai_credit/usage` responses.
    The exact JSON shape is NOT verified against live GitHub yet, so we accept: a top-level list, or a dict with
    `usageItems` / `usage_items` / `items`; item fields in camelCase or snake_case (product, sku, model, unitType,
    pricePerUnit, grossQuantity, grossAmount, discountAmount, netQuantity, netAmount, tokenInput, tokenOutput,
    tokenCacheRead, tokenCacheWrite). Returns {"ok", "items", "reason"}; never raises.
    """
    raw_items: Any = None
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        for key in ("usageItems", "usage_items", "items"):
            if isinstance(payload.get(key), list):
                raw_items = payload[key]
                break
    if raw_items is None:
        logger.warning("GitHub ai_credit usage payload shape mismatch: top-level type=%s keys=%s", type(payload).__name__, list(payload.keys())[:8] if isinstance(payload, dict) else [])
        return {"ok": False, "items": [], "reason": "GitHub 账单接口返回结构无法识别（未找到 usageItems）"}

    items: list[dict[str, Any]] = []
    skipped = 0
    for it in raw_items:
        if not isinstance(it, dict):
            skipped += 1
            continue
        d = {_norm_key(k): v for k, v in it.items()}
        items.append(
            {
                "product": str(d.get("product") or ""),
                "sku": str(d.get("sku") or ""),
                "model": str(d.get("model") or d.get("modelname") or ""),
                "unit_type": str(d.get("unittype") or ""),
                "price_per_unit": _pick_num(d, "priceperunit"),
                "gross_quantity": _pick_num(d, "grossquantity", "quantity"),
                "gross_amount": _pick_num(d, "grossamount"),
                "discount_amount": _pick_num(d, "discountamount"),
                "net_quantity": _pick_num(d, "netquantity"),
                "net_amount": _pick_num(d, "netamount"),
                "tokens": {
                    "input": int(_pick_num(d, "tokeninput", "inputtokens")),
                    "output": int(_pick_num(d, "tokenoutput", "outputtokens")),
                    "cache_read": int(_pick_num(d, "tokencacheread", "cachereadtokens")),
                    "cache_write": int(_pick_num(d, "tokencachewrite", "cachewritetokens")),
                },
            }
        )
    if raw_items and not items:
        logger.warning("GitHub ai_credit usage items were not objects (%d skipped)", skipped)
        return {"ok": False, "items": [], "reason": "GitHub 账单明细条目格式无法识别"}
    return {"ok": True, "items": items, "reason": ""}


def _foundry_model_key(model: str) -> str:
    return re.sub(r"\s+", "-", (model or "").strip().lower())


def build_dual_price_comparison(
    parsed: dict[str, Any],
    telemetry: Any,
    *,
    source: str = "github_billing_api",
    scope: dict[str, str] | None = None,
    period: dict[str, int] | None = None,
) -> dict[str, Any]:
    """
    Same-token dual price list: per model, GitHub ACTUAL net amount vs Foundry-equivalent ESTIMATE computed with
    `TelemetryEngine.calculate_cost` on the SAME 4D token counts. No PRU/credit conversions, no fallback numbers.
    """
    base: dict[str, Any] = {
        "available": False,
        "source": source,
        "scope": scope or {"type": "", "slug": ""},
        "period": period,
        "reason": "",
        "currency": "USD",
        "rows": [],
        "totals": {"github_net_usd": 0.0, "foundry_equivalent_usd": 0.0, "models_without_equivalent": 0},
        "legacy_note": LEGACY_PLAN_NOTE,
        "assumptions": "Foundry 等价按 GlobalStandard 标准档价目、假设单请求未超过长上下文阈值估算；GitHub 金额为账单 netAmount（已扣除席位内含额度）。",
    }
    if not parsed.get("ok"):
        base["reason"] = str(parsed.get("reason") or "GitHub 账单数据不可用")
        return base

    by_model: dict[str, dict[str, Any]] = {}
    for it in parsed.get("items") or []:
        tk = it.get("tokens") or {}
        tot = int(tk.get("input") or 0) + int(tk.get("output") or 0) + int(tk.get("cache_read") or 0) + int(tk.get("cache_write") or 0)
        if tot <= 0 or not it.get("model"):
            continue
        key = str(it["model"])
        cur = by_model.setdefault(
            key,
            {"model": key, "product": it.get("product") or "", "sku": it.get("sku") or "", "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "net": 0.0},
        )
        cur["input"] += int(tk.get("input") or 0)
        cur["output"] += int(tk.get("output") or 0)
        cur["cache_read"] += int(tk.get("cache_read") or 0)
        cur["cache_write"] += int(tk.get("cache_write") or 0)
        cur["net"] += float(it.get("net_amount") or 0.0)

    if not by_model:
        base["reason"] = "GitHub 账单未返回按模型的 token 明细（tokenInput/tokenOutput 为空），无法做同 token 对比"
        return base

    rows: list[dict[str, Any]] = []
    tot_gh = 0.0
    tot_fd = 0.0
    no_eq = 0
    for m in sorted(by_model.values(), key=lambda x: x["net"], reverse=True):
        fk = _foundry_model_key(m["model"])
        rate_src = ""
        fd_usd: float | None = None
        status = "no_equivalent"
        try:
            info = telemetry.get_model_rates_info(fk)
            rate_src = str(info.get("rate_source") or "")
            if rate_src and rate_src not in ("fallback_estimate", "fallback_unpriced"):
                cost = telemetry.calculate_cost(
                    fk,
                    {
                        "uncached_input_tokens": m["input"],
                        "cache_read_tokens": m["cache_read"],
                        "cache_write_tokens": m["cache_write"],
                        "output_tokens": m["output"],
                    },
                    # calls_count>1 with tiny avg/max prompt => standard (≤ long-context cliff) rates; see `assumptions`.
                    avg_prompt_per_call=1.0,
                    max_prompt_per_call=1.0,
                    calls_count=2,
                )
                fd_usd = round(float(cost["cost_usd"]), 4)
                status = "ok"
        except Exception as exc:
            logger.warning("Foundry equivalent pricing failed for %s: %s", fk, exc.__class__.__name__)
        if fd_usd is None:
            no_eq += 1
        else:
            tot_fd += fd_usd
        tot_gh += m["net"]
        rows.append(
            {
                "model": m["model"],
                "product": m["product"],
                "sku": m["sku"],
                "tokens": {
                    "input": m["input"],
                    "output": m["output"],
                    "cache_read": m["cache_read"],
                    "cache_write": m["cache_write"],
                    "total": m["input"] + m["output"] + m["cache_read"] + m["cache_write"],
                },
                "github_net_usd": round(m["net"], 4),
                "github_confidence": "actual",
                "foundry_equivalent_usd": fd_usd,
                "foundry_confidence": "estimate",
                "foundry_status": status,
                "foundry_rate_source": rate_src,
            }
        )
    base.update(
        {
            "available": True,
            "rows": rows,
            "totals": {"github_net_usd": round(tot_gh, 4), "foundry_equivalent_usd": round(tot_fd, 4), "models_without_equivalent": no_eq},
        }
    )
    return base


def _normalize_copilot_plan(raw_plan: str, sku: str = "", entitlement: int = 0) -> str:
    p = (raw_plan or "").strip().lower()
    s = (sku or "").strip().lower()
    if "enterprise" in p or "enterprise" in s or entitlement >= 1000:
        return "enterprise"
    if "business" in p or "business" in s:
        return "business"
    if p in ("pro", "individual") or "pro" in s or ("individual" in s and "free" not in s):
        return "pro"
    if p in ("free", "basic") or "free" in s or "no_copilot" in s or p in ("none", "unknown", ""):
        return "free"
    return p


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
        self._billing_cache: dict[str, tuple[float, tuple[int, Any, str]]] = {}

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
        if not req.gh_accounts_configured and prev.get("gh_accounts_configured"):
            merged["selected_gh_accounts"] = list(prev.get("selected_gh_accounts") or [])
            merged["gh_accounts_configured"] = True
        if merged["github_token"] in ("", "••••••••") and prev.get("github_token"):
            merged["github_token"] = prev["github_token"]
        elif merged["github_token"] and not str(merged["github_token"]).startswith("enc:v1:"):
            merged["github_token"] = self.db.encrypt_secret(str(merged["github_token"]).strip())
        merged["updated_at"] = utc_now_iso()
        self.db.set_setting("github_copilot_settings", merged)
        if (
            merged.get("auth_mode") != prev.get("auth_mode")
            or merged.get("github_token") != prev.get("github_token")
        ):
            self._probe_cache.clear()
        self._billing_cache.clear()
        self.db.log_business_event("github_copilot_config_updated", detail=f"{req.scope_type}:{req.org_or_enterprise or merged.get('preferred_gh_user') or 'local'}")
        return self.get_config()

    def _sync_signing_key(self) -> bytes:
        cfg = self.db.get_setting("copilot_sync_hmac_secret") or {}
        sec = str(cfg.get("secret") or "")
        if not sec:
            sec = secrets.token_hex(32)
            self.db.set_setting("copilot_sync_hmac_secret", {"secret": sec})
        return sec.encode("utf-8")

    @staticmethod
    def get_cross_os_pat_helper_commands() -> dict[str, str]:
        """
        Cross-OS Local Token Extractors (macOS / Linux / Windows PowerShell):
        Auto-discovers `gh auth` (preferring Enterprise / *_microsoft accounts) or IDE `github-copilot/apps.json`,
        and copies the token straight into the local clipboard without printing plaintext on screen!
        """
        posix_cmd = (
            "python3 -c '"
            "import json,os,pathlib,re,shutil,subprocess;"
            "tok,lg=\"\",\"\";"
            "gh=shutil.which(\"gh\");"
            "st=(subprocess.run([gh,\"auth\",\"status\"],capture_output=True,text=True).stdout+subprocess.run([gh,\"auth\",\"status\"],capture_output=True,text=True).stderr) if gh else \"\";"
            "accts=list(dict.fromkeys(re.findall(r\"account\\\\s+([A-Za-z0-9_.-]+)\",st)));"
            "pref=sorted(accts,key=lambda a:(0 if \"microsoft\" in a.lower() or \"emu\" in a.lower() else 1));"
            "for a in (pref or [\"\"]):"
            " r=subprocess.run([gh,\"auth\",\"token\",*([\"--user\",a] if a else [])],capture_output=True,text=True) if gh else None;"
            " if r and r.returncode==0 and r.stdout.strip(): tok,lg=r.stdout.strip(),(a or \"gh-cli\"); break\n"
            "if not tok:"
            " for fn in (\"apps.json\",\"hosts.json\"):"
            "  p=pathlib.Path.home()/\".config/github-copilot\"/fn;"
            "  if p.is_file():"
            "   for v in json.loads(p.read_text()).values():"
            "    if isinstance(v,dict) and v.get(\"oauth_token\"): tok,lg=v[\"oauth_token\"],v.get(\"user\",\"ide-copilot\"); break\n"
            "assert tok,\"No local gh CLI or GitHub Copilot login found (run: gh auth login)\";"
            "cb=next(([c] for c in (\"pbcopy\",\"wl-copy\") if shutil.which(c)),([\"xclip\",\"-selection\",\"clipboard\"] if shutil.which(\"xclip\") else None));"
            "subprocess.run(cb,input=tok,text=True,check=True) if cb else None;"
            "print(f\"✓ Copied Copilot token for [{lg}] ({tok[:6]}...{tok[-4:]}) to clipboard! Paste into Foundry Guard.\") if cb else print(tok)"
            "'"
        )
        win_ps1 = (
            "$t=''; $u=''; "
            "if (Get-Command gh -ErrorAction SilentlyContinue) { "
            "$st = (gh auth status 2>&1 | Out-String); "
            "$accts = [regex]::Matches($st, 'account\\s+([A-Za-z0-9_.-]+)') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique; "
            "$pick = ($accts | Sort-Object { if ($_ -match 'microsoft|emu') {0} else {1} } | Select-Object -First 1); "
            "if ($pick) { $t = (gh auth token --user $pick 2>$null).Trim(); $u = $pick } else { $t = (gh auth token 2>$null).Trim(); $u = 'gh-cli' } "
            "}; "
            "if (-not $t) { foreach ($f in 'apps.json','hosts.json') { "
            "$p = Join-Path $env:LOCALAPPDATA \"github-copilot\\$f\"; "
            "if (Test-Path $p) { $j = Get-Content $p -Raw | ConvertFrom-Json; foreach ($pr in $j.PSObject.Properties) { if ($pr.Value.oauth_token) { $t = $pr.Value.oauth_token; $u = $pr.Value.user; break } } } "
            "} }; "
            "if ($t) { Set-Clipboard -Value $t; Write-Host \"✓ Copied Copilot token for [$u] to Windows Clipboard! Press Ctrl+V in Foundry Guard.\" } "
            "else { Write-Error 'No local gh CLI or GitHub Copilot login found (run: gh auth login)' }"
        )
        return {
            "macos_linux_copy_pat_cmd": posix_cmd,
            "windows_ps1_copy_pat_cmd": win_ps1,
        }

    def mint_remote_sync_command(self, public_origin: str) -> dict[str, Any]:
        """Mints a 15-minute 1-time HMAC ticket so any remote Mac/Linux/Windows workstation can push its Copilot Token + aggregated 4D model stats in 1 command!"""
        clean_origin = public_origin.strip().rstrip("/")
        if not clean_origin:
            port = int(os.environ.get("FG_PORT", "8787"))
            clean_origin = f"http://127.0.0.1:{port}"
        else:
            host_only = clean_origin.split("://", 1)[-1].split(":", 1)[0].lower()
            if host_only not in ("127.0.0.1", "localhost", "testserver"):
                validate_safe_outbound_url(clean_origin, "Copilot 同步源站")

        exp_ts = int(time.time()) + 900
        nonce = secrets.token_hex(8)
        payload = f"{exp_ts}.{nonce}"
        sig = hmac.new(self._sync_signing_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        ticket = f"fghs_{payload}.{sig}"
        masked = f"fghs_{exp_ts}.••••{sig[-4:]}"
        exp_iso = datetime.fromtimestamp(exp_ts, tz=timezone.utc).replace(microsecond=0).isoformat()

        sh_url = f"{clean_origin}/api/v1/public/github-copilot-sync.sh?ticket={ticket}"
        ps_url = f"{clean_origin}/api/v1/public/github-copilot-sync.ps1?ticket={ticket}"
        return {
            "expires_at": exp_iso,
            "sync_command_macos_linux_once": f"curl -fsSL {shlex.quote(sh_url)} | bash",
            "sync_command_windows_ps1_once": f"irm '{ps_url}' | iex",
            "sync_command_masked": f"curl -fsSL '{clean_origin}/api/v1/public/github-copilot-sync.sh?ticket={masked}' | bash",
        }

    def _verify_sync_ticket(self, raw_ticket: str, consume: bool = False) -> None:
        tok = (raw_ticket or "").strip()
        m = re.fullmatch(r"fghs_(\d{9,12})\.([0-9a-f]{16})\.([0-9a-f]{32})", tok)
        if not m:
            raise PermissionError("Invalid Copilot sync ticket")
        exp_str, nonce, sig = m.groups()
        expected = hmac.new(self._sync_signing_key(), f"{exp_str}.{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected):
            raise PermissionError("Copilot sync ticket signature mismatch")
        now_s = int(time.time())
        if int(exp_str) <= now_s:
            raise PermissionError("Copilot sync ticket expired (15-minute window)")
        used_map = dict(self.db.get_setting("used_copilot_sync_tickets") or {})
        used_map = {k: v for k, v in used_map.items() if int(v or 0) > now_s}
        if nonce in used_map:
            raise PermissionError("Copilot sync ticket has already been used")
        if consume:
            used_map[nonce] = int(exp_str)
            self.db.set_setting("used_copilot_sync_tickets", used_map)

    def render_remote_sync_bash(self, ticket: str, public_origin: str) -> str:
        self._verify_sync_ticket(ticket, consume=False)
        post_url = f"{public_origin.strip().rstrip('/')}/api/v1/public/github-copilot-sync"
        return f"""#!/usr/bin/env bash
set -euo pipefail
echo "=== Foundry Guard · GitHub Copilot Cross-Host Zero-Plaintext Sync ==="
python3 - {shlex.quote(post_url)} {shlex.quote(ticket)} <<'PY'
import datetime, json, pathlib, re, shutil, sqlite3, subprocess, sys, urllib.request

post_url, ticket = sys.argv[1], sys.argv[2]
tok, lg = "", ""
gh = shutil.which("gh")
if gh:
    st_p = subprocess.run([gh, "auth", "status"], capture_output=True, text=True)
    accts = list(dict.fromkeys(re.findall(r"account\\s+([A-Za-z0-9_.-]+)", (st_p.stdout or "") + (st_p.stderr or ""))))
    pref = sorted(accts, key=lambda a: (0 if ("microsoft" in a.lower() or "emu" in a.lower()) else 1))
    for a in (pref or [""]):
        rp = subprocess.run([gh, "auth", "token", *(["--user", a] if a else [])], capture_output=True, text=True)
        if rp.returncode == 0 and rp.stdout.strip():
            tok, lg = rp.stdout.strip(), (a or "gh-cli")
            break
if not tok:
    for fn in ("apps.json", "hosts.json"):
        p = pathlib.Path.home() / ".config" / "github-copilot" / fn
        if p.is_file():
            for v in json.loads(p.read_text(encoding="utf-8", errors="ignore")).values():
                if isinstance(v, dict) and v.get("oauth_token"):
                    tok, lg = str(v["oauth_token"]).strip(), str(v.get("user") or "ide-copilot")
                    break
if not tok:
    print("[error] No local GitHub CLI or Copilot token found. Run 'gh auth login' first.", file=sys.stderr)
    sys.exit(1)

rows_out = []
cycle_lbl = ""
db_p = pathlib.Path.home() / ".copilot" / "session-store.db"
if db_p.is_file():
    try:
        m_start = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-01")
        conn = sqlite3.connect(f"file:{{db_p}}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_usage_events'").fetchone():
            q = \"\"\"
                SELECT COALESCE(NULLIF(copilot_usage_model,''), model) AS mdl,
                       COALESCE(reasoning_effort,'') AS effort,
                       COUNT(*) AS calls,
                       SUM(COALESCE(input_tokens,0)) AS raw_in,
                       SUM(COALESCE(cache_read_tokens,0)) AS cr_tok,
                       SUM(COALESCE(cache_write_tokens,0)) AS cw_tok,
                       SUM(COALESCE(output_tokens,0)) AS out_tok,
                       SUM(COALESCE(request_multiplier,1.0)) AS pru_sum,
                       SUM(COALESCE(total_nano_aiu,0))/1e9 AS aiu_sum,
                       AVG(CASE WHEN time_to_first_token_ms>0 THEN time_to_first_token_ms END) AS avg_ttft
                FROM assistant_usage_events
                WHERE substr(COALESCE(created_at,''),1,10) >= ?
                GROUP BY mdl, effort
            \"\"\"
            rows_out = [dict(r) for r in conn.execute(q, (m_start,)).fetchall()]
            cycle_lbl = f"{{m_start}} 至今 (远程开发机脱敏汇总)"
        conn.close()
    except Exception:
        pass

body = json.dumps({{"ticket": ticket, "github_token": tok, "local_usage_rows": rows_out, "cycle_label": cycle_lbl}}).encode("utf-8")
req = urllib.request.Request(post_url, data=body, headers={{"Content-Type": "application/json", "User-Agent": "FoundryGuard-CopilotSync/6.5"}}, method="POST")
resp = json.loads(urllib.request.urlopen(req, timeout=10).read().decode("utf-8"))
print(f"✓ Synced GitHub Copilot account [{{resp.get('login', lg)}}] (plan={{resp.get('plan')}}, models_synced={{resp.get('models_synced', 0)}}) -> Foundry Guard!")
PY
"""

    def render_remote_sync_ps1(self, ticket: str, public_origin: str) -> str:
        self._verify_sync_ticket(ticket, consume=False)
        post_url = f"{public_origin.strip().rstrip('/')}/api/v1/public/github-copilot-sync"
        return (
            "$ErrorActionPreference = 'Stop'\n"
            "$t = ''; if (Get-Command gh -ErrorAction SilentlyContinue) { "
            "$st = (gh auth status 2>&1 | Out-String); "
            "$accts = [regex]::Matches($st, 'account\\s+([A-Za-z0-9_.-]+)') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique; "
            "$pick = ($accts | Sort-Object { if ($_ -match 'microsoft|emu') {0} else {1} } | Select-Object -First 1); "
            "if ($pick) { $t = (gh auth token --user $pick 2>$null).Trim() } else { $t = (gh auth token 2>$null).Trim() } }\n"
            "if (-not $t) { foreach ($f in 'apps.json','hosts.json') { $p = Join-Path $env:LOCALAPPDATA \"github-copilot\\$f\"; if (Test-Path $p) { $j = Get-Content $p -Raw | ConvertFrom-Json; foreach ($pr in $j.PSObject.Properties) { if ($pr.Value.oauth_token) { $t = $pr.Value.oauth_token; break } } } } }\n"
            "if (-not $t) { throw 'No local gh CLI or GitHub Copilot login found.' }\n"
            f"$res = Invoke-RestMethod -Method Post -Uri '{post_url}' -ContentType 'application/json' -Body (@{{ticket='{ticket}';github_token=$t;local_usage_rows=@()}} | ConvertTo-Json)\n"
            "Write-Host \"✓ Synced GitHub Copilot account [$($res.login)] ($($res.plan)) -> Foundry Guard!\"\n"
        )

    def ingest_remote_sync(self, req: CopilotRemoteSyncRequest) -> dict[str, Any]:
        self._verify_sync_ticket(req.ticket, consume=True)
        raw_tok = req.github_token.strip()
        pq = self._probe_copilot_user_quota(raw_tok, "remote_sync_probe", force=True)
        if not pq:
            raise ValueError("提供的 GitHub Token 无法通过 GitHub API 验证，请确认登录态有效")

        login = str(pq["login"])
        prev = dict(self.db.get_setting("github_copilot_settings") or {})
        prev["auth_mode"] = "pat_token"
        prev["github_token"] = self.db.encrypt_secret(raw_tok)
        prev["preferred_gh_user"] = login
        prev["selected_gh_accounts"] = [login]
        prev["gh_accounts_configured"] = True
        if pq.get("organizations") and not prev.get("org_or_enterprise"):
            prev["org_or_enterprise"] = str(pq["organizations"][0])
        prev["updated_at"] = utc_now_iso()
        self.db.set_setting("github_copilot_settings", prev)
        self._probe_cache.clear()

        models_synced = 0
        if req.local_usage_rows:
            cleaned_rows: list[dict[str, Any]] = []
            for r in req.local_usage_rows[:40]:
                if not isinstance(r, dict):
                    continue
                cleaned_rows.append(
                    {
                        "mdl": str(r.get("mdl") or "unknown")[:64],
                        "effort": str(r.get("effort") or "")[:24],
                        "calls": max(0, int(r.get("calls") or 0)),
                        "raw_in": max(0, int(r.get("raw_in") or 0)),
                        "cr_tok": max(0, int(r.get("cr_tok") or 0)),
                        "cw_tok": max(0, int(r.get("cw_tok") or 0)),
                        "out_tok": max(0, int(r.get("out_tok") or 0)),
                        "pru_sum": max(0.0, float(r.get("pru_sum") or 0.0)),
                        "aiu_sum": max(0.0, float(r.get("aiu_sum") or 0.0)),
                        "avg_ttft": max(0.0, float(r.get("avg_ttft") or 0.0)),
                    }
                )
            formatted_u = self._format_usage_rows(
                cleaned_rows,
                req.cycle_label or "远程开发机脱敏汇总",
            )
            remote_map = dict(self.db.get_setting("github_copilot_remote_usage") or {})
            remote_map[login] = formatted_u
            self.db.set_setting("github_copilot_remote_usage", remote_map)
            models_synced = len(formatted_u.get("by_model") or [])

        self.db.log_business_event("github_copilot_remote_synced", entity_id=login, detail=f"plan={pq['copilot_plan']},models={models_synced}")
        return {
            "status": "synced",
            "login": login,
            "plan": pq["copilot_plan"],
            "entitlement": pq["entitlement"],
            "credits_used": pq["credits_used"],
            "models_synced": models_synced,
        }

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
                            "copilot_plan": "free",
                            "raw_copilot_plan": "none",
                            "access_type_sku": "no_copilot_seat",
                            "organizations": [],
                            "seat_price_usd": 0.0,
                            "included_pru_standard": 0,
                            "counts_toward_org_acr": False,
                            "governance_channel": "个人免费席位 · 不计入企业 Azure ACR",
                            "token_based_billing": False,
                            "quota_reset_date": "",
                            "entitlement": 0,
                            "credits_used": 0,
                            "remaining": 0,
                            "used_pct": 0.0,
                            "remaining_pct": 0.0,
                            "unlimited_chat": False,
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
                raw_plan_str = str(d.get("copilot_plan") or "unknown")
                sku_str = str(d.get("access_type_sku") or "")
                norm_plan = _normalize_copilot_plan(raw_plan_str, sku_str, entitlement)
                orgs_list = list(d.get("organization_login_list") or [])
                is_org_acr = norm_plan in ("enterprise", "business") or bool(orgs_list)
                parsed = {
                    "login": str(d.get("login") or cache_key),
                    "copilot_plan": norm_plan,
                    "raw_copilot_plan": raw_plan_str,
                    "access_type_sku": sku_str,
                    "organizations": orgs_list,
                    "seat_price_usd": PLAN_SEAT_PRICE_USD.get(norm_plan, 0.0),
                    "included_pru_standard": PLAN_INCLUDED_PRU.get(norm_plan, 0),
                    "counts_toward_org_acr": is_org_acr,
                    "governance_channel": (
                        f"组织席位 ({', '.join(orgs_list[:2])}) · 计入企业账单/ACR"
                        if orgs_list
                        else ("企业/商业席位 · 计入组织 ACR" if is_org_acr else "个人独立席位 · 不计入企业 Azure ACR")
                    ),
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

    def _format_usage_rows(self, rows: list[Any], cycle_label: str, attribution_note: str = "") -> dict[str, Any]:
        tel = TelemetryEngine(self.db)
        by_model_map: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            calls = int(r["calls"] or 0)
            if calls <= 0:
                continue
            raw_in = int(r["raw_in"] or 0)
            cr = int(r["cr_tok"] or 0)
            cw = int(r["cw_tok"] or 0)
            u_in = max(0, raw_in - cr - cw) if raw_in >= (cr + cw) else raw_in
            out_t = int(r["out_tok"] or 0)
            pru = float(r["pru_sum"] or calls)
            aiu = float(r["aiu_sum"] or 0.0)
            mdl_name = str(r["mdl"] or "unknown")
            eff_name = str(r["effort"] or "std")
            ttft_val = float(r["avg_ttft"] or 0.0)
            key = (mdl_name, eff_name)
            cur = by_model_map.get(key)
            if cur is None:
                by_model_map[key] = {
                    "model": mdl_name,
                    "reasoning_effort": eff_name,
                    "calls": calls,
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr,
                    "cache_write_tokens": cw,
                    "output_tokens": out_t,
                    "ai_credits": aiu,
                    "classic_pru": pru,
                    "_ttft_weighted": ttft_val * calls,
                }
            else:
                cur["calls"] += calls
                cur["uncached_input_tokens"] += u_in
                cur["cache_read_tokens"] += cr
                cur["cache_write_tokens"] += cw
                cur["output_tokens"] += out_t
                cur["ai_credits"] += aiu
                cur["classic_pru"] += pru
                cur["_ttft_weighted"] += ttft_val * calls

        by_model: list[dict[str, Any]] = []
        tot_calls = 0
        tot_u_in = 0
        tot_cr = 0
        tot_cw = 0
        tot_out = 0
        tot_pru = 0.0
        tot_aiu = 0.0
        tot_eq_foundry_usd = 0.0

        sorted_items = sorted(by_model_map.values(), key=lambda x: (x["ai_credits"], x["calls"]), reverse=True)
        for item in sorted_items:
            calls = int(item["calls"])
            u_in = int(item["uncached_input_tokens"])
            cr = int(item["cache_read_tokens"])
            cw = int(item["cache_write_tokens"])
            out_t = int(item["output_tokens"])
            pru = round(float(item["classic_pru"]), 2)
            aiu = round(float(item["ai_credits"]), 2)
            mdl_name = str(item["model"])
            prompt_tot = u_in + cr + cw
            eq_cost = tel.calculate_cost(
                mdl_name,
                {
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr,
                    "cache_write_tokens": cw,
                    "output_tokens": out_t,
                },
                avg_prompt_per_call=prompt_tot / max(1, calls),
            )
            by_model.append(
                {
                    "model": mdl_name,
                    "reasoning_effort": str(item["reasoning_effort"]),
                    "calls": calls,
                    "uncached_input_tokens": u_in,
                    "cache_read_tokens": cr,
                    "cache_write_tokens": cw,
                    "output_tokens": out_t,
                    "cache_hit_pct": round((cr / max(1, prompt_tot)) * 100.0, 1) if prompt_tot > 0 else 0.0,
                    "ai_credits": aiu,
                    "classic_pru": pru,
                    "avg_ttft_ms": int(round(float(item["_ttft_weighted"]) / max(1, calls))),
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
            "attribution_note": attribution_note,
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

    def _read_local_copilot_usage(
        self,
        store_override: Path | None = None,
        probed_quotas: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """
        Strictly read-only (`mode=ro`) numeric aggregation over `~/.copilot/session-store.db` -> `assistant_usage_events`
        (optionally joined with `sessions.repository` owner metadata — NEVER reading `turns` or prompt/response text).
        Returns `(all_usage, per_account_usage_map)`.
        """
        empty_u = {"available": False, "cycle_label": "", "attribution_note": "", "totals": {}, "by_model": []}
        db_file = store_override or self.session_store_path
        if db_file is None:
            if os.environ.get("IGNORE_RUNTIME_SETTINGS") == "1":
                return empty_u, {}
            db_file = Path.home() / ".copilot" / "session-store.db"

        if not db_file.exists():
            return empty_u, {}

        now = datetime.now(timezone.utc)
        month_start_iso = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%d")

        try:
            conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_usage_events'"
                ).fetchone()
                if not has_tbl:
                    return empty_u, {}
                has_sessions_tbl = bool(
                    conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone()
                )
                repo_expr = (
                    "LOWER(CASE WHEN INSTR(COALESCE(s.repository, ''), '/') > 0 "
                    "THEN SUBSTR(s.repository, 1, INSTR(s.repository, '/') - 1) ELSE COALESCE(s.repository, '') END)"
                    if has_sessions_tbl
                    else "''"
                )
                join_clause = "LEFT JOIN sessions s ON a.session_id = s.id" if has_sessions_tbl else ""

                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT
                            {repo_expr} AS repo_owner,
                            CASE WHEN COALESCE(a.total_nano_aiu, 0) > 0 THEN 1 ELSE 0 END AS has_aiu,
                            COALESCE(NULLIF(a.copilot_usage_model, ''), a.model) AS mdl,
                            COALESCE(a.reasoning_effort, '') AS effort,
                            COUNT(*) AS calls,
                            SUM(COALESCE(a.input_tokens, 0)) AS raw_in,
                            SUM(COALESCE(a.cache_read_tokens, 0)) AS cr_tok,
                            SUM(COALESCE(a.cache_write_tokens, 0)) AS cw_tok,
                            SUM(COALESCE(a.output_tokens, 0)) AS out_tok,
                            SUM(COALESCE(a.reasoning_tokens, 0)) AS reas_tok,
                            SUM(COALESCE(a.request_multiplier, 1.0)) AS pru_sum,
                            SUM(COALESCE(a.total_nano_aiu, 0)) / 1e9 AS aiu_sum,
                            AVG(CASE WHEN a.time_to_first_token_ms > 0 THEN a.time_to_first_token_ms END) AS avg_ttft
                        FROM assistant_usage_events a
                        {join_clause}
                        WHERE substr(COALESCE(a.created_at, ''), 1, 10) >= ?
                        GROUP BY repo_owner, has_aiu, mdl, effort
                        ORDER BY aiu_sum DESC, calls DESC
                        """,
                        (month_start_iso,),
                    ).fetchall()
                ]
                cycle_label = f"{month_start_iso} 至今 (当月计费周期)"
                if not rows:
                    rows = [
                        dict(r)
                        for r in conn.execute(
                            f"""
                            SELECT
                                {repo_expr} AS repo_owner,
                                CASE WHEN COALESCE(a.total_nano_aiu, 0) > 0 THEN 1 ELSE 0 END AS has_aiu,
                                COALESCE(NULLIF(a.copilot_usage_model, ''), a.model) AS mdl,
                                COALESCE(a.reasoning_effort, '') AS effort,
                                COUNT(*) AS calls,
                                SUM(COALESCE(a.input_tokens, 0)) AS raw_in,
                                SUM(COALESCE(a.cache_read_tokens, 0)) AS cr_tok,
                                SUM(COALESCE(a.cache_write_tokens, 0)) AS cw_tok,
                                SUM(COALESCE(a.output_tokens, 0)) AS out_tok,
                                SUM(COALESCE(a.reasoning_tokens, 0)) AS reas_tok,
                                SUM(COALESCE(a.request_multiplier, 1.0)) AS pru_sum,
                                SUM(COALESCE(a.total_nano_aiu, 0)) / 1e9 AS aiu_sum,
                                AVG(CASE WHEN a.time_to_first_token_ms > 0 THEN a.time_to_first_token_ms END) AS avg_ttft
                            FROM assistant_usage_events a
                            {join_clause}
                            GROUP BY repo_owner, has_aiu, mdl, effort
                            ORDER BY aiu_sum DESC, calls DESC
                            """
                        ).fetchall()
                    ]
                    cycle_label = "本机历史累计"
            finally:
                conn.close()
        except Exception:
            return empty_u, {}

        all_usage = self._format_usage_rows(rows, cycle_label)
        quotas = probed_quotas or []
        if not quotas:
            return all_usage, {}

        active_paid = [
            q
            for q in quotas
            if q.get("copilot_plan") in ("enterprise", "business", "pro")
            or bool(q.get("token_based_billing"))
            or int(q.get("credits_used") or 0) > 0
        ]
        primary_acct = max(
            active_paid or quotas,
            key=lambda q: (
                1 if q.get("copilot_plan") in ("enterprise", "business") else 0,
                int(q.get("credits_used") or 0),
                int(q.get("entitlement") or 0),
            ),
        )
        primary_login = str(primary_acct["login"])

        bucket_rows: dict[str, list[dict[str, Any]]] = {str(q["login"]): [] for q in quotas}
        for r in rows:
            r_owner = str(r.get("repo_owner") or "").lower()
            has_aiu = int(r.get("has_aiu") or 0) == 1
            assigned_login = ""
            # Match repo_owner against active accounts that actually have Copilot usage/entitlement
            for q in quotas:
                lg = str(q["login"])
                q_is_zero_free = q.get("copilot_plan") == "free" and int(q.get("credits_used") or 0) == 0 and len(active_paid) > 0
                if q_is_zero_free and (has_aiu or primary_login != lg):
                    continue
                q_owners = {lg.lower(), *(str(o).lower() for o in (q.get("organizations") or []))}
                if r_owner and r_owner in q_owners:
                    assigned_login = lg
                    break
            if not assigned_login:
                assigned_login = primary_login
            bucket_rows.setdefault(assigned_login, []).append(r)

        per_account: dict[str, dict[str, Any]] = {}
        for q in quotas:
            lg = str(q["login"])
            lg_rows = bucket_rows.get(lg) or []
            note = ""
            if not lg_rows and q.get("copilot_plan") == "free" and int(q.get("credits_used") or 0) == 0 and primary_login != lg:
                note = f"该个人 Free 席位当月无付费 AI Credits 调用（本机 Copilot 客户端当前以 {primary_login} 授权运行）。"
            per_account[lg] = self._format_usage_rows(lg_rows, cycle_label, attribution_note=note)
        return all_usage, per_account

    @staticmethod
    def _build_commercial_shadow_eval(
        personal_quota: dict[str, Any] | None,
        local_usage: dict[str, Any],
    ) -> dict[str, Any]:
        """
        DEPRECATED (v6.5.1): the old "external commercial customer" shadow estimate relied on invented conversions
        (credits/10 -> PRU, PRU x $0.065 -> Foundry, $0.04/PRU overage). Under GitHub AI Credits (2026-06-01) the
        honest comparison is the same-token dual price list (`dual_price_comparison`), built from the official GitHub
        billing usage API. This stub is kept only so existing API consumers don't break; it carries NO numbers.
        """
        return {
            "available": False,
            "deprecated": True,
            "reason": "已下线：旧版 PRU 折算口径不再适用 AI Credits 计费，请查看「同 token 双价目对比」(dual_price_comparison)。",
        }

    def _resolve_gh_token_and_login(
        self,
        cfg: dict[str, Any],
        force_refresh: bool = False,
    ) -> tuple[str, str, list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]], list[str]]:
        """Discovers all local `gh` accounts + probes `/copilot_internal/user`, auto-preferring Enterprise/EMEU accounts!"""
        saved_checked = [str(x).strip() for x in (cfg.get("selected_gh_accounts") or []) if str(x).strip()]
        has_cfg_checked = bool(cfg.get("gh_accounts_configured"))

        if cfg.get("auth_mode") == "pat_token" and cfg.get("github_token"):
            tok = self.db.decrypt_secret(str(cfg["github_token"]).strip())
            pq = self._probe_copilot_user_quota(tok, "configured_pat", force=force_refresh)
            if not pq:
                return "", "configured_pat", [], None, [], []
            checked_list = [pq["login"]] if (not has_cfg_checked or pq["login"] in saved_checked) else []
            acct_list = [
                {
                    "login": pq["login"],
                    "copilot_plan": pq["copilot_plan"],
                    "organizations": pq["organizations"],
                    "seat_price_usd": pq.get("seat_price_usd", 0.0),
                    "counts_toward_org_acr": pq.get("counts_toward_org_acr", False),
                    "governance_channel": pq.get("governance_channel", ""),
                    "entitlement": pq["entitlement"],
                    "credits_used": pq["credits_used"],
                    "used_pct": pq["used_pct"],
                    "selected": True,
                    "checked": pq["login"] in checked_list,
                }
            ]
            return tok, "configured_pat", acct_list, pq, [pq], checked_list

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
            return "", "none", [], None, [], []

        all_quotas = [pq for _lg, _tk, pq in probed_accounts]
        all_login_names = [str(pq["login"]) for pq in all_quotas]
        if has_cfg_checked:
            checked_logins = [lg for lg in saved_checked if lg in all_login_names]
        else:
            # Default scope: auto-check organization/paid ACR accounts (Enterprise/Business) first so personal Free seats don't clutter enterprise ACR!
            org_paid = [str(pq["login"]) for pq in all_quotas if pq.get("counts_toward_org_acr")]
            checked_logins = org_paid if org_paid else list(all_login_names)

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
                "seat_price_usd": pq.get("seat_price_usd", 0.0),
                "counts_toward_org_acr": pq.get("counts_toward_org_acr", False),
                "governance_channel": pq.get("governance_channel", ""),
                "entitlement": pq["entitlement"],
                "credits_used": pq["credits_used"],
                "used_pct": pq["used_pct"],
                "selected": pq["login"] == selected_login,
                "checked": pq["login"] in checked_logins,
            }
            for _lg, _tk, pq in probed_accounts
        ]
        return chosen[1], "host_gh_cli", discovered_cards, chosen[2], all_quotas, checked_logins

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

    @staticmethod
    def _resolve_billing_scope(cfg: dict[str, Any]) -> tuple[str, str]:
        ent = str(cfg.get("billing_enterprise") or "").strip()
        org = str(cfg.get("billing_org") or "").strip()
        if ent:
            return "enterprise", ent
        if org:
            return "org", org
        slug = str(cfg.get("org_or_enterprise") or "").strip()
        if slug:
            return ("enterprise" if str(cfg.get("scope_type") or "org") == "enterprise" else "org"), slug
        return "", ""

    def fetch_ai_credit_usage(self, token: str, scope_type: str, slug: str, year: int, month: int) -> tuple[int, Any, str]:
        """GET GitHub billing AI Credits usage (`X-GitHub-Api-Version: 2026-03-10`). Returns (status, payload, reason)."""
        if not token:
            return 0, None, "未找到可用的 GitHub 令牌（本机 gh auth login 或在配置中填写 PAT）"
        if not _SLUG_RE.match(slug or ""):
            return 0, None, "组织 / 企业标识格式不合法"
        path = {"org": f"organizations/{slug}", "enterprise": f"enterprises/{slug}", "user": f"users/{slug}"}.get(scope_type)
        if not path:
            return 0, None, "未知的账单范围类型"
        cache_key = f"{scope_type}:{slug}:{year}-{month}:{hashlib.sha256(token.encode('utf-8')).hexdigest()[:12]}"
        now_m = time.monotonic()
        cached = self._billing_cache.get(cache_key)
        if cached and now_m - cached[0] < 600.0:
            return cached[1]
        url = f"https://api.github.com/{path}/settings/billing/ai_credit/usage"
        try:
            with httpx.Client(timeout=8.0) as http:
                r = http.get(
                    url,
                    params={"year": year, "month": month},
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": GITHUB_BILLING_API_VERSION,
                        "User-Agent": "FoundryGuard-Copilot-Billing/1.0",
                    },
                )
        except Exception as exc:
            return 0, None, f"GitHub 账单接口网络受限 ({exc.__class__.__name__})"
        if r.status_code == 200:
            try:
                result: tuple[int, Any, str] = (200, r.json(), "")
            except Exception:
                return 200, None, "GitHub 账单接口返回非 JSON 内容"
        elif r.status_code in (401, 403):
            result = (r.status_code, None, f"令牌无账单读取权限 (HTTP {r.status_code})：需组织/企业 Owner 或 Billing manager 的令牌")
        elif r.status_code == 404:
            result = (404, None, "未找到该组织/企业的 AI Credits 账单（检查 billing_org / billing_enterprise，或该账户尚未迁移到 AI Credits 计费）")
        else:
            result = (r.status_code, None, f"GitHub 账单接口返回 HTTP {r.status_code}")
        self._billing_cache[cache_key] = (now_m, result)
        return result

    def get_dual_price_comparison(self, cfg: dict[str, Any], gh_token: str) -> dict[str, Any]:
        tel = TelemetryEngine(self.db)
        scope_type, slug = self._resolve_billing_scope(cfg)
        now = datetime.now(timezone.utc)
        period = {"year": now.year, "month": now.month}
        scope = {"type": scope_type, "slug": slug}
        if not slug:
            return build_dual_price_comparison(
                {"ok": False, "reason": "未配置组织账单：请填写 billing_org 或 billing_enterprise（需账单读取权限）"},
                tel,
                source="none",
                scope=scope,
                period=None,
            )
        status, payload, reason = self.fetch_ai_credit_usage(gh_token, scope_type, slug, now.year, now.month)
        if status != 200 or payload is None:
            return build_dual_price_comparison({"ok": False, "reason": reason}, tel, scope=scope, period=period)
        return build_dual_price_comparison(parse_ai_credit_usage(payload), tel, scope=scope, period=period)

    @classmethod
    def _aggregate_account_views(
        cls,
        account_views: dict[str, dict[str, Any]],
        checked_logins: list[str],
    ) -> dict[str, Any]:
        selected_views = [account_views[lg] for lg in checked_logins if lg in account_views]
        if not selected_views:
            empty_q = {
                "login": "未勾选账号",
                "copilot_plan": "free",
                "organizations": [],
                "seat_price_usd": 0.0,
                "counts_toward_org_acr": False,
                "governance_channel": "请勾选至少一个 GitHub 账号纳入统计",
                "token_based_billing": False,
                "quota_reset_date": "",
                "entitlement": 0,
                "credits_used": 0,
                "remaining": 0,
                "used_pct": 0.0,
                "remaining_pct": 0.0,
                "unlimited_chat": False,
                "overage_count": 0,
                "overage_permitted": False,
                "is_internal_mega_pool": False,
            }
            empty_u = {"available": False, "cycle_label": "", "attribution_note": "当前未勾选任何账号。", "totals": {}, "by_model": []}
            return {
                "quota": empty_q,
                "local_client_usage": empty_u,
                "commercial_shadow_eval": cls._build_commercial_shadow_eval(empty_q, empty_u),
                "paid_seat_count": 0,
                "base_seat_commitment_usd": 0.0,
                "overage_acr_usd": 0.0,
            }

        tot_ent = sum(int((v.get("quota") or {}).get("entitlement") or 0) for v in selected_views)
        tot_used = sum(int((v.get("quota") or {}).get("credits_used") or 0) for v in selected_views)
        tot_rem = sum(int((v.get("quota") or {}).get("remaining") or 0) for v in selected_views)
        tot_over = sum(int((v.get("quota") or {}).get("overage_count") or 0) for v in selected_views)
        orgs: list[str] = []
        for v in selected_views:
            for o in ((v.get("quota") or {}).get("organizations") or []):
                if o not in orgs:
                    orgs.append(str(o))
        paid_seats = sum(1 for v in selected_views if (v.get("quota") or {}).get("counts_toward_org_acr"))
        base_seat_usd = round(
            sum(
                float((v.get("quota") or {}).get("seat_price_usd") or 0.0)
                for v in selected_views
                if (v.get("quota") or {}).get("counts_toward_org_acr")
            ),
            2,
        )
        overage_usd = round(tot_over * OVERAGE_PRU_RATE_USD, 2)
        plans_order = {"enterprise": 4, "business": 3, "pro": 2, "free": 1}
        top_plan = max(
            (str((v.get("quota") or {}).get("copilot_plan") or "free") for v in selected_views),
            key=lambda p: plans_order.get(p, 0),
        )
        used_pct = round(max(0.0, min(100.0, (tot_used / tot_ent) * 100.0 if tot_ent > 0 else 0.0)), 1)
        agg_quota = {
            "login": f"全部已选 ({len(selected_views)})" if len(selected_views) > 1 else str((selected_views[0].get("quota") or {}).get("login") or ""),
            "copilot_plan": top_plan,
            "organizations": orgs,
            "seat_price_usd": base_seat_usd,
            "counts_toward_org_acr": paid_seats > 0,
            "governance_channel": f"已合并 {len(selected_views)} 个勾选账号（含 {paid_seats} 个企业/组织 ACR 席位）",
            "token_based_billing": any(bool((v.get("quota") or {}).get("token_based_billing")) for v in selected_views),
            "quota_reset_date": next(
                (str((v.get("quota") or {}).get("quota_reset_date") or "") for v in selected_views if (v.get("quota") or {}).get("quota_reset_date")),
                "",
            ),
            "entitlement": tot_ent,
            "credits_used": tot_used,
            "remaining": tot_rem,
            "used_pct": used_pct,
            "remaining_pct": round(100.0 - used_pct, 1) if tot_ent > 0 else 0.0,
            "unlimited_chat": any(bool((v.get("quota") or {}).get("unlimited_chat")) for v in selected_views),
            "overage_count": tot_over,
            "overage_permitted": any(bool((v.get("quota") or {}).get("overage_permitted")) for v in selected_views),
            "is_internal_mega_pool": tot_ent >= 10000,
        }

        merged_models: dict[tuple[str, str], dict[str, Any]] = {}
        cycle_lbl = ""
        for v in selected_views:
            lu = v.get("local_client_usage") or {}
            if lu.get("cycle_label") and not cycle_lbl:
                cycle_lbl = str(lu["cycle_label"])
            for m in lu.get("by_model") or []:
                mk = (str(m["model"]), str(m.get("reasoning_effort") or "std"))
                cur = merged_models.get(mk)
                if cur is None:
                    merged_models[mk] = {**m, "_ttft_w": float(m.get("avg_ttft_ms") or 0) * int(m.get("calls") or 0)}
                else:
                    c_add = int(m.get("calls") or 0)
                    cur["calls"] += c_add
                    cur["uncached_input_tokens"] += int(m.get("uncached_input_tokens") or 0)
                    cur["cache_read_tokens"] += int(m.get("cache_read_tokens") or 0)
                    cur["cache_write_tokens"] += int(m.get("cache_write_tokens") or 0)
                    cur["output_tokens"] += int(m.get("output_tokens") or 0)
                    cur["ai_credits"] = round(float(cur["ai_credits"]) + float(m.get("ai_credits") or 0.0), 2)
                    cur["classic_pru"] = round(float(cur["classic_pru"]) + float(m.get("classic_pru") or 0.0), 2)
                    cur["equivalent_foundry_usd"] = round(float(cur["equivalent_foundry_usd"]) + float(m.get("equivalent_foundry_usd") or 0.0), 2)
                    cur["_ttft_w"] += float(m.get("avg_ttft_ms") or 0) * c_add
                    pt = cur["uncached_input_tokens"] + cur["cache_read_tokens"] + cur["cache_write_tokens"]
                    cur["cache_hit_pct"] = round((cur["cache_read_tokens"] / max(1, pt)) * 100.0, 1) if pt > 0 else 0.0

        by_m_list = sorted(merged_models.values(), key=lambda x: (x["ai_credits"], x["calls"]), reverse=True)[:15]
        for bm in by_m_list:
            w_val = float(bm.pop("_ttft_w", 0.0))
            bm["avg_ttft_ms"] = int(round(w_val / max(1, int(bm["calls"]))))

        tot_u_in = sum(int(x["uncached_input_tokens"]) for x in by_m_list)
        tot_cr = sum(int(x["cache_read_tokens"]) for x in by_m_list)
        tot_cw = sum(int(x["cache_write_tokens"]) for x in by_m_list)
        tot_out = sum(int(x["output_tokens"]) for x in by_m_list)
        agg_usage = {
            "available": len(by_m_list) > 0,
            "cycle_label": cycle_lbl,
            "attribution_note": "" if by_m_list else "已勾选账号在当前周期内暂无付费模型调用记录。",
            "totals": {
                "calls": sum(int(x["calls"]) for x in by_m_list),
                "uncached_input_tokens": tot_u_in,
                "cache_read_tokens": tot_cr,
                "cache_write_tokens": tot_cw,
                "output_tokens": tot_out,
                "total_tokens": tot_u_in + tot_cr + tot_cw + tot_out,
                "ai_credits": round(sum(float(x["ai_credits"]) for x in by_m_list), 2),
                "classic_pru": round(sum(float(x["classic_pru"]) for x in by_m_list), 2),
                "equivalent_foundry_usd": round(sum(float(x["equivalent_foundry_usd"]) for x in by_m_list), 2),
            },
            "by_model": by_m_list,
        }
        return {
            "quota": agg_quota,
            "local_client_usage": agg_usage,
            "commercial_shadow_eval": cls._build_commercial_shadow_eval(agg_quota, agg_usage),
            "paid_seat_count": paid_seats,
            "base_seat_commitment_usd": base_seat_usd,
            "overage_acr_usd": overage_usd,
        }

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
        tier_guide = [
            {
                "tier": "Free / Pro",
                "seat_price": "$0 / $10·月",
                "included_quota": "个人计划额度",
                "acr_impact": "个人账单结算，不计入企业 Azure ACR（可在上方取消勾选排除）",
            },
            {
                "tier": "Copilot Business",
                "seat_price": "$19 / 席·月",
                "included_quota": "含等值 $19 AI Credits（组织内共享池）",
                "acr_impact": "超出共享池后按模型 token 价目计费（1 credit = $0.01），可汇入绑定 Azure 订阅",
            },
            {
                "tier": "Copilot Enterprise",
                "seat_price": "$39 / 席·月",
                "included_quota": "含等值 $39 AI Credits（企业内共享池）",
                "acr_impact": "超出共享池后按模型 token 价目计费（1 credit = $0.01），可计入企业 Azure 承诺消费",
            },
        ]

        # Demo Sandbox Mode -> Rich Realistic EMEU Seat, Mega-Credit Snapshot & Local 4D/AIU Demonstration!
        if workspace_mode == "demo_sandbox" or os.environ.get("FG_AZURE_MODE") == "twin":
            demo_pq = {
                "login": "alice_emeu",
                "copilot_plan": "enterprise",
                "access_type_sku": "copilot_enterprise_seat_quota",
                "organizations": ["contoso-emeu"],
                "seat_price_usd": 39.0,
                "counts_toward_org_acr": True,
                "governance_channel": "组织席位 (contoso-emeu) · 计入企业账单/ACR",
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
            demo_free_pq = {
                "login": "alice_personal",
                "copilot_plan": "free",
                "access_type_sku": "free_limited_copilot",
                "organizations": [],
                "seat_price_usd": 0.0,
                "counts_toward_org_acr": False,
                "governance_channel": "个人免费席位 · 不计入企业 Azure ACR",
                "token_based_billing": False,
                "quota_reset_date": "2026-12-01",
                "entitlement": 50,
                "credits_used": 0,
                "remaining": 50,
                "used_pct": 0.0,
                "remaining_pct": 100.0,
                "unlimited_chat": False,
                "overage_count": 0,
                "overage_permitted": False,
                "is_internal_mega_pool": False,
            }
            demo_local, _ = self._read_local_copilot_usage()
            if not demo_local.get("available"):
                demo_local = {
                    "available": True,
                    "cycle_label": "Demo 本月计费周期",
                    "attribution_note": "",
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
            free_empty_local = {
                "available": False,
                "cycle_label": demo_local["cycle_label"],
                "attribution_note": "该个人 Free 席位当月无付费 AI Credits 调用。",
                "totals": {"calls": 0, "uncached_input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0, "total_tokens": 0, "ai_credits": 0.0, "classic_pru": 0.0, "equivalent_foundry_usd": 0.0},
                "by_model": [],
            }
            demo_dual = build_dual_price_comparison(
                parse_ai_credit_usage(
                    {
                        "usageItems": [
                            {"product": "copilot", "sku": "ai_credits", "model": "gpt-6.2-sol", "unitType": "credits", "pricePerUnit": 0.01,
                             "grossAmount": 41.2, "discountAmount": 39.0, "netAmount": 2.2,
                             "tokenInput": 960000, "tokenOutput": 112000, "tokenCacheRead": 5800000, "tokenCacheWrite": 310000},
                            {"product": "copilot", "sku": "ai_credits", "model": "claude-opus-5", "unitType": "credits", "pricePerUnit": 0.01,
                             "grossAmount": 18.7, "discountAmount": 0.0, "netAmount": 18.7,
                             "tokenInput": 860000, "tokenOutput": 83000, "tokenCacheRead": 3650000, "tokenCacheWrite": 310000},
                            {"product": "copilot", "sku": "ai_credits", "model": "gemini-3-pro", "unitType": "credits", "pricePerUnit": 0.01,
                             "grossAmount": 3.1, "discountAmount": 0.0, "netAmount": 3.1,
                             "tokenInput": 210000, "tokenOutput": 30000, "tokenCacheRead": 0, "tokenCacheWrite": 0},
                        ]
                    }
                ),
                TelemetryEngine(self.db),
                source="demo_sample",
                scope={"type": "enterprise", "slug": org_slug or "contoso-emeu"},
                period={"year": datetime.now(timezone.utc).year, "month": datetime.now(timezone.utc).month},
            )
            demo_views = {
                "alice_emeu": {
                    "quota": demo_pq,
                    "local_client_usage": demo_local,
                    "commercial_shadow_eval": self._build_commercial_shadow_eval(demo_pq, demo_local),
                },
                "alice_personal": {
                    "quota": demo_free_pq,
                    "local_client_usage": free_empty_local,
                    "commercial_shadow_eval": self._build_commercial_shadow_eval(demo_free_pq, free_empty_local),
                },
            }
            demo_checked = ["alice_emeu"]
            demo_agg = self._aggregate_account_views(demo_views, demo_checked)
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
                "checked_logins": demo_checked,
                "discovered_accounts": [
                    {
                        "login": "alice_emeu",
                        "copilot_plan": "enterprise",
                        "organizations": ["contoso-emeu"],
                        "seat_price_usd": 39.0,
                        "counts_toward_org_acr": True,
                        "governance_channel": "组织席位 (contoso-emeu) · 计入企业账单/ACR",
                        "entitlement": 1000000,
                        "credits_used": 85945,
                        "used_pct": 8.6,
                        "selected": True,
                        "checked": True,
                    },
                    {
                        "login": "alice_personal",
                        "copilot_plan": "free",
                        "organizations": [],
                        "seat_price_usd": 0.0,
                        "counts_toward_org_acr": False,
                        "governance_channel": "个人免费席位 · 不计入企业 Azure ACR",
                        "entitlement": 50,
                        "credits_used": 0,
                        "used_pct": 0.0,
                        "selected": False,
                        "checked": False,
                    },
                ],
                "account_views": demo_views,
                "checked_aggregate": demo_agg,
                "tier_governance_guide": tier_guide,
                "personal_seat_quota": demo_pq,
                "local_client_usage": demo_local,
                "commercial_shadow_eval": demo_views["alice_emeu"]["commercial_shadow_eval"],
                "dual_price_comparison": demo_dual,
                "quota_data_label": "unofficial",
                "boundary_explanation": BOUNDARY_EXPLANATION,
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
                "pat_helper_commands": self.get_cross_os_pat_helper_commands(),
            }

        # Live Mode -> Zero-Config Multi-Account Personal Quota + Pre-Computed Per-Account Views (0ms UI switch!)
        gh_tok, tok_source, discovered_accounts, personal_quota, all_quotas, checked_logins = self._resolve_gh_token_and_login(
            raw_cfg, force_refresh=force_refresh
        )
        all_local_usage, per_acct_usage = self._read_local_copilot_usage(probed_quotas=all_quotas)
        remote_usage_map = dict(self.db.get_setting("github_copilot_remote_usage") or {})
        account_views: dict[str, dict[str, Any]] = {}
        for pq_item in all_quotas:
            lg_key = str(pq_item["login"])
            u_item = per_acct_usage.get(lg_key, all_local_usage)
            if not u_item.get("available") and isinstance(remote_usage_map.get(lg_key), dict):
                u_item = remote_usage_map[lg_key]
            account_views[lg_key] = {
                "quota": pq_item,
                "local_client_usage": u_item,
                "commercial_shadow_eval": self._build_commercial_shadow_eval(pq_item, u_item),
            }
        checked_agg = self._aggregate_account_views(account_views, checked_logins)

        detected_gh_user = str(personal_quota["login"]) if personal_quota else ""
        active_view = account_views.get(detected_gh_user) if detected_gh_user else None
        local_usage = active_view["local_client_usage"] if active_view else all_local_usage
        shadow_eval = active_view["commercial_shadow_eval"] if active_view else self._build_commercial_shadow_eval(personal_quota, local_usage)
        seats_list = []

        if personal_quota and personal_quota.get("entitlement", 0) > 0:
            orgs_str = ", ".join(personal_quota.get("organizations") or []) or personal_quota.get("copilot_plan")
            api_note = f"已自动连接 {detected_gh_user} ({orgs_str}) 实时席位额度快照（支持 0ms 秒切与多账号勾选汇总）"
        else:
            api_note = "已读取本机 GitHub 登录态（可零延迟切换/勾选上方账号对账）"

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
        checked_paid_seats = int(checked_agg.get("paid_seat_count") or 0)
        total_seats = len(seats_list) if seats_list else (override_cnt if (enabled and override_cnt > 0) else checked_paid_seats)
        zombie_cnt = sum(1 for s in seats_list if s["idle_days"] >= 30)
        active_cnt = max(0, total_seats - zombie_cnt)
        base_seats_usd = (
            round((len(seats_list) or override_cnt) * seat_price, 2)
            if (seats_list or (enabled and override_cnt > 0))
            else float(checked_agg.get("base_seat_commitment_usd") or 0.0)
        )

        acr_sub_id = str(raw_cfg.get("azure_acr_subscription_id") or "")
        observed_acr = self._query_azure_acr_github_spend(acr_sub_id) if (enabled and acr_sub_id) else None
        overage_acr_usd = (
            round(max(0.0, (observed_acr - base_seats_usd)), 2)
            if (observed_acr is not None and observed_acr > base_seats_usd)
            else float(checked_agg.get("overage_acr_usd") or 0.0)
        )
        total_acr_usd = observed_acr if observed_acr is not None else round(base_seats_usd + overage_acr_usd, 2)
        agg_q = checked_agg.get("quota") or {}

        return {
            "enabled": enabled,
            "data_source": tok_source,
            "detected_github_user": detected_gh_user,
            "checked_logins": checked_logins,
            "discovered_accounts": discovered_accounts,
            "account_views": account_views,
            "checked_aggregate": checked_agg,
            "tier_governance_guide": tier_guide,
            "personal_seat_quota": personal_quota,
            "local_client_usage": local_usage,
            "commercial_shadow_eval": shadow_eval,
            "dual_price_comparison": self.get_dual_price_comparison(raw_cfg, gh_tok),
            "quota_data_label": "unofficial",
            "api_status_note": api_note,
            "boundary_explanation": BOUNDARY_EXPLANATION,
            "plan_tier": plan_tier,
            "org_or_enterprise": org_slug or (", ".join(agg_q.get("organizations") or []) if agg_q else ""),
            "total_seats": total_seats,
            "active_seats_30d": active_cnt,
            "zombie_seats_30d": zombie_cnt,
            "reclaimable_monthly_usd": round(zombie_cnt * seat_price, 2),
            "base_seat_commitment_usd": base_seats_usd,
            "total_included_pru": (int(agg_q.get("entitlement") or 0) if (not seats_list and override_cnt == 0) else total_seats * included_pru),
            "total_used_pru": (int(agg_q.get("credits_used") or 0) if not seats_list else sum(s["used_pru"] for s in seats_list)),
            "total_overage_pru": int(round(overage_acr_usd / OVERAGE_PRU_RATE_USD)) if overage_acr_usd > 0 else int(agg_q.get("overage_count") or 0),
            "overage_acr_usd": overage_acr_usd,
            "total_azure_acr_impact_usd": round(total_acr_usd, 2),
            "monthly_overage_cap_usd": float(raw_cfg.get("monthly_overage_cap_usd") or 500.0),
            "seats": seats_list,
            "config": self.get_config(),
            "pat_helper_commands": self.get_cross_os_pat_helper_commands(),
        }
