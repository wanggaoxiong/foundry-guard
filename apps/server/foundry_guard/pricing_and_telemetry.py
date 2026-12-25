from __future__ import annotations

import ipaddress
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from .crypto_and_redaction import redact_sensitive_text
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


def classify_client_tool(user_agent: str, principal_email: str = "") -> str:
    pe_low = (principal_email or "").lower()
    if pe_low.endswith("@gateway-bridge.local"):
        if "newapi" in pe_low:
            return "newapi-bridge"
        return "litellm-bridge"
    ua = (user_agent or "").lower()
    if "claude-code" in ua or "anthropic-cli" in ua or "claude/" in ua:
        return "claude-code"
    if "opencode" in ua:
        return "opencode-cli"
    if "codex" in ua:
        return "codex-cli"
    if "cursor" in ua:
        return "cursor-ide"
    if "trae" in ua or "marscode" in ua:
        return "doubao-trae"
    if "kiro" in ua:
        return "kiro-ide"
    if "litellm" in ua:
        return "litellm-proxy"
    if "new-api" in ua or "one-api" in ua:
        return "newapi-gateway"
    if "python" in ua or "httpx" in ua:
        return "python-sdk"
    return user_agent[:28] if user_agent else "openai-sdk"


def resolve_ledger_gateway_path(principal_email: str, client_tool: str) -> tuple[str, bool]:
    """
    Returns `(path_kind, is_bridge_hop)`:
      - `path_kind` in `("builtin", "litellm", "newapi")`
      - `is_bridge_hop` is True when the row is an internal `:8787` upstream hop initiated by a managed LiteLLM/NewAPI gateway.
        Bridge hops NEVER belong to Path 2 (`builtin`); they merge 1:1 with external gateway logs or stand in for unpolled calls!
    """
    pe_low = (principal_email or "").strip().lower()
    ct_low = (client_tool or "").strip().lower()
    if pe_low.endswith("@gateway-bridge.local") or ct_low in ("litellm-bridge", "newapi-bridge"):
        if "newapi" in pe_low or ct_low == "newapi-bridge":
            return "newapi", True
        return "litellm", True
    if ct_low == "newapi-gateway":
        return "newapi", False
    if ct_low == "litellm-proxy":
        return "litellm", False
    return "builtin", False


def _iso_epoch_sec(iso_str: str) -> float:
    if not iso_str:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def deduplicate_bridge_ledger_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Eliminates 200% double-counting when LiteLLM (:4000) or NewAPI (:3000) routes upstream via Foundry Guard (:8787):
      1. Pairs each `@gateway-bridge.local` (`*-bridge`) hop with its corresponding ingested external gateway log
         (`litellm-proxy` / `newapi-gateway`) of the same engine (preferring same model/deployment within ±3600s,
         falling back to same engine within ±900s to handle gateway model aliases or clock skew).
      2. Transfers exact Foundry `resource_name` / `region` from the `:8787` bridge hop onto the external log if needed,
         then drops the duplicate internal bridge hop (`1 + 1 -> 1`).
      3. Any NOT-YET-POLLED bridge hop (`t=0s` right after invocation, or when external `/api/log` is offline) is promoted
         directly to `newapi-gateway` (Path 4) or `litellm-proxy` (Path 3) so Flowchart & Totals update in 0s without ever
         inflating Path 2 (`:8787` direct)!
    """
    ext_indices_by_engine: dict[str, list[int]] = {"litellm": [], "newapi": []}
    for idx, r in enumerate(rows):
        p_kind, is_br = resolve_ledger_gateway_path(str(r.get("principal_email") or ""), str(r.get("client_tool") or ""))
        if not is_br and p_kind in ("litellm", "newapi") and int(r.get("status_code") or 200) < 400:
            ext_indices_by_engine[p_kind].append(idx)

    consumed_ext: set[int] = set()
    kept_rows: list[dict[str, Any]] = []

    for r in rows:
        p_kind, is_br = resolve_ledger_gateway_path(str(r.get("principal_email") or ""), str(r.get("client_tool") or ""))
        if not is_br:
            kept_rows.append(r)
            continue

        if int(r.get("status_code") or 200) < 400 and p_kind in ("litellm", "newapi"):
            br_ts = _iso_epoch_sec(str(r.get("timestamp") or ""))
            br_models = {
                str(r.get("deployment_name") or "").lower(),
                str(r.get("model_name") or "").lower(),
            } - {""}
            candidates = [i for i in ext_indices_by_engine.get(p_kind, []) if i not in consumed_ext]
            matched_idx: int | None = None

            # Pass 1: Same model/deployment within ±3600s (closest timestamp wins)
            best_dt = 3601.0
            for c_idx in candidates:
                ext_r = rows[c_idx]
                ext_models = {
                    str(ext_r.get("deployment_name") or "").lower(),
                    str(ext_r.get("model_name") or "").lower(),
                } - {""}
                if br_models and ext_models and (br_models & ext_models):
                    dt_abs = abs(_iso_epoch_sec(str(ext_r.get("timestamp") or "")) - br_ts) if br_ts > 0 else 0.0
                    if dt_abs <= 3600.0 and dt_abs < best_dt:
                        best_dt = dt_abs
                        matched_idx = c_idx

            # Pass 2: Alias/model-group rewrite fallback within ±900s
            if matched_idx is None and br_ts > 0:
                best_dt2 = 901.0
                for c_idx in candidates:
                    ext_r = rows[c_idx]
                    dt_abs = abs(_iso_epoch_sec(str(ext_r.get("timestamp") or "")) - br_ts)
                    if dt_abs <= 900.0 and dt_abs < best_dt2:
                        best_dt2 = dt_abs
                        matched_idx = c_idx

            if matched_idx is not None:
                consumed_ext.add(matched_idx)
                ext_target = rows[matched_idx]
                if str(ext_target.get("resource_name") or "").startswith(("newapi:", "litellm", "external")) and r.get("resource_name"):
                    ext_target["resource_name"] = r["resource_name"]
                    if r.get("region"):
                        ext_target["region"] = r["region"]
                continue

        # Unpaired bridge hop -> attribute immediately to Path 3 (LiteLLM) or Path 4 (NewAPI), NEVER Path 2 (:8787)!
        promoted = dict(r)
        if p_kind == "newapi":
            promoted["client_tool"] = "newapi-gateway"
            if str(promoted.get("principal_email") or "").endswith("@gateway-bridge.local"):
                promoted["principal_email"] = "newapi-client@newapi.gateway"
                promoted["team"] = "NewAPI (:3000 免密桥接)"
        else:
            promoted["client_tool"] = "litellm-proxy"
            if str(promoted.get("principal_email") or "").endswith("@gateway-bridge.local"):
                promoted["principal_email"] = "litellm-client@litellm.gateway"
                promoted["team"] = "LiteLLM (:4000 免密桥接)"
        kept_rows.append(promoted)

    return kept_rows


def extract_4d_tokens(usage: dict[str, Any]) -> dict[str, int]:
    """
    Normalizes 4D token metrics across:
      1) OpenAI / Azure Foundry Responses API (`input_tokens`, `input_tokens_details.cached_tokens`, `output_tokens`)
      2) OpenAI Chat Completions (`prompt_tokens`, `prompt_tokens_details.cached_tokens`, `completion_tokens`)
      3) Anthropic Claude on Foundry (`input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `output_tokens`)
      4) Explicit telemetry fields (`uncached_input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cache_write_long_tokens`)

    Two-tier cache writes (generic model, provider-agnostic):
      - `cache_write_tokens`      = SHORT tier (Anthropic 5-minute write / Azure OpenAI 30-minute default-TTL write)
      - `cache_write_long_tokens` = LONG tier  (Anthropic 1-hour write   / Azure OpenAI 12-hour `prompt_cache_options.ttl`)
    """
    if not isinstance(usage, dict):
        usage = {}

    def _n(val: Any) -> int:
        # Null-safe: upstream frames routinely carry `"output_tokens": null` (e.g. Anthropic message_start, aborted streams)
        try:
            return int(val or 0)
        except (TypeError, ValueError):
            try:
                return int(float(val))
            except (TypeError, ValueError):
                return 0

    def _d(val: Any) -> dict[str, Any]:
        return val if isinstance(val, dict) else {}

    if (
        "uncached_input_tokens" in usage
        or "cache_read_tokens" in usage
        or "cache_write_tokens" in usage
        or "cache_write_long_tokens" in usage
    ):
        uncached_in = max(0, _n(usage.get("uncached_input_tokens")))
        cache_read = max(0, _n(usage.get("cache_read_tokens")))
        cache_write = max(0, _n(usage.get("cache_write_tokens")))
        cache_write_long = max(0, _n(usage.get("cache_write_long_tokens")))
        output = max(0, _n(usage.get("output_tokens") if usage.get("output_tokens") is not None else usage.get("completion_tokens")))
        reasoning = _n(usage.get("reasoning_tokens"))
        return {
            "uncached_input_tokens": uncached_in,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "cache_write_long_tokens": cache_write_long,
            "output_tokens": output,
            "reasoning_tokens": max(0, reasoning),
            "total_tokens": uncached_in + cache_read + cache_write + cache_write_long + output,
        }

    # Anthropic style: `input_tokens` already EXCLUDES cache reads and cache writes (they are reported side by side).
    if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage or "cache_creation" in usage:
        uncached_in = max(0, _n(usage.get("input_tokens")))
        cache_read = max(0, _n(usage.get("cache_read_input_tokens")))
        write_total = max(0, _n(usage.get("cache_creation_input_tokens")))
        cc = _d(usage.get("cache_creation"))
        if "ephemeral_5m_input_tokens" in cc or "ephemeral_1h_input_tokens" in cc:
            w_5m = max(0, _n(cc.get("ephemeral_5m_input_tokens")))
            w_1h = max(0, _n(cc.get("ephemeral_1h_input_tokens")))
            # If the flat total exceeds the TTL split (older/partial frames), attribute the remainder to the default 5m tier.
            cache_write = w_5m + max(0, write_total - (w_5m + w_1h))
            cache_write_long = w_1h
        else:
            # Only the flat `cache_creation_input_tokens` -> all writes are the default 5-minute tier.
            cache_write = write_total
            cache_write_long = 0
        output = max(0, _n(usage.get("output_tokens")))
        return {
            "uncached_input_tokens": uncached_in,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "cache_write_long_tokens": cache_write_long,
            "output_tokens": output,
            "reasoning_tokens": 0,
            "total_tokens": uncached_in + cache_read + cache_write + cache_write_long + output,
        }

    # OpenAI Responses & Chat Completions style (total prompt/input INCLUDES cached reads and cache writes)
    raw_input = _n(usage.get("input_tokens") if usage.get("input_tokens") is not None else usage.get("prompt_tokens"))
    in_details = _d(usage.get("input_tokens_details")) or _d(usage.get("prompt_tokens_details"))
    cached_read = max(
        0,
        _n(in_details.get("cached_tokens") if in_details.get("cached_tokens") is not None else usage.get("prompt_cache_hit_tokens")),
    )
    # NOTE: unverified field names. Azure OpenAI GPT-5.6+ / GPT-6.x bill 30-minute (default TTL) and 12-hour
    # (`prompt_cache_options.ttl = "12h"`) cache writes separately, but the per-response usage field names are not yet
    # documented. Parse defensively:
    #   - short tier (30m): first present of `cache_write_tokens` / `cached_write_tokens` / `cache_creation_tokens`
    #   - long tier (12h):  any details key containing "12h" or "extended" AND "write"/"creation"
    # Only the first matching key per tier is used so aliases reported side by side are never double counted.
    long_key_hits = [
        k
        for k in in_details
        if isinstance(k, str)
        and ("12h" in k.lower() or "extended" in k.lower())
        and ("write" in k.lower() or "creation" in k.lower())
    ]
    cache_write = 0
    for s_key in ("cache_write_tokens", "cached_write_tokens", "cache_creation_tokens"):
        if s_key in in_details and s_key not in long_key_hits and in_details.get(s_key) is not None:
            cache_write = max(0, _n(in_details.get(s_key)))
            break
    cache_write_long = max(0, _n(in_details.get(long_key_hits[0]))) if long_key_hits else 0
    uncached_in = max(0, raw_input - cached_read - cache_write - cache_write_long)

    out_details = _d(usage.get("output_tokens_details")) or _d(usage.get("completion_tokens_details"))
    output = max(0, _n(usage.get("output_tokens") if usage.get("output_tokens") is not None else usage.get("completion_tokens")))
    reasoning = _n(out_details.get("reasoning_tokens"))

    return {
        "uncached_input_tokens": uncached_in,
        "cache_read_tokens": cached_read,
        "cache_write_tokens": cache_write,
        "cache_write_long_tokens": cache_write_long,
        "output_tokens": output,
        "reasoning_tokens": max(0, reasoning),
        "total_tokens": uncached_in + cached_read + cache_write + cache_write_long + output,
    }


def new_direct_dedup_slot() -> dict[str, int]:
    """Accumulator of gateway-forwarded tokens used to net out Azure Monitor direct buckets (same resource/deployment/hour)."""
    return {"reqs": 0, "prompt": 0, "cr": 0, "cw": 0, "cwl": 0, "out": 0}


def add_ledger_row_to_direct_dedup(slot: dict[str, int], row: dict[str, Any]) -> None:
    """Adds one successful gateway ledger row (both cache-write tiers count towards the prompt) to a dedup slot."""
    u_in = int(row.get("uncached_input_tokens") or 0)
    cr = int(row.get("cache_read_tokens") or 0)
    cw = int(row.get("cache_write_tokens") or 0)
    cwl = int(row.get("cache_write_long_tokens") or 0)
    slot["reqs"] = int(slot.get("reqs") or 0) + 1
    slot["prompt"] = int(slot.get("prompt") or 0) + u_in + cr + cw + cwl
    slot["cr"] = int(slot.get("cr") or 0) + cr
    slot["cw"] = int(slot.get("cw") or 0) + cw
    slot["cwl"] = int(slot.get("cwl") or 0) + cwl
    slot["out"] = int(slot.get("out") or 0) + int(row.get("output_tokens") or 0)


def net_direct_bucket_tokens(d: dict[str, Any], ded: dict[str, int] | None = None) -> dict[str, int]:
    """
    Nets one `cloud_direct_metrics` row against gateway-forwarded traffic (mutates `ded` so the same gateway tokens are
    never subtracted twice). `prompt_tokens` INCLUDES cache reads and both cache-write tiers for every provider (the
    collector stores Claude buckets as uncached + read + 5m + 1h), so uncached = prompt - read - short - long (floor 0).
    Old rows without the cache-write columns read as 0.
    """
    reqs = int(d.get("requests_count") or 0)
    p_tok = int(d.get("prompt_tokens") or 0)
    cr_tok = int(d.get("cache_read_tokens") or 0)
    cw_tok = int(d.get("cache_write_tokens") or 0)
    cwl_tok = int(d.get("cache_write_long_tokens") or 0)
    out_tok = int(d.get("output_tokens") or 0)
    if ded:
        for key, cur in (("reqs", reqs), ("prompt", p_tok), ("cr", cr_tok), ("cw", cw_tok), ("cwl", cwl_tok), ("out", out_tok)):
            sub = min(cur, int(ded.get(key) or 0))
            ded[key] = int(ded.get(key) or 0) - sub
            if key == "reqs":
                reqs -= sub
            elif key == "prompt":
                p_tok -= sub
            elif key == "cr":
                cr_tok -= sub
            elif key == "cw":
                cw_tok -= sub
            elif key == "cwl":
                cwl_tok -= sub
            else:
                out_tok -= sub
    uncached_in = max(0, p_tok - cr_tok - cw_tok - cwl_tok)
    return {
        "reqs": reqs,
        "prompt": p_tok,
        "uncached": uncached_in,
        "cr": cr_tok,
        "cw": cw_tok,
        "cwl": cwl_tok,
        "out": out_tok,
    }


# Explicit, reviewable model-name aliases -> catalog `model_pricing.model_name` (keys are compared AFTER normalization,
# i.e. lowercase + trailing date/version suffix stripped). Extend here instead of re-introducing fuzzy prefix matching.
MODEL_PRICE_ALIASES: dict[str, str] = {
    "claude-sonnet-4-5": "claude-sonnet-4.5",
    "claude-4.5-sonnet": "claude-sonnet-4.5",
    "anthropic.claude-sonnet-4-5": "claude-sonnet-4.5",
    "deepseek-v4pro": "DeepSeek-V4-Pro",
    "deepseek-reasoner": "deepseek-r1",
    "claude-opus-5.5": "claude-opus-5-5",
    "claude-opus-5.6": "claude-opus-5-6",
}

_MODEL_VERSION_SUFFIX_RE = re.compile(
    r"(?:-(?:\d{4}-\d{2}-\d{2}|\d{8}|(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))|-(?:preview|latest))$"
)


def normalize_model_name_for_pricing(model_name: str) -> str:
    """Lowercase + strip provider prefixes and trailing date/version suffixes (`-2024-08-06`, `-20250514`, `-0528`, `-preview`)."""
    low = str(model_name or "").strip().lower()
    for pfx in ("azure/", "openai/", "anthropic/", "azure_ai/"):
        if low.startswith(pfx):
            low = low[len(pfx):]
    prev = None
    while prev != low:
        prev = low
        low = _MODEL_VERSION_SUFFIX_RE.sub("", low)
    return low


def match_model_price_row(model_name: str, rows: list[Any]) -> tuple[Any | None, str]:
    """
    Deterministic pricing lookup (NO bidirectional prefix/startswith fuzzing):
      1) exact case-insensitive -> `catalog`
      2) normalized (date/version suffix stripped on both sides) -> `catalog_normalized`
      3) explicit `MODEL_PRICE_ALIASES` -> `catalog_alias`
    Returns `(row, rate_source)` or `(None, "fallback_unpriced")`.
    """
    low = str(model_name or "").strip().lower()
    if not low:
        return None, "fallback_unpriced"
    by_low = {str(r["model_name"]).strip().lower(): r for r in rows}
    if low in by_low:
        return by_low[low], "catalog"
    norm = normalize_model_name_for_pricing(low)
    by_norm: dict[str, Any] = {}
    for r in rows:
        by_norm.setdefault(normalize_model_name_for_pricing(str(r["model_name"])), r)
    if norm in by_norm:
        return by_norm[norm], "catalog_normalized"
    alias_lc = {k.strip().lower(): v for k, v in MODEL_PRICE_ALIASES.items()}
    target = alias_lc.get(norm) or alias_lc.get(low)
    if target:
        t_low = target.strip().lower()
        if t_low in by_low:
            return by_low[t_low], "catalog_alias"
    return None, "fallback_unpriced"


class TelemetryEngine:
    def __init__(self, db: Database) -> None:
        self.db = db

    _PRICING_COLS = (
        "model_name, input_per_1m, cache_read_per_1m, cache_write_per_1m, output_per_1m, context_cliff_tokens, "
        "long_context_multiplier, cache_write_long_per_1m, long_context_output_multiplier"
    )

    @staticmethod
    def _rates_from_row(row: Any, rate_source: str) -> dict[str, Any]:
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        cw_short = float(row["cache_write_per_1m"])
        cw_long_raw = float(row["cache_write_long_per_1m"] or 0.0) if "cache_write_long_per_1m" in keys else 0.0
        out_lmult = float(row["long_context_output_multiplier"] or 0.0) if "long_context_output_multiplier" in keys else 0.0
        return {
            "input_per_1m": float(row["input_per_1m"]),
            "cache_read_per_1m": float(row["cache_read_per_1m"]),
            "cache_write_per_1m": cw_short,
            # Raw stored long-tier (Claude 1h / OpenAI 12h) write rate; 0 = not configured -> billed at the short write rate.
            "cache_write_long_per_1m": cw_long_raw,
            "cache_write_long_effective_per_1m": cw_long_raw if cw_long_raw > 0 else cw_short,
            "cache_write_long_rate_note": "catalog" if cw_long_raw > 0 else "fallback_short_write_rate",
            "output_per_1m": float(row["output_per_1m"]),
            "context_cliff_tokens": int(row["context_cliff_tokens"] or 0),
            "long_context_multiplier": float(row["long_context_multiplier"] or 1.0),
            # 0 = derive from long_context_multiplier (legacy rule: 1 + (m - 1) * 0.5, i.e. 2.0x input -> 1.5x output)
            "long_context_output_multiplier": out_lmult,
            "rate_source": rate_source,
        }

    def get_model_rates_info(self, model_name: str) -> dict[str, Any]:
        custom_models = set((self.db.get_setting("custom_priced_models") or {}).get("models", []))
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT {self._PRICING_COLS} FROM model_pricing WHERE model_name = ?",
                (model_name,),
            ).fetchone()
            if row:
                return self._rates_from_row(row, "custom" if model_name in custom_models else "catalog")
            all_rows = conn.execute(f"SELECT {self._PRICING_COLS} FROM model_pricing").fetchall()
        matched_row, match_src = match_model_price_row(model_name, all_rows)
        if matched_row is not None:
            return self._rates_from_row(
                matched_row,
                "custom" if (match_src == "catalog" and str(matched_row["model_name"]) in custom_models) else match_src,
            )
        low = (model_name or "").lower()
        # Unpriced model: NEVER borrow a sibling's price (e.g. gpt-4.1 must not get gpt-4.1-mini rates).
        # Conservative default rates, explicitly labelled so the UI/ledger can flag them for calibration.
        if "mini" in low or "nano" in low:
            return {
                "input_per_1m": 0.35,
                "cache_read_per_1m": 0.035,
                "cache_write_per_1m": 0.35,
                "cache_write_long_per_1m": 0.0,
                "cache_write_long_effective_per_1m": 0.35,
                "cache_write_long_rate_note": "fallback_short_write_rate",
                "output_per_1m": 1.40,
                "context_cliff_tokens": 0,
                "long_context_multiplier": 1.0,
                "long_context_output_multiplier": 0.0,
                "rate_source": "fallback_unpriced",
            }
        return {
            "input_per_1m": 2.00,
            "cache_read_per_1m": 0.20,
            "cache_write_per_1m": 2.50,
            "cache_write_long_per_1m": 0.0,
            "cache_write_long_effective_per_1m": 2.50,
            "cache_write_long_rate_note": "fallback_short_write_rate",
            "output_per_1m": 8.00,
            "context_cliff_tokens": 272000 if ("gpt-" in low or "astra" in low or "sol" in low) else (200000 if "claude" in low else 0),
            "long_context_multiplier": 2.0 if ("gpt-" in low or "astra" in low or "sol" in low or "claude" in low) else 1.0,
            "long_context_output_multiplier": 0.0,
            "rate_source": "fallback_unpriced",
        }

    def get_model_rates(self, model_name: str) -> tuple[float, float, float, float]:
        info = self.get_model_rates_info(model_name)
        return info["input_per_1m"], info["cache_read_per_1m"], info["cache_write_per_1m"], info["output_per_1m"]

    def calculate_cost(
        self,
        model_name: str,
        tokens_4d: dict[str, int],
        sku: str = "GlobalStandard",
        service_tier: str = "default",
        avg_prompt_per_call: float | None = None,
        max_prompt_per_call: float | None = None,
        calls_count: int = 1,
    ) -> dict[str, Any]:
        info = self.get_model_rates_info(model_name)
        sku_low = (sku or "GlobalStandard").lower()
        tier_low = (service_tier or "default").lower()
        is_ptu = "provisioned" in sku_low or sku_low == "ptu"
        is_batch = "batch" in sku_low
        is_datazone = "datazone" in sku_low

        if is_ptu:
            sku_tier_mult = 0.0
        elif is_batch or tier_low == "flex":
            sku_tier_mult = 0.5
        elif tier_low == "priority":
            sku_tier_mult = 1.75
        elif is_datazone:
            sku_tier_mult = 1.1
        else:
            sku_tier_mult = 1.0

        u_in = int(tokens_4d.get("uncached_input_tokens") or 0)
        c_read = int(tokens_4d.get("cache_read_tokens") or 0)
        c_write = int(tokens_4d.get("cache_write_tokens") or 0)  # SHORT tier (5m / 30m)
        c_write_long = int(tokens_4d.get("cache_write_long_tokens") or 0)  # LONG tier (1h / 12h)
        out_t = int(tokens_4d.get("output_tokens") or 0)
        tot_prompt = u_in + c_read + c_write + c_write_long

        eff_calls = max(1, int(calls_count or 1))
        avg_p = float(avg_prompt_per_call) if avg_prompt_per_call is not None else (float(tot_prompt) / eff_calls)
        max_p = float(max_prompt_per_call) if (max_prompt_per_call is not None and max_prompt_per_call > 0) else avg_p

        cliff = int(info.get("context_cliff_tokens") or 0)
        long_mult = float(info.get("long_context_multiplier") or 1.0)
        # Optional per-model output multiplier (e.g. gpt-6.3-astra: input x2 but output x1.5). 0 = legacy derived rule.
        cfg_out_mult = float(info.get("long_context_output_multiplier") or 0.0)
        out_long_mult = cfg_out_mult if cfg_out_mult > 0 else 1.0 + (long_mult - 1.0) * 0.5

        # Official OpenAI / Azure Foundry rule: Long-Context pricing applies strictly PER SINGLE REQUEST whose total input > cliff!
        long_share = 0.0
        long_calls_est = 0
        if cliff > 0 and long_mult > 1.0 and tot_prompt > 0:
            if eff_calls == 1:
                if tot_prompt > cliff:
                    long_share = 1.0
                    long_calls_est = 1
            else:
                if max_p <= cliff:
                    # Mathematical certainty from Azure Monitor Maximum: ZERO single requests in this bucket exceeded cliff!
                    long_share = 0.0
                    long_calls_est = 0
                elif avg_p > cliff:
                    long_share = 1.0
                    long_calls_est = eff_calls
                else:
                    # Mixed PT15M bucket: at least one single request (max_p) crossed cliff while average stayed <= cliff
                    long_share = min(1.0, max_p / max(1.0, float(tot_prompt)))
                    long_calls_est = min(eff_calls, max(1, int(round(eff_calls * long_share))))

        is_long_context = long_calls_est > 0
        is_near_cliff = bool(cliff > 0 and long_mult > 1.0 and not is_long_context and max_p >= cliff * 0.80)

        blended_in_mult = (1.0 - long_share) * 1.0 + long_share * long_mult
        blended_out_mult = (1.0 - long_share) * 1.0 + long_share * out_long_mult

        in_r = round(info["input_per_1m"] * sku_tier_mult * blended_in_mult, 6)
        cr_r = round(info["cache_read_per_1m"] * sku_tier_mult * blended_in_mult, 6)
        cw_r = round(info["cache_write_per_1m"] * sku_tier_mult * blended_in_mult, 6)
        # Long-tier write rate: explicit `cache_write_long_per_1m`, or (when 0 / unset) the SHORT write rate.
        cwl_base = float(info.get("cache_write_long_per_1m") or 0.0)
        cwl_note = "catalog" if cwl_base > 0 else "fallback_short_write_rate"
        if cwl_base <= 0:
            cwl_base = float(info["cache_write_per_1m"])
        cwl_r = round(cwl_base * sku_tier_mult * blended_in_mult, 6)
        out_r = round(info["output_per_1m"] * sku_tier_mult * blended_out_mult, 6)

        in_cost = (u_in * in_r) / 1_000_000.0
        cr_cost = (c_read * cr_r) / 1_000_000.0
        cw_cost = (c_write * cw_r) / 1_000_000.0
        cwl_cost = (c_write_long * cwl_r) / 1_000_000.0
        out_cost = (out_t * out_r) / 1_000_000.0
        actual_cost = in_cost + cr_cost + cw_cost + cwl_cost + out_cost
        baseline_cost = (
            tot_prompt * (info["input_per_1m"] * blended_in_mult) + out_t * (info["output_per_1m"] * blended_out_mult)
        ) / 1_000_000.0
        savings = max(0.0, baseline_cost - actual_cost)
        rate_src = "ptu_committed" if is_ptu else ("batch_50pct_off" if is_batch else info["rate_source"])

        if is_ptu:
            tier_label = "PTU 预置 ($0边际)"
        elif is_long_context:
            tier_label = f"长程 >{cliff // 1000}K ({long_mult:g}x)"
        elif tier_low == "flex":
            tier_label = "Flex 弹性 (0.5x)"
        elif tier_low == "priority":
            tier_label = "Priority 优先 (1.75x)"
        elif is_datazone:
            tier_label = "DataZone (1.1x)"
        else:
            tier_label = f"标准档 ≤{cliff // 1000}K" if cliff > 0 else "标准单价"

        return {
            "input_cost_usd": round(in_cost, 6),
            "cache_read_cost_usd": round(cr_cost, 6),
            "cache_write_cost_usd": round(cw_cost, 6),
            "cache_write_long_cost_usd": round(cwl_cost, 6),
            "output_cost_usd": round(out_cost, 6),
            "cost_usd": round(actual_cost, 6),
            "baseline_cost_usd": round(baseline_cost, 6),
            "cache_savings_usd": round(savings, 6),
            "input_rate_per_1m": in_r,
            "cache_read_rate_per_1m": cr_r,
            "cache_write_rate_per_1m": cw_r,
            "cache_write_long_rate_per_1m": cwl_r,
            "cache_write_long_rate_note": cwl_note,
            "output_rate_per_1m": out_r,
            "rate_source": rate_src,
            "sku": sku or "GlobalStandard",
            "service_tier": tier_low,
            "is_long_context": is_long_context,
            "long_context_calls": long_calls_est,
            "max_single_prompt_tokens": int(round(max_p)),
            "is_near_cliff": is_near_cliff,
            "pricing_tier_label": tier_label,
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
        service_tier: str | None = None,
        requested_model: str | None = None,
        usage_source: str | None = None,
        is_probe: bool = False,
        rate_source: str | None = None,
        cache_write_long_tokens: int | None = None,
    ) -> dict[str, Any]:
        """
        v6.6 provenance kwargs (all optional, old callers unaffected):
          - requested_model: model string the client asked for (deployment_name = actually routed deployment)
          - usage_source: `upstream` | `estimated` | `missing` (inferred from token totals when omitted)
          - is_probe: synthetic `X-FG-Probe: 1` traffic (still real spend; display/analytics flag only)
          - rate_source: override persisted pricing provenance (defaults to the pricing engine's match source)
          - cache_write_long_tokens: explicit LONG-tier (Anthropic 1h / Azure OpenAI 12h) cache-write count; when
            omitted (None) the value parsed from `usage` by `extract_4d_tokens` is used (0 if absent).
        """
        if not isinstance(usage, dict):
            usage = {}
        tokens_4d = extract_4d_tokens(usage)
        if cache_write_long_tokens is not None:
            cwl_override = max(0, int(cache_write_long_tokens or 0))
            tokens_4d["total_tokens"] = int(tokens_4d["total_tokens"]) - int(tokens_4d.get("cache_write_long_tokens") or 0) + cwl_override
            tokens_4d["cache_write_long_tokens"] = cwl_override
        eff_tier = str(service_tier or usage.get("service_tier") or "default").lower()
        eff_usage_source = str(usage_source or ("upstream" if tokens_4d["total_tokens"] > 0 else "missing"))
        eff_requested = str(requested_model if requested_model is not None else (model_name or deployment_name or ""))[:200]
        cost_info = self.calculate_cost(model_name, tokens_4d, service_tier=eff_tier) if status_code < 400 else {
            "cost_usd": 0.0,
            "baseline_cost_usd": 0.0,
            "cache_savings_usd": 0.0,
            "service_tier": eff_tier,
            "is_long_context": False,
            "pricing_tier_label": "HTTP Error ($0)",
        }
        req_id = f"req-{secrets.token_hex(6)}"
        ts = override_timestamp or utc_now_iso()
        resolved_geo = resolve_geo_location(client_ip, geo_location)
        tool = classify_client_tool(user_agent, principal_email=principal_email)
        clean_preview = redact_sensitive_text(prompt_preview)[:240]

        with self.db.connect() as conn:
            dep_sku_row = conn.execute(
                "SELECT sku FROM foundry_deployments WHERE resource_name = ? AND deployment_name = ? LIMIT 1",
                (resource_name, deployment_name),
            ).fetchone()
            resolved_sku = str(dep_sku_row["sku"]) if dep_sku_row and dep_sku_row["sku"] else "GlobalStandard"
            if status_code < 400 and resolved_sku != "GlobalStandard":
                cost_info = self.calculate_cost(model_name, tokens_4d, sku=resolved_sku, service_tier=eff_tier)
            eff_rate_source = str(rate_source if rate_source is not None else (cost_info.get("rate_source") or ""))
            conn.execute(
                """
                INSERT INTO request_ledger (
                    id, timestamp, principal_email, team, client_ip, geo_location, client_tool,
                    auth_mode, region, resource_name, deployment_name, model_name, wire_api,
                    status_code, ttft_ms, latency_ms, uncached_input_tokens, cache_read_tokens,
                    cache_write_tokens, output_tokens, reasoning_tokens, total_tokens,
                    cost_usd, baseline_cost_usd, cache_savings_usd, prompt_preview, service_tier,
                    requested_model, rate_source, usage_source, is_probe, cache_write_long_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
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
                    clean_preview,
                    eff_tier,
                    eff_requested,
                    eff_rate_source,
                    eff_usage_source,
                    1 if is_probe else 0,
                    int(tokens_4d.get("cache_write_long_tokens") or 0),
                ),
            )

        return {
            "requested_model": eff_requested,
            "usage_source": eff_usage_source,
            "is_probe": bool(is_probe),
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
            "rate_source": eff_rate_source,
        }

    def get_deployment_watermarks(
        self,
        path_filter: str = "all",
        allowed_resources: set[str] | None = None,
        window_activity: dict[tuple[str, str], dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Computes live sliding-window RPM & TPM strictly scoped to path_filter & account/subscription."""
        cutoff_15m = (datetime.now(timezone.utc) - timedelta(minutes=15)).replace(microsecond=0).isoformat()
        cutoff_30m = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(microsecond=0).isoformat()
        inc_builtin = path_filter in ("all", "builtin")
        inc_litellm = path_filter in ("all", "external", "litellm")
        inc_newapi = path_filter in ("all", "external", "newapi")
        inc_direct = path_filter in ("all", "direct")

        with self.db.connect() as conn:
            deployments = [dict(r) for r in conn.execute("SELECT * FROM foundry_deployments ORDER BY capacity_tpm_k DESC").fetchall()]
            out: list[dict[str, Any]] = []
            for dep in deployments:
                if allowed_resources is not None and dep["resource_name"] not in allowed_resources:
                    continue

                gw_reqs = 0
                gw_toks = 0
                throttled_429 = 0
                avg_ttft = 0
                if inc_builtin or inc_litellm or inc_newapi:
                    tool_clause = ""
                    if inc_builtin and not inc_litellm and not inc_newapi:
                        tool_clause = "AND client_tool NOT IN ('litellm-proxy', 'newapi-gateway')"
                    elif not inc_builtin and inc_litellm and inc_newapi:
                        tool_clause = "AND client_tool IN ('litellm-proxy', 'newapi-gateway')"
                    elif not inc_builtin and inc_litellm:
                        tool_clause = "AND client_tool = 'litellm-proxy'"
                    elif not inc_builtin and inc_newapi:
                        tool_clause = "AND client_tool = 'newapi-gateway'"
                    stats = conn.execute(
                        f"""
                        SELECT
                            COUNT(*) AS req_count,
                            COALESCE(SUM(total_tokens), 0) AS token_sum,
                            COALESCE(SUM(CASE WHEN status_code = 429 THEN 1 ELSE 0 END), 0) AS throttled_429,
                            COALESCE(AVG(ttft_ms), 0) AS avg_ttft_ms
                        FROM request_ledger
                        WHERE region = ? AND deployment_name = ? AND timestamp >= ? {tool_clause}
                        """,
                        (dep["region"], dep["deployment_name"], cutoff_15m),
                    ).fetchone()
                    gw_reqs = int(stats["req_count"])
                    gw_toks = int(stats["token_sum"])
                    throttled_429 = int(stats["throttled_429"])
                    avg_ttft = int(round(stats["avg_ttft_ms"]))

                d_reqs = 0
                d_toks = 0
                if inc_direct:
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
                    d_reqs = int(direct_stats["d_reqs"])
                    d_toks = int(direct_stats["d_toks"])

                effective_tpm = max(gw_toks, d_toks)
                allocated_tpm = int(dep["capacity_tpm_k"]) * 1000
                effective_rpm = max(gw_reqs, d_reqs)
                allocated_rpm = int(dep["rpm_limit"])
                tpm_pct = round(min(100.0, (effective_tpm / max(1, allocated_tpm)) * 100.0), 1)
                rpm_pct = round(min(100.0, (effective_rpm / max(1, allocated_rpm)) * 100.0), 1)
                act = (window_activity or {}).get((dep["resource_name"], dep["deployment_name"]), {})
                w_calls = int(act.get("calls", 0))
                w_toks = int(act.get("tokens", 0))
                out.append(
                    {
                        **dep,
                        "allocated_tpm": allocated_tpm,
                        "live_tpm": effective_tpm,
                        "tpm_utilization_pct": tpm_pct,
                        "allocated_rpm": allocated_rpm,
                        "live_rpm": effective_rpm,
                        "rpm_utilization_pct": rpm_pct,
                        "throttled_429_count": throttled_429,
                        "avg_ttft_ms": avg_ttft,
                        "window_calls": w_calls,
                        "window_tokens": w_toks,
                    }
                )
            # Active deployments (live_tpm > 0 or window_calls > 0) surface immediately at the top!
            out.sort(
                key=lambda x: (
                    1 if (x["live_tpm"] > 0 or x["window_calls"] > 0) else 0,
                    x["tpm_utilization_pct"],
                    x["window_tokens"],
                    x["allocated_tpm"],
                ),
                reverse=True,
            )
            return out

    @staticmethod
    def _parse_iso_utc(raw: str) -> datetime:
        norm = str(raw or "").strip()
        if norm.endswith("Z"):
            norm = norm[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(norm)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return datetime.now(timezone.utc)

    @staticmethod
    def _classify_alert_path(alert_row: dict[str, Any]) -> str:
        blob = f"{alert_row.get('title', '')} {alert_row.get('detail', '')} {alert_row.get('payload_preview_json', '')}".lower()
        if "litellm" in blob:
            return "litellm"
        if "newapi" in blob or "new-api" in blob:
            return "newapi"
        if "azure_monitor" in blob or "云端直连" in blob:
            return "direct"
        return "builtin"

    def get_pulse_summary(
        self,
        path_filter: str = "all",
        account_id: str | None = None,
        subscription_id: str | None = None,
        window_hours: int = 24,
        step_minutes: int | None = None,
    ) -> dict[str, Any]:
        win_h = max(1, min(8760, int(window_hours)))
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        cutoff_iso = (now_utc - timedelta(hours=win_h)).isoformat()
        allowed_subs = self.db.get_effective_allowed_subscription_ids()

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
                if allowed_subs is not None and r["subscription_id"] not in allowed_subs:
                    continue
                if account_id and r["account_id"] != account_id:
                    continue
                if subscription_id and r["subscription_id"] != subscription_id:
                    continue
                resources.append(r)
                res_by_name[r["name"]] = r

            scoped = bool(account_id or subscription_id or allowed_subs is not None)
            dep_rows_all = [dict(r) for r in conn.execute("SELECT * FROM foundry_deployments").fetchall()]
            gw_nodes = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT * FROM gateway_nodes").fetchall()
            }
            raw_ledger = [
                dict(r)
                for r in conn.execute("SELECT * FROM request_ledger WHERE timestamp >= ?", (cutoff_iso,)).fetchall()
            ]
            raw_direct = [
                dict(r)
                for r in conn.execute("SELECT * FROM cloud_direct_metrics WHERE bucket_timestamp >= ?", (cutoff_iso,)).fetchall()
            ]
            direct_tier_map = {
                r["bucket_id"]: (str(r["service_tier"] or "default"), int(r["max_prompt_tokens"] or 0))
                for r in conn.execute("SELECT bucket_id, service_tier, max_prompt_tokens FROM cloud_direct_bucket_tiers").fetchall()
            }
            raw_alerts = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM alert_events WHERE created_at >= ? AND COALESCE(archived_at, '') = ''",
                    (cutoff_iso,),
                ).fetchall()
            ]

        dep_sku_map = {(d["resource_name"], d["deployment_name"]): str(d.get("sku") or "GlobalStandard") for d in dep_rows_all}
        dep_default_res = {d["deployment_name"]: (d["resource_name"], d["region"]) for d in dep_rows_all}

        # Filter by Account / Subscription scope & normalize external gateway upstream resource mapping
        raw_normalized: list[dict[str, Any]] = []
        for r in raw_ledger:
            r = dict(r)
            if str(r["resource_name"]).startswith("newapi:"):
                nid = str(r["resource_name"]).split("newapi:", 1)[1]
                gn = gw_nodes.get(nid, {})
                gn_up = str(gn.get("upstream_resource_name") or "").strip()
                if gn_up and gn_up in res_by_name:
                    r["resource_name"] = gn_up
                    if gn.get("upstream_region") and gn.get("upstream_region") != "multi-region":
                        r["region"] = gn["upstream_region"]
                elif r["deployment_name"] in dep_default_res:
                    r["resource_name"], r["region"] = dep_default_res[r["deployment_name"]]
            elif r["client_tool"] == "litellm-proxy" and r["resource_name"] not in res_by_name and r["deployment_name"] in dep_default_res:
                r["resource_name"], r["region"] = dep_default_res[r["deployment_name"]]
            elif r["resource_name"] == "litellm-external" and r["deployment_name"] in dep_default_res:
                r["resource_name"], r["region"] = dep_default_res[r["deployment_name"]]

            if scoped and r["resource_name"] not in res_by_name:
                continue
            raw_normalized.append(r)

        # Eliminate 200% Double-Counting when LiteLLM/NewAPI routes via `:8787/v1` (`@gateway-bridge.local`)
        # AND promote any unpolled bridge hops directly into Path 3 / Path 4 (never Path 2 :8787)!
        deduped_normalized = deduplicate_bridge_ledger_rows(raw_normalized)

        ledger_rows: list[dict[str, Any]] = []
        probe_by_path: dict[str, int] = {"direct": 0, "builtin": 0, "litellm": 0, "newapi": 0}
        probe_by_model: dict[str, int] = {}

        for r in deduped_normalized:
            if int(r["status_code"]) < 400 and int(r["total_tokens"]) == 0:
                p_kind = (
                    "litellm"
                    if r["client_tool"] == "litellm-proxy"
                    else ("newapi" if r["client_tool"] == "newapi-gateway" else "builtin")
                )
                probe_by_path[p_kind] += 1
                m_nm = str(r["model_name"])
                probe_by_model[m_nm] = probe_by_model.get(m_nm, 0) + 1
                continue

            resolved_sku = dep_sku_map.get((r["resource_name"], r["deployment_name"]), "GlobalStandard")
            if int(r["status_code"]) < 400:
                c_live = self.calculate_cost(
                    r["model_name"],
                    {
                        "uncached_input_tokens": int(r["uncached_input_tokens"]),
                        "cache_read_tokens": int(r["cache_read_tokens"]),
                        "cache_write_tokens": int(r["cache_write_tokens"]),
                        "cache_write_long_tokens": int(r.get("cache_write_long_tokens") or 0),
                        "output_tokens": int(r["output_tokens"]),
                    },
                    sku=resolved_sku,
                    service_tier=str(r.get("service_tier") or "default"),
                )
                r = {**r, **c_live}
            else:
                info = self.get_model_rates_info(r["model_name"])
                r = {
                    **r,
                    "input_cost_usd": 0.0,
                    "cache_read_cost_usd": 0.0,
                    "cache_write_cost_usd": 0.0,
                    "cache_write_long_cost_usd": 0.0,
                    "output_cost_usd": 0.0,
                    "input_rate_per_1m": info["input_per_1m"],
                    "cache_read_rate_per_1m": info["cache_read_per_1m"],
                    "cache_write_rate_per_1m": info["cache_write_per_1m"],
                    "cache_write_long_rate_per_1m": info["cache_write_long_effective_per_1m"],
                    "output_rate_per_1m": info["output_per_1m"],
                    "rate_source": info["rate_source"],
                }
            ledger_rows.append(r)

        direct_rows = [d for d in raw_direct if (not scoped or d["resource_name"] in res_by_name)]

        # Strict 3-Path Reconciliation: subtract BOTH built-in live upstream calls AND external LiteLLM/NewAPI calls hitting the same Foundry resource & hour!
        live_forwarded_by_key: dict[tuple[str, str, str], dict[str, int]] = {}
        for r in ledger_rows:
            is_live_builtin = str(r.get("prompt_preview") or "").startswith("[Live ")
            is_external_gw = r["client_tool"] in ("litellm-proxy", "newapi-gateway") and r["resource_name"] in res_by_name
            if (is_live_builtin or is_external_gw) and int(r["status_code"]) < 400:
                hr_key = str(r["timestamp"])[:13]
                k = (r["resource_name"], r["deployment_name"], hr_key)
                add_ledger_row_to_direct_dedup(live_forwarded_by_key.setdefault(k, new_direct_dedup_slot()), r)

        net_direct_rows: list[dict[str, Any]] = []
        for d in direct_rows:
            hr_key = str(d["bucket_timestamp"])[:13]
            ded = live_forwarded_by_key.get((d["resource_name"], d["deployment_name"], hr_key))
            nt = net_direct_bucket_tokens(d, ded)
            reqs, p_tok, out_tok = nt["reqs"], nt["prompt"], nt["out"]
            uncached_in, cr_tok, cw_tok, cwl_tok = nt["uncached"], nt["cr"], nt["cw"], nt["cwl"]
            if reqs <= 0 and p_tok <= 0 and out_tok <= 0:
                continue
            if uncached_in + cr_tok + cw_tok + cwl_tok + out_tok <= 0:
                probe_by_path["direct"] += max(1, reqs)
                m_nm_d = str(d["model_name"])
                probe_by_model[m_nm_d] = probe_by_model.get(m_nm_d, 0) + max(1, reqs)
                continue
            d_sku = dep_sku_map.get((d["resource_name"], d["deployment_name"]), "GlobalStandard")
            eff_reqs = max(1, reqs)
            d_tier, d_max_prompt = direct_tier_map.get(d["bucket_id"], ("default", 0))
            cost_calc = self.calculate_cost(
                d["model_name"],
                {
                    "uncached_input_tokens": uncached_in,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": cw_tok,
                    "cache_write_long_tokens": cwl_tok,
                    "output_tokens": out_tok,
                },
                sku=d_sku,
                service_tier=d_tier,
                avg_prompt_per_call=p_tok / eff_reqs,
                max_prompt_per_call=d_max_prompt if d_max_prompt > 0 else None,
                calls_count=eff_reqs,
            )
            net_direct_rows.append(
                {
                    **d,
                    "requests_count": max(1, reqs),
                    "uncached_input_tokens": uncached_in,
                    "cache_read_tokens": cr_tok,
                    "cache_write_tokens": cw_tok,
                    "cache_write_long_tokens": cwl_tok,
                    "output_tokens": out_tok,
                    "total_tokens": uncached_in + cr_tok + cw_tok + cwl_tok + out_tok,
                    **cost_calc,
                }
            )

        builtin_rows = [r for r in ledger_rows if r["client_tool"] not in ("litellm-proxy", "newapi-gateway")]
        litellm_rows = [r for r in ledger_rows if r["client_tool"] == "litellm-proxy"]
        newapi_rows = [r for r in ledger_rows if r["client_tool"] == "newapi-gateway"]
        external_rows = litellm_rows + newapi_rows

        # Always compute 4-Path Source Totals over the active window_hours (Direct / :8787 / LiteLLM / NewAPI!)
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
                    "uncached_input_tokens": 0,
                    "prompt_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "latest_bucket": nd["bucket_timestamp"],
                },
            )
            item["calls"] += nd["requests_count"]
            item["uncached_input_tokens"] += nd["uncached_input_tokens"]
            item["prompt_tokens"] += (
                nd["uncached_input_tokens"] + nd["cache_read_tokens"] + nd["cache_write_tokens"] + nd["cache_write_long_tokens"]
            )
            item["cache_read_tokens"] += nd["cache_read_tokens"]
            item["cache_write_tokens"] += nd["cache_write_tokens"]
            item["cache_write_long_tokens"] += nd["cache_write_long_tokens"]
            item["output_tokens"] += nd["output_tokens"]
            item["total_tokens"] += nd["total_tokens"]
            item["cost_usd"] = round(item["cost_usd"] + nd["cost_usd"], 4)
            if nd["bucket_timestamp"] > item["latest_bucket"]:
                item["latest_bucket"] = nd["bucket_timestamp"]

        direct_by_deployment = sorted(direct_by_dep_map.values(), key=lambda x: (x["cost_usd"], x["total_tokens"]), reverse=True)[:12]

        all_paths_cost = round(
            sum(float(r["cost_usd"]) for r in builtin_rows)
            + sum(float(r["cost_usd"]) for r in external_rows)
            + sum(float(nd["cost_usd"]) for nd in net_direct_rows),
            4,
        )
        all_paths_tokens = (
            sum(int(r["total_tokens"]) for r in builtin_rows)
            + sum(int(r["total_tokens"]) for r in external_rows)
            + sum(int(nd["total_tokens"]) for nd in net_direct_rows)
        )
        all_paths_calls = len(builtin_rows) + len(external_rows) + sum(nd["requests_count"] for nd in net_direct_rows)

        all_empty_probes = sum(probe_by_path.values())
        ext_empty_probes = probe_by_path["litellm"] + probe_by_path["newapi"]

        three_path_sources = {
            "all_combined": {
                "calls": all_paths_calls,
                "empty_probes": all_empty_probes,
                "tokens": all_paths_tokens,
                "cost_usd": all_paths_cost,
            },
            "builtin_gateway": {
                "calls": len(builtin_rows),
                "empty_probes": probe_by_path["builtin"],
                "tokens": sum(int(r["total_tokens"]) for r in builtin_rows),
                "cost_usd": round(sum(float(r["cost_usd"]) for r in builtin_rows), 4),
            },
            "litellm_gateway": {
                "calls": len(litellm_rows),
                "empty_probes": probe_by_path["litellm"],
                "tokens": sum(int(r["total_tokens"]) for r in litellm_rows),
                "cost_usd": round(sum(float(r["cost_usd"]) for r in litellm_rows), 4),
            },
            "newapi_gateway": {
                "calls": len(newapi_rows),
                "empty_probes": probe_by_path["newapi"],
                "tokens": sum(int(r["total_tokens"]) for r in newapi_rows),
                "cost_usd": round(sum(float(r["cost_usd"]) for r in newapi_rows), 4),
            },
            "external_gateways": {
                "calls": len(external_rows),
                "empty_probes": ext_empty_probes,
                "tokens": sum(int(r["total_tokens"]) for r in external_rows),
                "cost_usd": round(sum(float(r["cost_usd"]) for r in external_rows), 4),
            },
            "azure_monitor_direct": {
                "calls": sum(nd["requests_count"] for nd in net_direct_rows),
                "empty_probes": probe_by_path["direct"],
                "prompt_tokens": sum(
                    nd["uncached_input_tokens"] + nd["cache_read_tokens"] + nd["cache_write_tokens"] + nd["cache_write_long_tokens"]
                    for nd in net_direct_rows
                ),
                "cache_read_tokens": sum(nd["cache_read_tokens"] for nd in net_direct_rows),
                "cache_write_tokens": sum(nd["cache_write_tokens"] for nd in net_direct_rows),
                "cache_write_long_tokens": sum(nd["cache_write_long_tokens"] for nd in net_direct_rows),
                "output_tokens": sum(nd["output_tokens"] for nd in net_direct_rows),
                "total_tokens": sum(nd["total_tokens"] for nd in net_direct_rows),
                "cost_usd": round(sum(nd["cost_usd"] for nd in net_direct_rows), 4),
                "by_deployment": direct_by_deployment,
            },
        }

        # Apply active path_filter ("all" | "direct" | "builtin" | "litellm" | "newapi" | "external") strictly across ALL downstream metrics!
        inc_builtin = path_filter in ("all", "builtin")
        inc_litellm = path_filter in ("all", "external", "litellm")
        inc_newapi = path_filter in ("all", "external", "newapi")
        inc_direct = path_filter in ("all", "direct")

        active_ledger = (
            (builtin_rows if inc_builtin else [])
            + (litellm_rows if inc_litellm else [])
            + (newapi_rows if inc_newapi else [])
        )
        active_direct = net_direct_rows if inc_direct else []
        active_alerts = [
            a
            for a in raw_alerts
            if (path_filter == "all")
            or (path_filter == "external" and self._classify_alert_path(a) in ("litellm", "newapi"))
            or (self._classify_alert_path(a) == path_filter)
        ]

        tot_reqs = len(active_ledger) + sum(d["requests_count"] for d in active_direct)
        active_empty_probes = (
            (probe_by_path["builtin"] if inc_builtin else 0)
            + (probe_by_path["litellm"] if inc_litellm else 0)
            + (probe_by_path["newapi"] if inc_newapi else 0)
            + (probe_by_path["direct"] if inc_direct else 0)
        )
        u_in = sum(int(r["uncached_input_tokens"]) for r in active_ledger) + sum(d["uncached_input_tokens"] for d in active_direct)
        c_read = sum(int(r["cache_read_tokens"]) for r in active_ledger) + sum(d["cache_read_tokens"] for d in active_direct)
        c_write = sum(int(r["cache_write_tokens"]) for r in active_ledger) + sum(int(d.get("cache_write_tokens") or 0) for d in active_direct)
        c_write_long = sum(int(r.get("cache_write_long_tokens") or 0) for r in active_ledger) + sum(
            int(d.get("cache_write_long_tokens") or 0) for d in active_direct
        )
        out_toks = sum(int(r["output_tokens"]) for r in active_ledger) + sum(d["output_tokens"] for d in active_direct)
        reas_toks = sum(int(r["reasoning_tokens"]) for r in active_ledger)
        tot_toks = u_in + c_read + c_write + c_write_long + out_toks
        tot_cost = round(sum(float(r["cost_usd"]) for r in active_ledger) + sum(float(d["cost_usd"]) for d in active_direct), 4)
        base_cost = round(sum(float(r["baseline_cost_usd"]) for r in active_ledger) + sum(float(d["baseline_cost_usd"]) for d in active_direct), 4)
        saved_cost = round(max(0.0, base_cost - tot_cost), 4)
        blocked_cnt = sum(1 for r in active_ledger if int(r["status_code"]) >= 400)

        # Track per-deployment window activity so Watermarks sort active models first
        window_dep_activity: dict[tuple[str, str], dict[str, int]] = {}
        for r in active_ledger:
            dk2 = (r["resource_name"], r["deployment_name"])
            slot_act = window_dep_activity.setdefault(dk2, {"calls": 0, "tokens": 0})
            slot_act["calls"] += 1
            slot_act["tokens"] += int(r["total_tokens"])
        for d in active_direct:
            dk2 = (d["resource_name"], d["deployment_name"])
            slot_act = window_dep_activity.setdefault(dk2, {"calls": 0, "tokens": 0})
            slot_act["calls"] += d["requests_count"]
            slot_act["tokens"] += int(d["total_tokens"])

        # Unified Top Callers & Attribution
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

        # Transparent 4D Model Billing & Unit-Price Breakdown
        model_map: dict[str, dict[str, Any]] = {}

        def _ensure_model_slot(m_name: str) -> dict[str, Any]:
            if m_name not in model_map:
                r_info = self.get_model_rates_info(m_name)
                model_map[m_name] = {
                    "model_name": m_name,
                    "deployments_set": set(),
                    "paths_set": set(),
                    "calls": 0,
                    "long_context_calls": 0,
                    "max_single_prompt": 0,
                    "zero_token_calls": 0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_tokens": 0,
                    "total_tokens": 0,
                    "input_cost_usd": 0.0,
                    "cache_read_cost_usd": 0.0,
                    "cache_write_cost_usd": 0.0,
                    "cache_write_long_cost_usd": 0.0,
                    "output_cost_usd": 0.0,
                    "cost_usd": 0.0,
                    "baseline_cost_usd": 0.0,
                    "cache_savings_usd": 0.0,
                    "rates": r_info,
                }
            return model_map[m_name]

        for r in active_ledger:
            mm = _ensure_model_slot(r["model_name"])
            mm["calls"] += 1
            if r.get("is_long_context"):
                mm["long_context_calls"] += 1
            r_single_p = (
                int(r["uncached_input_tokens"])
                + int(r["cache_read_tokens"])
                + int(r["cache_write_tokens"])
                + int(r.get("cache_write_long_tokens") or 0)
            )
            if r_single_p > mm["max_single_prompt"]:
                mm["max_single_prompt"] = r_single_p
            if int(r["total_tokens"]) == 0:
                mm["zero_token_calls"] += 1
            mm["deployments_set"].add(f"{r['resource_name']} ({r['region']})")
            if r["client_tool"] == "litellm-proxy":
                mm["paths_set"].add("litellm")
            elif r["client_tool"] == "newapi-gateway":
                mm["paths_set"].add("newapi")
            else:
                mm["paths_set"].add("builtin")
            mm["uncached_input_tokens"] += int(r["uncached_input_tokens"])
            mm["cache_read_tokens"] += int(r["cache_read_tokens"])
            mm["cache_write_tokens"] += int(r["cache_write_tokens"])
            mm["cache_write_long_tokens"] += int(r.get("cache_write_long_tokens") or 0)
            mm["output_tokens"] += int(r["output_tokens"])
            mm["reasoning_tokens"] += int(r["reasoning_tokens"])
            mm["total_tokens"] += int(r["total_tokens"])
            mm["input_cost_usd"] += float(r["input_cost_usd"])
            mm["cache_read_cost_usd"] += float(r["cache_read_cost_usd"])
            mm["cache_write_cost_usd"] += float(r["cache_write_cost_usd"])
            mm["cache_write_long_cost_usd"] += float(r.get("cache_write_long_cost_usd") or 0.0)
            mm["output_cost_usd"] += float(r["output_cost_usd"])
            mm["cost_usd"] += float(r["cost_usd"])
            mm["baseline_cost_usd"] += float(r["baseline_cost_usd"])
            mm["cache_savings_usd"] += float(r["cache_savings_usd"])

        for d in active_direct:
            mm = _ensure_model_slot(d["model_name"])
            mm["calls"] += d["requests_count"]
            mm["long_context_calls"] += int(d.get("long_context_calls") or 0)
            d_max_p = int(d.get("max_single_prompt_tokens") or 0)
            if d_max_p > mm["max_single_prompt"]:
                mm["max_single_prompt"] = d_max_p
            if int(d["total_tokens"]) == 0:
                mm["zero_token_calls"] += d["requests_count"]
            mm["deployments_set"].add(f"{d['resource_name']} ({d['region']})")
            mm["paths_set"].add("direct")
            mm["uncached_input_tokens"] += int(d["uncached_input_tokens"])
            mm["cache_read_tokens"] += int(d["cache_read_tokens"])
            mm["cache_write_tokens"] += int(d.get("cache_write_tokens") or 0)
            mm["cache_write_long_tokens"] += int(d.get("cache_write_long_tokens") or 0)
            mm["output_tokens"] += int(d["output_tokens"])
            mm["total_tokens"] += int(d["total_tokens"])
            mm["input_cost_usd"] += float(d["input_cost_usd"])
            mm["cache_read_cost_usd"] += float(d["cache_read_cost_usd"])
            mm["cache_write_cost_usd"] += float(d.get("cache_write_cost_usd") or 0.0)
            mm["cache_write_long_cost_usd"] += float(d.get("cache_write_long_cost_usd") or 0.0)
            mm["output_cost_usd"] += float(d["output_cost_usd"])
            mm["cost_usd"] += float(d["cost_usd"])
            mm["baseline_cost_usd"] += float(d["baseline_cost_usd"])
            mm["cache_savings_usd"] += float(d["cache_savings_usd"])

        by_model = []
        for v in model_map.values():
            cliff_tok = int(v["rates"].get("context_cliff_tokens") or 0)
            l_mult = float(v["rates"].get("long_context_multiplier") or 1.0)
            prompt_sum = v["uncached_input_tokens"] + v["cache_read_tokens"] + v["cache_write_tokens"] + v["cache_write_long_tokens"]
            avg_p = int(round(prompt_sum / max(1, v["calls"])))
            peak_p_k = max(1, int(round(v["max_single_prompt"] / 1000.0))) if v["max_single_prompt"] > 0 else 0
            std_calls = max(0, v["calls"] - v["long_context_calls"])
            if v["long_context_calls"] > 0:
                tier_badge = f"⚡ 长程 >{cliff_tok // 1000}K: {v['long_context_calls']}笔 ({l_mult:g}x) · 标准: {std_calls}笔"
            elif cliff_tok > 0:
                tier_badge = (
                    f"标准档 ≤{cliff_tok // 1000}K (长程 0笔 · 单笔最高 {peak_p_k}K)"
                    if peak_p_k > 0
                    else f"标准档 ≤{cliff_tok // 1000}K (长程 0笔)"
                )
            else:
                tier_badge = "统一单价档"
            by_model.append(
                {
                    "model_name": v["model_name"],
                    "deployments": sorted(v["deployments_set"]),
                    "paths": sorted(v["paths_set"]),
                    "calls": v["calls"],
                    "long_context_calls": v["long_context_calls"],
                    "avg_prompt_per_call": avg_p,
                    "pricing_tier_badge": tier_badge,
                    "zero_token_calls": v["zero_token_calls"] + probe_by_model.get(v["model_name"], 0),
                    "uncached_input_tokens": v["uncached_input_tokens"],
                    "cache_read_tokens": v["cache_read_tokens"],
                    "cache_write_tokens": v["cache_write_tokens"],
                    "cache_write_long_tokens": v["cache_write_long_tokens"],
                    "output_tokens": v["output_tokens"],
                    "reasoning_tokens": v["reasoning_tokens"],
                    "total_tokens": v["total_tokens"],
                    "input_cost_usd": round(v["input_cost_usd"], 4),
                    "cache_read_cost_usd": round(v["cache_read_cost_usd"], 4),
                    "cache_write_cost_usd": round(v["cache_write_cost_usd"], 4),
                    "cache_write_long_cost_usd": round(v["cache_write_long_cost_usd"], 4),
                    "output_cost_usd": round(v["output_cost_usd"], 4),
                    "cost_usd": round(v["cost_usd"], 4),
                    "baseline_cost_usd": round(v["baseline_cost_usd"], 4),
                    "cache_savings_usd": round(v["cache_savings_usd"], 4),
                    "rates": v["rates"],
                }
            )
        by_model.sort(key=lambda x: (x["cost_usd"], x["total_tokens"], x["calls"]), reverse=True)
        by_model = by_model[:15]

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

        # Adaptive + User-Selectable Time-Series Buckets (1m, 5m, 15m, 30m, 1h, 6h, 1d, 1w, 1mo across 1h..1y)
        candidate_steps = [1, 5, 15, 30, 60, 360, 1440, 10080, 43200]
        win_mins = win_h * 60
        available_steps = [s for s in candidate_steps if 2 <= ((win_mins + s - 1) // s) <= 180]
        if not available_steps:
            available_steps = [60]

        if step_minutes is not None and int(step_minutes) > 0:
            req_step = int(step_minutes)
            # Clamp to safe bucket count (2..180) so SVG DOM never explodes on large windows
            if ((win_mins + req_step - 1) // req_step) > 180:
                step_mins = available_steps[0]
            elif ((win_mins + req_step - 1) // req_step) < 2:
                step_mins = available_steps[-1]
            else:
                step_mins = req_step
            bucket_cnt = max(2, min(180, (win_mins + step_mins - 1) // step_mins))
        else:
            if win_h <= 1:
                step_mins, bucket_cnt = 15, 4
            elif win_h <= 6:
                step_mins, bucket_cnt = 15, 24
            elif win_h <= 24:
                step_mins, bucket_cnt = 60, 24
            elif win_h <= 168:
                step_mins, bucket_cnt = 360, max(12, min(40, win_mins // 360))
            elif win_h <= 720:
                step_mins, bucket_cnt = 1440, max(7, win_mins // 1440)
            elif win_h <= 2160:
                step_mins, bucket_cnt = 1440, max(14, min(120, win_mins // 1440))
            else:
                step_mins, bucket_cnt = 43200, max(6, min(24, round(win_mins / 43200)))

        epoch_sec = int(now_utc.timestamp())
        step_sec = step_mins * 60
        aligned_now_sec = (epoch_sec // step_sec) * step_sec
        start_bucket_sec = aligned_now_sec - (bucket_cnt - 1) * step_sec

        ts_buckets: list[dict[str, Any]] = []
        for idx in range(bucket_cnt):
            b_sec = start_bucket_sec + idx * step_sec
            dt_b = datetime.fromtimestamp(b_sec, tz=timezone.utc)
            if step_mins >= 43200:
                lbl_utc = dt_b.strftime("%Y-%m")
            elif step_mins >= 1440:
                lbl_utc = dt_b.strftime("%m-%d")
            elif win_h > 24:
                lbl_utc = dt_b.strftime("%m-%d %H:%M")
            else:
                lbl_utc = dt_b.strftime("%H:%M")
            ts_buckets.append(
                {
                    "_start_sec": b_sec,
                    "bucket_iso": dt_b.isoformat(),
                    "hour_key": (
                        dt_b.strftime("%Y-%m-%dT%H:%M")
                        if step_mins < 60
                        else (dt_b.strftime("%Y-%m-%d") if step_mins >= 1440 else dt_b.strftime("%Y-%m-%dT%H"))
                    ),
                    "label": lbl_utc,
                    "direct_calls": 0,
                    "builtin_calls": 0,
                    "litellm_calls": 0,
                    "newapi_calls": 0,
                    "external_calls": 0,
                    "direct_tokens": 0,
                    "builtin_tokens": 0,
                    "litellm_tokens": 0,
                    "newapi_tokens": 0,
                    "external_tokens": 0,
                    "direct_cost_usd": 0.0,
                    "builtin_cost_usd": 0.0,
                    "litellm_cost_usd": 0.0,
                    "newapi_cost_usd": 0.0,
                    "external_cost_usd": 0.0,
                    "uncached_input_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "cache_write_long_tokens": 0,
                    "output_tokens": 0,
                    "input_cost_usd": 0.0,
                    "cache_read_cost_usd": 0.0,
                    "cache_write_cost_usd": 0.0,
                    "cache_write_long_cost_usd": 0.0,
                    "output_cost_usd": 0.0,
                }
            )

        def _assign_bucket(iso_str: str) -> dict[str, Any] | None:
            dt_val = self._parse_iso_utc(iso_str)
            idx = int((int(dt_val.timestamp()) - start_bucket_sec) // step_sec)
            if 0 <= idx < bucket_cnt:
                return ts_buckets[idx]
            return None

        def _acc_4d(b_slot: dict[str, Any], row_obj: dict[str, Any]) -> None:
            b_slot["uncached_input_tokens"] += int(row_obj.get("uncached_input_tokens") or 0)
            b_slot["cache_read_tokens"] += int(row_obj.get("cache_read_tokens") or 0)
            b_slot["cache_write_tokens"] += int(row_obj.get("cache_write_tokens") or 0)
            b_slot["cache_write_long_tokens"] += int(row_obj.get("cache_write_long_tokens") or 0)
            b_slot["output_tokens"] += int(row_obj.get("output_tokens") or 0)
            b_slot["input_cost_usd"] += float(row_obj.get("input_cost_usd") or 0.0)
            b_slot["cache_read_cost_usd"] += float(row_obj.get("cache_read_cost_usd") or 0.0)
            b_slot["cache_write_cost_usd"] += float(row_obj.get("cache_write_cost_usd") or 0.0)
            b_slot["cache_write_long_cost_usd"] += float(row_obj.get("cache_write_long_cost_usd") or 0.0)
            b_slot["output_cost_usd"] += float(row_obj.get("output_cost_usd") or 0.0)

        if inc_builtin:
            for r in builtin_rows:
                b_slot = _assign_bucket(str(r["timestamp"]))
                if b_slot is not None:
                    b_slot["builtin_calls"] += 1
                    b_slot["builtin_tokens"] += int(r["total_tokens"])
                    b_slot["builtin_cost_usd"] += float(r["cost_usd"])
                    _acc_4d(b_slot, r)

        if inc_litellm:
            for r in litellm_rows:
                b_slot = _assign_bucket(str(r["timestamp"]))
                if b_slot is not None:
                    b_slot["litellm_calls"] += 1
                    b_slot["litellm_tokens"] += int(r["total_tokens"])
                    b_slot["litellm_cost_usd"] += float(r["cost_usd"])
                    b_slot["external_calls"] += 1
                    b_slot["external_tokens"] += int(r["total_tokens"])
                    b_slot["external_cost_usd"] += float(r["cost_usd"])
                    _acc_4d(b_slot, r)

        if inc_newapi:
            for r in newapi_rows:
                b_slot = _assign_bucket(str(r["timestamp"]))
                if b_slot is not None:
                    b_slot["newapi_calls"] += 1
                    b_slot["newapi_tokens"] += int(r["total_tokens"])
                    b_slot["newapi_cost_usd"] += float(r["cost_usd"])
                    b_slot["external_calls"] += 1
                    b_slot["external_tokens"] += int(r["total_tokens"])
                    b_slot["external_cost_usd"] += float(r["cost_usd"])
                    _acc_4d(b_slot, r)

        if inc_direct:
            for d in net_direct_rows:
                b_slot = _assign_bucket(str(d["bucket_timestamp"]))
                if b_slot is not None:
                    b_slot["direct_calls"] += d["requests_count"]
                    b_slot["direct_tokens"] += int(d["total_tokens"])
                    b_slot["direct_cost_usd"] += float(d["cost_usd"])
                    _acc_4d(b_slot, d)

        timeseries_24h = []
        peak_tok_b: dict[str, Any] | None = None
        peak_cost_b: dict[str, Any] | None = None
        peak_call_b: dict[str, Any] | None = None

        for b in ts_buckets:
            b.pop("_start_sec", None)
            b["direct_cost_usd"] = round(b["direct_cost_usd"], 4)
            b["builtin_cost_usd"] = round(b["builtin_cost_usd"], 4)
            b["litellm_cost_usd"] = round(b["litellm_cost_usd"], 4)
            b["newapi_cost_usd"] = round(b["newapi_cost_usd"], 4)
            b["external_cost_usd"] = round(b["external_cost_usd"], 4)
            b["input_cost_usd"] = round(b["input_cost_usd"], 4)
            b["cache_read_cost_usd"] = round(b["cache_read_cost_usd"], 4)
            b["cache_write_cost_usd"] = round(b["cache_write_cost_usd"], 4)
            b["cache_write_long_cost_usd"] = round(b["cache_write_long_cost_usd"], 4)
            b["output_cost_usd"] = round(b["output_cost_usd"], 4)
            b["total_calls"] = b["direct_calls"] + b["builtin_calls"] + b["external_calls"]
            b["total_tokens"] = b["direct_tokens"] + b["builtin_tokens"] + b["external_tokens"]
            b["total_cost_usd"] = round(b["direct_cost_usd"] + b["builtin_cost_usd"] + b["external_cost_usd"], 4)
            timeseries_24h.append(b)
            if peak_tok_b is None or b["total_tokens"] >= peak_tok_b["total_tokens"]:
                peak_tok_b = b
            if peak_cost_b is None or b["total_cost_usd"] >= peak_cost_b["total_cost_usd"]:
                peak_cost_b = b
            if peak_call_b is None or b["total_calls"] >= peak_call_b["total_calls"]:
                peak_call_b = b

        timeseries_meta = {
            "window_hours": win_h,
            "step_minutes": step_mins,
            "available_steps": available_steps,
            "direct_min_step_minutes": 15,
            "bucket_count": bucket_cnt,
            "peak_tokens": peak_tok_b["total_tokens"] if peak_tok_b else 0,
            "peak_tokens_iso": peak_tok_b["bucket_iso"] if peak_tok_b and peak_tok_b["total_tokens"] > 0 else None,
            "peak_cost_usd": peak_cost_b["total_cost_usd"] if peak_cost_b else 0.0,
            "peak_cost_iso": peak_cost_b["bucket_iso"] if peak_cost_b and peak_cost_b["total_cost_usd"] > 0 else None,
            "peak_calls": peak_call_b["total_calls"] if peak_call_b else 0,
            "peak_calls_iso": peak_call_b["bucket_iso"] if peak_call_b and peak_call_b["total_calls"] > 0 else None,
            "avg_tokens_per_bucket": round(tot_toks / max(1, bucket_cnt), 1),
            "avg_cost_per_bucket": round(tot_cost / max(1, bucket_cnt), 4),
            "avg_calls_per_bucket": round(tot_reqs / max(1, bucket_cnt), 2),
        }

        # Calculate Static Cloud Asset Security Posture Score (0-100) + actionable findings
        score = 100
        findings: list[dict[str, Any]] = []
        dep_count_by_res: dict[str, int] = {}
        for d_item in dep_rows_all:
            rn_d = str(d_item.get("resource_name") or "")
            dep_count_by_res[rn_d] = dep_count_by_res.get(rn_d, 0) + 1

        for r in resources:
            is_empty_classic_openai = (
                str(r.get("kind") or "AIServices") == "OpenAI"
                and dep_count_by_res.get(r["name"], 0) == 0
            )
            # Do not penalize or raise noisy findings on 0-deployment classic Azure OpenAI shells when local auth is already disabled!
            if not r["diagnostic_logging"] and not is_empty_classic_openai:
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
            if int(r["disable_local_auth"]) == 0 and r["security_mode"] != "entra_rbac":
                kind_tag = " [经典 Azure OpenAI]" if str(r.get("kind") or "") == "OpenAI" else ""
                score -= 4
                findings.append(
                    {
                        "resource_id": r["id"],
                        "resource_name": r["name"],
                        "region": r["region"],
                        "issue": f"{r['name']}{kind_tag} 仍允许静态明文 Key 访问，建议切换至 Entra RBAC 免密或启用自动轮换",
                        "action": "harden_entra_rbac",
                    }
                )

        total_prompt = u_in + c_read + c_write + c_write_long
        cache_hit_rate = round((c_read / max(1, total_prompt)) * 100.0, 1)

        gov_cfg = self.db.get_setting("governance_stage")
        ptu_rate_hr = float(gov_cfg.get("ptu_hourly_rate_usd", 2.00))
        ptu_deps = [
            d
            for d in dep_rows_all
            if (not scoped or d["resource_name"] in res_by_name) and "provisioned" in str(d.get("sku") or "").lower()
        ]
        total_ptu_units = sum(int(d.get("capacity_tpm_k") or 0) for d in ptu_deps)
        ptu_committed_usd = round(total_ptu_units * ptu_rate_hr * win_h, 4)
        ptu_equiv_paygo_usd = round(
            sum(float(r["baseline_cost_usd"]) for r in active_ledger if r.get("rate_source") == "ptu_committed")
            + sum(float(d["baseline_cost_usd"]) for d in active_direct if d.get("rate_source") == "ptu_committed"),
            4,
        )

        return {
            "path_filter": path_filter,
            "window_hours": win_h,
            "governance_stage": gov_cfg,
            "ptu_summary": {
                "ptu_deployments_count": len(ptu_deps),
                "total_ptu_units": total_ptu_units,
                "window_commitment_usd": ptu_committed_usd,
                "equivalent_paygo_value_usd": ptu_equiv_paygo_usd,
                "net_ptu_savings_or_waste_usd": round(ptu_equiv_paygo_usd - ptu_committed_usd, 4),
            },
            "security_score": max(60, score),
            "security_findings": findings,
            "window_24h": {
                "total_requests": tot_reqs,
                "empty_probes_excluded": active_empty_probes,
                "uncached_input_tokens": u_in,
                "cache_read_tokens": c_read,
                "cache_write_tokens": c_write,
                "cache_write_long_tokens": c_write_long,
                "output_tokens": out_toks,
                "reasoning_tokens": reas_toks,
                "total_tokens": tot_toks,
                "cache_hit_rate_pct": cache_hit_rate,
                "total_cost_usd": tot_cost,
                "baseline_cost_usd": base_cost,
                "cache_savings_usd": saved_cost,
                "blocked_or_error_count": blocked_cnt,
                "alerts_triggered": len(active_alerts),
            },
            "three_path_sources": three_path_sources,
            "top_callers": by_caller,
            "by_region": by_region,
            "by_model": by_model,
            "by_account_sub": by_account_sub,
            "timeseries_24h": timeseries_24h,
            "timeseries_meta": timeseries_meta,
            "watermarks": self.get_deployment_watermarks(
                path_filter=path_filter,
                allowed_resources=(set(res_by_name.keys()) if scoped else None),
                window_activity=window_dep_activity,
            ),
        }
