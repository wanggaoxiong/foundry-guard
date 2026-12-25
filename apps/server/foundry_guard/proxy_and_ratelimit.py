from __future__ import annotations

import collections
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .alerts_and_guardrails import AlertAndGuardrailEngine
from .database import Database, utc_now_iso
from .pricing_and_telemetry import TelemetryEngine


_LOG = logging.getLogger("foundry_guard.proxy")

_BASE64_BLOB_RE = re.compile(r"[A-Za-z0-9+/=]{256,}")

DEFAULT_ANTHROPIC_VERSION = "2023-06-01"
_FALSY_HEADER_VALUES = ("", "0", "false", "no", "off")


def _header_flag(request: Request, name: str) -> bool:
    """True when header `name` is present with a non-falsy value (`1`, `true`, `yes`, ...)."""
    return str(request.headers.get(name, "") or "").strip().lower() not in _FALSY_HEADER_VALUES


def _ip_in_cidrs(ip_str: str, cidrs: list[str]) -> bool:
    """Strict CIDR membership: an EMPTY list matches nothing (unlike `_ip_permitted`, where empty means allow-all)."""
    if not cidrs:
        return False
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for entry in cidrs:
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
            continue
    return False


def _parse_forwarded_ip(raw: str) -> str | None:
    """Validates one X-Forwarded-For / CF-Connecting-IP entry (tolerates `ip:port` and `[v6]:port`)."""
    cand = str(raw or "").strip().strip('"')
    if not cand:
        return None
    if cand.startswith("[") and "]" in cand:
        cand = cand[1 : cand.index("]")]
    elif cand.count(":") == 1 and "." in cand:
        cand = cand.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(cand))
    except ValueError:
        return None


def _endpoint_host(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        return (urlsplit(raw).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


class _GuardedStreamingResponse(StreamingResponse):
    """StreamingResponse that ALWAYS runs `on_close` (even if the body iterator never started, e.g. early disconnect)."""

    def __init__(self, *args: Any, on_close: Callable[[], Awaitable[None]] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._fg_on_close = on_close

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._fg_on_close is not None:
                cb, self._fg_on_close = self._fg_on_close, None
                await cb()


def _ip_permitted(client_ip: str, allowlist: list[str]) -> bool:
    if not allowlist:
        return True
    try:
        ip_obj = ipaddress.ip_address(client_ip)
    except ValueError:
        return client_ip in allowlist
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
            if client_ip == clean:
                return True
    return False


def _estimate_prompt_tokens(raw_payload: Any) -> int:
    text = str(raw_payload or "")
    # Strip inline base64 image/file blobs so multimodal tool calls never trigger false 429 TPM throttling
    scrubbed = _BASE64_BLOB_RE.sub("[b64_asset]", text)
    return max(64, len(scrubbed) // 4)


class SlidingWindowRateLimiter:
    """
    Concurrency-safe atomic sliding-window RPM & TPM rate limiter + Pre-Flight Budget Gate per Principal.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, collections.deque[tuple[float, int]]] = {}
        self._inflight_usd: dict[str, float] = {}

    def check_and_consume(self, principal_id: str, rpm_limit: int, tpm_limit: int, est_tokens: int = 200) -> tuple[bool, dict[str, Any]]:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            dq = self._events.setdefault(principal_id, collections.deque())
            while dq and dq[0][0] < cutoff:
                dq.popleft()
            used_reqs = len(dq)
            used_tokens = sum(t for _, t in dq)

            if used_reqs + 1 > rpm_limit:
                return False, {"reason": "rpm_exceeded", "limit": rpm_limit, "current": used_reqs, "retry_after_sec": 10}
            if used_tokens + est_tokens > tpm_limit:
                return False, {"reason": "tpm_exceeded", "limit": tpm_limit, "current": used_tokens, "retry_after_sec": 15}

            dq.append((now, est_tokens))
            return True, {"used_rpm": used_reqs + 1, "used_tpm": used_tokens + est_tokens}

    def reserve_budget(
        self,
        principal_email: str,
        spent_today: float,
        spent_month: float,
        daily_cap: float,
        monthly_cap: float,
        est_cost_usd: float,
    ) -> tuple[bool, str]:
        with self._lock:
            inflight = self._inflight_usd.get(principal_email, 0.0)
            if spent_today + inflight + est_cost_usd > daily_cap and (spent_today + inflight) >= daily_cap * 0.999:
                return False, f"Daily budget cap (${daily_cap:.2f}) reached; resets automatically at UTC 00:00."
            if spent_today + inflight > daily_cap:
                return False, f"Daily budget cap (${daily_cap:.2f}) reached; resets automatically at UTC 00:00."
            if spent_month + inflight > monthly_cap:
                return False, f"Monthly budget cap (${monthly_cap:.2f}) reached."
            self._inflight_usd[principal_email] = inflight + est_cost_usd
            return True, ""

    def release_budget(self, principal_email: str, est_cost_usd: float) -> None:
        with self._lock:
            cur = self._inflight_usd.get(principal_email, 0.0)
            nxt = max(0.0, cur - est_cost_usd)
            if nxt <= 1e-9:
                self._inflight_usd.pop(principal_email, None)
            else:
                self._inflight_usd[principal_email] = nxt


def _as_int(val: Any) -> int:
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return 0


def _sse_delta_chars(evt: dict[str, Any]) -> int:
    """Counts streamed output characters across OpenAI Chat, Responses API and Anthropic Messages delta frames."""
    n = 0
    delta = evt.get("delta")
    if isinstance(delta, str):
        n += len(delta)
    elif isinstance(delta, dict):
        # Anthropic content_block_delta: text_delta.text / thinking_delta.thinking / input_json_delta.partial_json
        for k in ("text", "thinking", "partial_json"):
            v = delta.get(k)
            if isinstance(v, str):
                n += len(v)
    for ch in evt.get("choices") or []:
        if isinstance(ch, dict):
            ch_delta = ch.get("delta") or {}
            if isinstance(ch_delta, dict):
                n += len(str(ch_delta.get("content") or ""))
                n += len(str(ch_delta.get("reasoning_content") or ""))
                for tc in ch_delta.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        n += len(str((tc.get("function") or {}).get("arguments") or ""))
    return n


def _merge_sse_usage(merged: dict[str, Any], evt: dict[str, Any]) -> bool:
    """
    Merges usage from OpenAI Chat (`usage`), Responses (`response.usage`) and Anthropic split frames
    (`message_start.message.usage` + `message_delta.usage`), ignoring null values.
    Returns True when the frame carried a FINAL usage report (anything except Anthropic `message_start`, whose
    `output_tokens` is only a placeholder).
    """
    final_seen = False
    evt_type = str(evt.get("type") or "")
    for u_cand in (
        evt.get("usage"),
        (evt.get("response") or {}).get("usage") if isinstance(evt.get("response"), dict) else None,
        (evt.get("message") or {}).get("usage") if isinstance(evt.get("message"), dict) else None,
    ):
        if isinstance(u_cand, dict) and u_cand:
            merged.update({k: v for k, v in u_cand.items() if v is not None})
            if evt_type != "message_start":
                final_seen = True
    return final_seen


def finalize_stream_usage(
    merged_usage: dict[str, Any],
    delta_chars: int,
    est_prompt_tokens: int,
    *,
    aborted: bool,
    final_usage_seen: bool,
) -> tuple[dict[str, Any], str]:
    """
    Decides the usage dict persisted for a streamed call and its provenance (`upstream` | `estimated` | `missing`):
      - final upstream usage with output tokens                -> upstream
      - usage missing / lacks final output but text streamed   -> estimated (output ~= streamed chars / 4; keeps upstream input fields)
      - usage reported, nothing streamed                       -> upstream (or estimated if the stream was aborted)
      - nothing streamed and no usage                          -> missing ($0)
    Nested upstream fields (Anthropic `cache_creation.ephemeral_5m/1h_input_tokens`, OpenAI `input_tokens_details.*`)
    are passed through untouched so `extract_4d_tokens` can split SHORT vs LONG cache-write tiers at record time.
    """
    usage = {k: v for k, v in (merged_usage or {}).items() if v is not None}
    out_reported = _as_int(usage.get("output_tokens")) or _as_int(usage.get("completion_tokens"))
    in_reported = any(
        _as_int(usage.get(k)) > 0
        for k in ("input_tokens", "prompt_tokens", "uncached_input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )
    if final_usage_seen and out_reported > 0:
        return usage, "upstream"
    if delta_chars > 0:
        est_out = max(1, (int(delta_chars) + 3) // 4)
        if in_reported:
            patched = dict(usage)
            patched["output_tokens"] = max(out_reported, est_out)
            if "completion_tokens" in patched:
                patched["completion_tokens"] = patched["output_tokens"]
            return patched, "estimated"
        return (
            {
                "uncached_input_tokens": int(est_prompt_tokens),
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "cache_write_long_tokens": 0,
                "output_tokens": est_out,
            },
            "estimated",
        )
    if in_reported or out_reported > 0:
        return usage, ("upstream" if (final_usage_seen and not aborted) else "estimated")
    return {}, "missing"


class GovernedInferenceProxy:
    """
    Production Reverse Proxy for Azure Foundry:
      - SHA-256 Virtual Key verification + 24h dual-key rotation grace window
      - Pre-Flight Daily/Monthly Hard Budget Gate + CIDR IP Allowlist + Strict GDPR Region ACLs
      - Cross-Region 429 Auto-Failover & Shared AsyncClient Connection Pool (300s stream timeout)
      - 100% SSE Streaming Usage Accounting (OpenAI Chat, Responses API, Anthropic Claude split frames & aborted stream fallback)
      - Full IDE/SDK Surface: GET /v1/models, POST /v1/responses, POST /v1/chat/completions, POST /v1/embeddings, POST /v1/messages
    """

    def __init__(
        self,
        db: Database,
        telemetry: TelemetryEngine,
        alerts: AlertAndGuardrailEngine,
        token_provider: Any,
        azure_ctl: Any = None,
        sentinel: Any = None,
    ) -> None:
        self.db = db
        self.telemetry = telemetry
        self.alerts = alerts
        self.token_provider = token_provider
        self.azure_ctl = azure_ctl
        self.sentinel = sentinel
        self.limiter = SlidingWindowRateLimiter()
        self._http_client: httpx.AsyncClient | None = None
        self._client_lock = threading.Lock()

    def _get_async_client(self) -> httpx.AsyncClient:
        with self._client_lock:
            if self._http_client is None or self._http_client.is_closed:
                self._http_client = httpx.AsyncClient(
                    timeout=httpx.Timeout(300.0, connect=10.0),
                    limits=httpx.Limits(max_keepalive_connections=32, max_connections=128),
                )
            return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()

    @staticmethod
    def _extract_bearer(request: Request) -> str:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            return auth_header[7:].strip()
        return (request.headers.get("api-key") or request.headers.get("x-api-key") or "").strip()

    @staticmethod
    def _extract_client_ip(request: Request) -> str:
        """
        Client IP resolution that cannot be spoofed by a caller-prepended X-Forwarded-For:
          - Forwarding headers are honoured ONLY when the TCP peer is a trusted proxy (FG_TRUSTED_PROXIES / loopback).
          - Prefer a valid CF-Connecting-IP (set by Cloudflare edge, overwritten on every hop).
          - Otherwise walk X-Forwarded-For from the RIGHT (closest hop first), skipping trusted proxies and invalid
            entries, and return the first untrusted valid IP. Never take the leftmost (client-controlled) entry blindly.
        """
        peer = request.client.host if request.client else "127.0.0.1"
        trusted_raw = os.environ.get("FG_TRUSTED_PROXIES", "127.0.0.1/32,::1/128,172.16.0.0/12")
        trusted_cidrs = [c.strip() for c in trusted_raw.split(",") if c.strip()]

        def _is_trusted(ip_s: str) -> bool:
            return ip_s in ("127.0.0.1", "::1", "testclient") or _ip_in_cidrs(ip_s, trusted_cidrs)

        if not _is_trusted(peer):
            return peer
        cf_ip = _parse_forwarded_ip(request.headers.get("CF-Connecting-IP", ""))
        if cf_ip:
            return cf_ip
        xff_entries = [e for e in request.headers.get("X-Forwarded-For", "").split(",") if e.strip()]
        valid_hops: list[str] = []
        for raw_hop in reversed(xff_entries):
            hop = _parse_forwarded_ip(raw_hop)
            if not hop:
                continue
            valid_hops.append(hop)
            if not _is_trusted(hop):
                return hop
        if valid_hops:
            # Every hop is a trusted internal proxy -> the farthest (leftmost) trusted hop is the real origin
            return valid_hops[-1]
        xri = _parse_forwarded_ip(request.headers.get("X-Real-IP", ""))
        if xri:
            return xri
        return peer

    def _is_demo_sandbox_mode(self) -> bool:
        if os.environ.get("FG_AZURE_MODE") == "twin":
            return True
        conn_cfg = self.db.get_setting("connection_settings")
        return conn_cfg.get("workspace_mode") == "demo_sandbox"

    def _resolve_resource_auth_headers(self, resource_row: dict[str, Any]) -> dict[str, str] | None:
        bearer: str | None = None
        if self.azure_ctl is not None and hasattr(self.azure_ctl, "get_resource_cognitive_token"):
            bearer = self.azure_ctl.get_resource_cognitive_token(resource_row)
        if not bearer:
            bearer = self.token_provider()
        conn_cfg = self.db.get_setting("connection_settings") or {}
        prefer_entra = (
            int(resource_row.get("disable_local_auth") or 0) == 1
            or resource_row.get("security_mode") == "entra_rbac"
            or conn_cfg.get("auth_method") == "managed_identity"
        )
        if bearer and prefer_entra:
            return {"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"}
        if not int(resource_row.get("disable_local_auth") or 0):
            if self.azure_ctl is not None and hasattr(self.azure_ctl, "_fetch_resource_static_key"):
                rk = self.azure_ctl._fetch_resource_static_key(resource_row)
                if rk:
                    return {"api-key": rk, "Content-Type": "application/json"}
            # Env key is scoped to ONE resource: only send it when AZURE_OPENAI_ENDPOINT's host == this resource's host
            # (never leak a static key for resource A to resource B / an arbitrary endpoint).
            env_key = os.environ.get("AZURE_OPENAI_API_KEY", "").strip()
            env_host = _endpoint_host(os.environ.get("AZURE_OPENAI_ENDPOINT", ""))
            res_host = _endpoint_host(str(resource_row.get("endpoint") or ""))
            if env_key and env_host and res_host and env_host == res_host:
                return {"api-key": env_key, "Content-Type": "application/json"}
        if bearer:
            return {"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"}
        return None

    def _build_upstream_target(
        self,
        resource_row: dict[str, Any],
        deployment_name: str,
        wire_api: str,
        legacy_responses_fallback: bool = False,
    ) -> tuple[str, dict[str, str]] | None:
        if self._is_demo_sandbox_mode():
            return None
        endpoint = str(resource_row.get("endpoint") or "").rstrip("/")
        if not endpoint or any(d in endpoint for d in ("foundry-eastus2-prod", "foundry-sweden-hub", "foundry-westus3-research")):
            return None

        headers = self._resolve_resource_auth_headers(resource_row)
        if not headers:
            return None

        if wire_api == "responses":
            if legacy_responses_fallback:
                url = f"{endpoint}/openai/responses?api-version=2025-04-01-preview"
            else:
                url = f"{endpoint}/openai/v1/responses"
        elif wire_api == "embeddings":
            url = f"{endpoint}/openai/deployments/{deployment_name}/embeddings?api-version=2025-04-01-preview"
        elif wire_api == "messages":
            url = f"{endpoint}/anthropic/v1/messages"
        elif endpoint.endswith(".services.ai.azure.com"):
            url = f"{endpoint}/openai/v1/chat/completions"
        else:
            url = f"{endpoint}/openai/deployments/{deployment_name}/chat/completions?api-version=2025-04-01-preview"
        return url, headers

    @staticmethod
    def _with_client_protocol_headers(headers: dict[str, str], request: Request, wire_api: str) -> dict[str, str]:
        """
        Adds client protocol headers that the upstream needs to interpret the body. For Anthropic Messages on Foundry:
        `anthropic-version` (default 2023-06-01) + `anthropic-beta` (when sent). Upstream auth stays server-side:
        client `Authorization` / `api-key` / `x-api-key` are NEVER forwarded.
        """
        out = dict(headers)
        if wire_api in ("messages", "count_tokens"):
            out["anthropic-version"] = (request.headers.get("anthropic-version") or "").strip() or DEFAULT_ANTHROPIC_VERSION
            beta = (request.headers.get("anthropic-beta") or "").strip()
            if beta:
                out["anthropic-beta"] = beta
        return out

    @staticmethod
    def _body_for_target(body: dict[str, Any], upstream_url: str, deployment_name: str) -> dict[str, Any]:
        """`/openai/v1/*`, `/openai/responses` and `/anthropic/v1/*` route by body `model` -> pin it to the chosen deployment."""
        if not deployment_name or "/openai/deployments/" in upstream_url:
            return body
        if body.get("model") == deployment_name:
            return body
        return {**body, "model": deployment_name}

    def _safe_record(self, *, evaluate_alerts: bool = True, **kwargs: Any) -> dict[str, Any] | None:
        """Ledger write that can never turn a successful upstream response into a gateway 5xx."""
        try:
            inv = self.telemetry.record_invocation(**kwargs)
        except Exception:
            _LOG.exception(
                "Ledger write failed (principal=%s deployment=%s status=%s)",
                kwargs.get("principal_email"),
                kwargs.get("deployment_name"),
                kwargs.get("status_code"),
            )
            return None
        if evaluate_alerts:
            try:
                self.alerts.evaluate_post_invocation(inv)
            except Exception:
                _LOG.exception("Post-invocation guardrail evaluation failed for %s", inv.get("id"))
        return inv

    def _resolve_candidate_deployments(
        self,
        *,
        principal: dict[str, Any],
        requested_model: str,
        allowed_models: list[str],
        allowed_regions: list[str],
        allowed_resources: list[str],
        explicit_resource: str,
        target_region: str | None,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], JSONResponse | None, bool]:
        """
        Resolves routable deployments strictly within permitted regions, resources AND models.
        Returns `(cand_deps, res_lookup, error_response, model_filter_blocked)`.
        """
        with self.db.connect() as conn:
            all_matching_deps = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM foundry_deployments WHERE deployment_name = ? OR model_name = ? ORDER BY capacity_tpm_k DESC",
                    (requested_model, requested_model),
                ).fetchall()
            ]
            res_lookup = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM foundry_resources").fetchall()}
        region_filtered = [d for d in all_matching_deps if (not allowed_regions or d["region"] in allowed_regions)]
        if not region_filtered and all_matching_deps and allowed_regions:
            return [], res_lookup, JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "message": f"Model '{requested_model}' is only deployed in '{all_matching_deps[0]['region']}', outside permitted regions {allowed_regions}.",
                        "code": "region_not_permitted",
                    }
                },
            ), False

        cand_deps = [
            d
            for d in region_filtered
            if ("*" in allowed_resources or d["resource_name"] in allowed_resources)
            and (not explicit_resource or d["resource_name"] == explicit_resource)
        ]
        if not cand_deps and region_filtered and "*" not in allowed_resources:
            return [], res_lookup, JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "message": f"Tenant/Resource boundary blocks {principal['email']} from invoking '{requested_model}' on unpermitted Azure resource '{region_filtered[0]['resource_name']}'. Allowed resources: {allowed_resources}",
                        "code": "resource_not_permitted",
                    }
                },
            ), False

        # Least-privilege routing: EVERY routed candidate must itself be granted (by deployment_name or model_name),
        # so a grant on one deployment can never be used to reach a sibling deployment sharing the same model alias.
        if "*" not in allowed_models and cand_deps:
            permitted = [d for d in cand_deps if d["deployment_name"] in allowed_models or d["model_name"] in allowed_models]
            if not permitted:
                return [], res_lookup, JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "message": f"Least-privilege policy blocks {principal['email']} from invoking model '{requested_model}' on any routable deployment. Allowed: {allowed_models}",
                            "code": "model_not_permitted",
                        }
                    },
                ), True
            cand_deps = permitted

        if explicit_resource and not cand_deps:
            return [], res_lookup, JSONResponse(
                status_code=404,
                content={
                    "error": {
                        "message": f"Model '{requested_model}' is not deployed on pinned Foundry resource '{explicit_resource}'.",
                        "code": "model_not_found_on_resource",
                    }
                },
            ), False

        if target_region and cand_deps:
            cand_deps.sort(key=lambda d: 0 if d["region"] == target_region else 1)
        return cand_deps, res_lookup, None, False

    async def handle_list_models(self, request: Request, resource_override: str = "") -> JSONResponse:
        if resource_override != "" and not resource_override.strip():
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Pinned resource name cannot be empty.", "code": "invalid_pinned_resource"}},
            )
        resource_override = resource_override.strip()
        """OpenAI-compatible GET /v1/models endpoint so Cursor, Claude Code, Continue & SDKs never hit SPA HTML."""
        bearer = self._extract_bearer(request)
        principal = self.db.find_principal_by_virtual_key(bearer)
        if not principal or principal["status"] != "active":
            return JSONResponse(
                status_code=401,
                content={"error": {"message": "Valid Foundry Guard Virtual Key required for /v1/models", "code": "invalid_api_key"}},
            )
        allowed_models = json.loads(principal["allowed_models_json"])
        allowed_regions = set(json.loads(principal["allowed_regions_json"]))
        allowed_resources = json.loads(principal.get("allowed_resources_json") or '["*"]')
        if resource_override and "*" not in allowed_resources and resource_override not in allowed_resources:
            return JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "message": f"Resource boundary blocks {principal['email']} from listing models on '{resource_override}'.",
                        "code": "resource_not_permitted",
                    }
                },
            )
        with self.db.connect() as conn:
            deps = [
                dict(r)
                for r in conn.execute("SELECT DISTINCT deployment_name, model_name, resource_name, region, created_at FROM foundry_deployments").fetchall()
            ]
        visible = []
        seen: set[str] = set()
        for d in deps:
            if resource_override and d["resource_name"] != resource_override:
                continue
            if allowed_regions and d["region"] not in allowed_regions:
                continue
            if "*" not in allowed_resources and d["resource_name"] not in allowed_resources:
                continue
            if "*" not in allowed_models and d["deployment_name"] not in allowed_models and d["model_name"] not in allowed_models:
                continue
            if d["deployment_name"] in seen:
                continue
            seen.add(d["deployment_name"])
            visible.append(
                {
                    "id": d["deployment_name"],
                    "object": "model",
                    "created": 1760000000,
                    "owned_by": f"azure-foundry:{d['resource_name']}:{d['region']}",
                }
            )
        return JSONResponse(content={"object": "list", "data": visible})

    async def handle_request(self, request: Request, wire_api: str, resource_override: str = "") -> JSONResponse | StreamingResponse:
        """
        Single governed data-plane entry point for `/v1/*`, `/res/{name}/v1/*` and (v6.6) `/anthropic/v1/messages`
        aliases. Behaviour depends ONLY on `wire_api` + `resource_override`, never on the literal request path.
        """
        if resource_override != "" and not resource_override.strip():
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "Pinned resource name cannot be empty.", "code": "invalid_pinned_resource"}},
            )
        pinned_url_resource = resource_override.strip()
        t0 = time.perf_counter()
        bearer = self._extract_bearer(request)
        client_ip = self._extract_client_ip(request)
        user_agent = request.headers.get("User-Agent", "openai-sdk")
        endpoint_path = request.url.path
        # X-FG-Probe: synthetic health/acceptance traffic. Still REAL spend (counted in budgets); display/analytics flag only.
        is_probe = _header_flag(request, "X-FG-Probe")
        # X-FG-Dry-Run: NEVER call upstream; serve the governed sandbox/synthetic response and mark the row simulated.
        dry_run_hdr = _header_flag(request, "X-FG-Dry-Run")

        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        raw_model_field = str(body.get("model", "text-embedding-3-small" if wire_api == "embeddings" else "gpt-5.4")).strip()
        explicit_resource = pinned_url_resource or request.headers.get("X-Foundry-Resource", "").strip()
        if raw_model_field.startswith(("openai/", "azure/", "anthropic/")):
            raw_model_field = raw_model_field.split("/", 1)[1]
        elif "/" in raw_model_field:
            cand_prefix, cand_rest = raw_model_field.split("/", 1)
            with self.db.connect() as conn:
                has_pref_res = conn.execute("SELECT 1 FROM foundry_resources WHERE name = ?", (cand_prefix,)).fetchone()
            if has_pref_res:
                if pinned_url_resource and cand_prefix != pinned_url_resource:
                    return JSONResponse(
                        status_code=403,
                        content={
                            "error": {
                                "message": f"Model resource prefix '{cand_prefix}' conflicts with URL-pinned resource '{pinned_url_resource}'.",
                                "code": "pinned_resource_mismatch",
                            }
                        },
                    )
                explicit_resource = cand_prefix
                raw_model_field = cand_rest
                body["model"] = raw_model_field
        requested_model = raw_model_field
        # The client's ORIGINAL requested model (persisted as ledger `requested_model`, even after economy fallback)
        client_requested_model = raw_model_field
        is_stream = bool(body.get("stream", False)) and wire_api != "embeddings"
        target_region = request.headers.get("X-Foundry-Region")

        def _rec(**kw: Any) -> dict[str, Any] | None:
            base: dict[str, Any] = {
                "client_ip": client_ip,
                "geo_location": None,
                "user_agent": user_agent,
                "wire_api": wire_api,
                "requested_model": client_requested_model,
                "is_probe": is_probe,
            }
            base.update(kw)
            return self._safe_record(**base)

        # Resolve the VK FIRST so IP-level Sentinel countermeasures never trap a valid, active (non-frozen) employee key
        # that merely shares an egress IP (corporate NAT / Cloudflare / CGNAT) with an attacker.
        principal = self.db.find_principal_by_virtual_key(bearer) if bearer else None
        principal_exp = str((principal or {}).get("expires_at") or "").strip()
        vk_is_active_principal = bool(
            principal and principal.get("status") == "active" and not (principal_exp and principal_exp <= utc_now_iso())
        )

        # Sentinel L1 Pre-Auth Interception: Canary Trap Keys (`fg-vk-canary-*`) always; IP Tarpit / Quarantine only for non-principals
        if self.sentinel is not None:
            early_intercept = self.sentinel.maybe_intercept_with_countermeasure(
                client_ip=client_ip,
                bearer=bearer,
                principal_email="",
                endpoint=endpoint_path,
                user_agent=user_agent,
                requested_model=requested_model,
                wire_api=wire_api,
                is_stream=is_stream,
                check_ip_countermeasures=not vk_is_active_principal,
            )
            if early_intercept is not None:
                return early_intercept
            if vk_is_active_principal and hasattr(self.sentinel, "note_ip_countermeasure_bypass"):
                try:
                    self.sentinel.note_ip_countermeasure_bypass(
                        client_ip=client_ip,
                        principal_email=str(principal["email"]),
                        endpoint=endpoint_path,
                        user_agent=user_agent,
                    )
                except Exception:
                    _LOG.debug("Sentinel bypass audit failed", exc_info=True)

        if not principal:
            if self.sentinel is not None:
                self.sentinel.observe_auth_failure(client_ip, endpoint_path, user_agent, bearer[:12])
            _rec(
                principal_email="unknown-caller",
                team="Unauthenticated",
                auth_mode="unknown",
                region=target_region or "eastus2",
                resource_name="blocked-at-gateway",
                deployment_name=requested_model,
                model_name=requested_model,
                status_code=401,
                ttft_ms=5,
                latency_ms=8,
                usage={},
                prompt_preview="[Blocked: Invalid or Unknown Virtual Key]",
            )
            return JSONResponse(
                status_code=401,
                content={"error": {"message": "Invalid or missing Foundry Guard Virtual Key", "code": "invalid_api_key"}},
            )

        if principal["status"] != "active":
            err_code = "account_offboarded" if principal["status"] == "offboarded" else "principal_frozen"
            _rec(
                principal_email=principal["email"],
                team=principal["team"],
                auth_mode=principal["auth_mode"],
                region=target_region or "eastus2",
                resource_name="blocked-by-killswitch",
                deployment_name=requested_model,
                model_name=requested_model,
                status_code=403,
                ttft_ms=4,
                latency_ms=7,
                usage={},
                prompt_preview=f"[Blocked: Principal {principal['status']}]",
            )
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"Principal {principal['email']} is {principal['status']} by Foundry Guard JML policy.", "code": err_code}},
            )

        exp_ttl = str(principal.get("expires_at") or "").strip()
        if exp_ttl and exp_ttl <= utc_now_iso():
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"Temporary access lease for {principal['email']} expired at {exp_ttl}; contact IT Admin to renew.", "code": "account_expired"}},
            )

        # Sentinel Post-Auth Inspection: Principal-scoped Tarpit + Prompt-Injection / Distillation Sweep Detection
        if self.sentinel is not None:
            p_intercept = self.sentinel.maybe_intercept_with_countermeasure(
                client_ip=client_ip,
                bearer=bearer,
                principal_email=str(principal["email"]),
                endpoint=endpoint_path,
                user_agent=user_agent,
                requested_model=requested_model,
                wire_api=wire_api,
                is_stream=is_stream,
                check_ip_countermeasures=False,
            )
            if p_intercept is not None:
                return p_intercept
            self.sentinel.inspect_inference_metadata(
                client_ip=client_ip,
                principal_email=str(principal["email"]),
                endpoint=endpoint_path,
                user_agent=user_agent,
                requested_model=requested_model,
                body=body,
            )

        # Enforce Principal CIDR / IP Allowlist when configured
        allowed_ips = json.loads(principal["allowed_ips_json"] or "[]")
        if allowed_ips and not _ip_permitted(client_ip, allowed_ips):
            _rec(
                evaluate_alerts=False,
                principal_email=principal["email"],
                team=principal["team"],
                auth_mode=principal["auth_mode"],
                region=target_region or "eastus2",
                resource_name="ip-allowlist-guard",
                deployment_name=requested_model,
                model_name=requested_model,
                status_code=403,
                ttft_ms=4,
                latency_ms=6,
                usage={},
                prompt_preview=f"[Blocked: Client IP {client_ip} outside allowlist]",
            )
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"Client IP {client_ip} is not in allowed_ips for {principal['email']}.", "code": "ip_not_permitted"}},
            )

        allowed_models = json.loads(principal["allowed_models_json"])
        allowed_regions = json.loads(principal["allowed_regions_json"])
        allowed_resources = json.loads(principal.get("allowed_resources_json") or '["*"]')

        if explicit_resource and "*" not in allowed_resources and explicit_resource not in allowed_resources:
            _rec(
                principal_email=principal["email"],
                team=principal["team"],
                auth_mode=principal["auth_mode"],
                region=target_region or (allowed_regions[0] if allowed_regions else "eastus2"),
                resource_name="resource-isolation-guard",
                deployment_name=requested_model,
                model_name=requested_model,
                status_code=403,
                ttft_ms=4,
                latency_ms=7,
                usage={},
                prompt_preview=f"[Blocked: Resource {explicit_resource} outside allowed_resources for {principal['email']}]",
            )
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"Tenant/Resource isolation blocks {principal['email']} from accessing Foundry resource '{explicit_resource}'.", "code": "resource_not_permitted"}},
            )

        model_permitted = "*" in allowed_models or requested_model in allowed_models
        if not model_permitted:
            # Alias grant: permitted when ANY deployment matching the requested name is itself granted (by deployment or
            # model name). Routing below is then restricted to exactly those granted deployments.
            with self.db.connect() as conn:
                dep_alias_rows = conn.execute(
                    "SELECT model_name, deployment_name FROM foundry_deployments WHERE deployment_name = ? OR model_name = ?",
                    (requested_model, requested_model),
                ).fetchall()
            if any(r["model_name"] in allowed_models or r["deployment_name"] in allowed_models for r in dep_alias_rows):
                model_permitted = True

        if not model_permitted:
            _rec(
                principal_email=principal["email"],
                team=principal["team"],
                auth_mode=principal["auth_mode"],
                region=target_region or (allowed_regions[0] if allowed_regions else "eastus2"),
                resource_name="least-privilege-guard",
                deployment_name=requested_model,
                model_name=requested_model,
                status_code=403,
                ttft_ms=5,
                latency_ms=9,
                usage={},
                prompt_preview=f"[Blocked: Model {requested_model} not granted to {principal['email']}]",
            )
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"Least-privilege policy blocks {principal['email']} from invoking model '{requested_model}'. Allowed: {allowed_models}", "code": "model_not_permitted"}},
            )

        # Enforce Explicit X-Foundry-Region GDPR Boundary
        if target_region and allowed_regions and target_region not in allowed_regions:
            return JSONResponse(
                status_code=403,
                content={"error": {"message": f"Region '{target_region}' is outside permitted regions {allowed_regions}.", "code": "region_not_permitted"}},
            )

        # Pre-Request Hard Daily & Monthly Budget Gate (Atomic + Auto-Reset at UTC 00:00)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        exceeded_until = str(principal.get("budget_exceeded_until") or "")
        has_fallback_mdl = bool(str(principal.get("economy_fallback_model") or "").strip())
        if exceeded_until and exceeded_until > now_iso and not has_fallback_mdl:
            return JSONResponse(
                status_code=429,
                content={"error": {"message": f"Daily budget cap reached for {principal['email']}; automatically resets at {exceeded_until}.", "code": "budget_exceeded"}},
            )

        prompt_payload = body.get("input") or body.get("messages") or ""
        est_tokens = _estimate_prompt_tokens(prompt_payload)
        max_ctx_cap = int(principal.get("max_context_tokens") or 0)
        if max_ctx_cap > 0 and est_tokens > max_ctx_cap:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": f"Prompt estimated at {est_tokens} tokens exceeds role policy cap ({max_ctx_cap} tokens) to prevent long-context cliff billing.",
                        "code": "context_length_exceeded_by_policy",
                    }
                },
            )

        in_r, _, _, out_r = self.telemetry.get_model_rates(requested_model)
        est_req_cost = (est_tokens * in_r + 120 * out_r) / 1_000_000.0

        utc_today = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        utc_month = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        team_name = str(principal.get("team") or "Engineering")
        with self.db.connect() as conn:
            spent_today = float(
                conn.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE principal_email = ? AND timestamp >= ? AND status_code < 400",
                    (principal["email"], utc_today),
                ).fetchone()["s"]
            )
            spent_month = float(
                conn.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE principal_email = ? AND timestamp >= ? AND status_code < 400",
                    (principal["email"], utc_month),
                ).fetchone()["s"]
            )
            burst_add = float(
                conn.execute(
                    "SELECT COALESCE(SUM(requested_usd), 0.0) AS b FROM burst_grants WHERE principal_id = ? AND status = 'approved' AND expires_at > ?",
                    (principal["id"], now_iso),
                ).fetchone()["b"]
            )
            tq_row = conn.execute("SELECT monthly_budget_usd FROM team_quotas WHERE team = ? LIMIT 1", (team_name,)).fetchone()
            team_spent_m = (
                float(
                    conn.execute(
                        "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE team = ? AND timestamp >= ? AND status_code < 400",
                        (team_name, utc_month),
                    ).fetchone()["s"]
                )
                if tq_row
                else 0.0
            )

        if tq_row and (team_spent_m + est_req_cost) > float(tq_row["monthly_budget_usd"]):
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "message": f"Team '{team_name}' monthly quota (${tq_row['monthly_budget_usd']:.2f}) reached.",
                        "code": "team_budget_exceeded",
                    }
                },
            )

        daily_cap = float(principal.get("daily_budget_usd") or 25.0) + burst_add
        monthly_cap = float(principal.get("monthly_budget_usd") or max(daily_cap * 20.0, 500.0)) + burst_add
        budget_extra_hdrs: dict[str, str] = {"X-FG-Config-Revision": str(int(principal.get("policy_revision") or 1))}
        if daily_cap > 0 and spent_today >= 0.80 * daily_cap:
            budget_extra_hdrs["X-FG-Budget-Warn"] = "80pct"

        # Exactly ONE release per SUCCESSFUL reservation (per-request flag), performed when the request finishes:
        # non-stream -> outer `finally`; stream -> the SSE generator `finally` (or the guarded response's close hook).
        reservation = {"active": False}
        principal_email_key = str(principal["email"])

        def _release_reservation() -> None:
            if reservation["active"]:
                reservation["active"] = False
                self.limiter.release_budget(principal_email_key, est_req_cost)

        ok_budget, budget_msg = self.limiter.reserve_budget(
            principal["email"], spent_today, spent_month, daily_cap, monthly_cap, est_req_cost
        )
        if ok_budget:
            reservation["active"] = True
        else:
            fallback_mdl = str(principal.get("economy_fallback_model") or "").strip()
            resolved_fb = ""
            if fallback_mdl and spent_today < (daily_cap * 1.50):
                with self.db.connect() as conn:
                    dep_names = [
                        str(r["deployment_name"])
                        for r in conn.execute("SELECT deployment_name FROM foundry_deployments WHERE status = 'Succeeded'").fetchall()
                    ]
                if fallback_mdl in dep_names and ("*" in allowed_models or fallback_mdl in allowed_models):
                    resolved_fb = fallback_mdl
                else:
                    for dn in dep_names:
                        if any(k in dn.lower() for k in ("mini", "nano", "chat")) and ("*" in allowed_models or dn in allowed_models):
                            resolved_fb = dn
                            break
            if resolved_fb and resolved_fb != requested_model:
                # Economy fallback proceeds WITHOUT a reservation -> nothing to release later.
                orig_model = requested_model
                requested_model = resolved_fb
                body["model"] = resolved_fb
                budget_extra_hdrs["X-FG-Budget-Fallback"] = f"{orig_model}->{resolved_fb}"
            else:
                _rec(
                    evaluate_alerts=False,
                    principal_email=principal["email"],
                    team=principal["team"],
                    auth_mode=principal["auth_mode"],
                    region=target_region or (allowed_regions[0] if allowed_regions else "eastus2"),
                    resource_name="budget-guard",
                    deployment_name=requested_model,
                    model_name=requested_model,
                    status_code=429,
                    ttft_ms=3,
                    latency_ms=5,
                    usage={},
                    prompt_preview=f"[Blocked 429: {budget_msg}]",
                )
                return JSONResponse(
                    status_code=429,
                    headers=budget_extra_hdrs,
                    content={"error": {"message": f"{budget_msg} (You can request a temporary Burst Grant in /?portal=me)", "code": "budget_exceeded"}},
                )

        stream_handoff = False
        try:
            # Atomic Sliding-Window Rate Limit Check
            allowed_rate, rate_meta = self.limiter.check_and_consume(
                principal["id"], int(principal["rpm_limit"]), int(principal["tpm_limit"]), est_tokens=est_tokens
            )
            if not allowed_rate:
                _rec(
                    evaluate_alerts=False,
                    principal_email=principal["email"],
                    team=principal["team"],
                    auth_mode=principal["auth_mode"],
                    region=target_region or "eastus2",
                    resource_name="rate-limiter-guard",
                    deployment_name=requested_model,
                    model_name=requested_model,
                    status_code=429,
                    ttft_ms=3,
                    latency_ms=5,
                    usage={},
                    prompt_preview=f"[Throttled 429: {rate_meta['reason']}]",
                )
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(rate_meta["retry_after_sec"])},
                    content={"error": {"message": f"Rate limit exceeded ({rate_meta['reason']}: limit={rate_meta['limit']})", "code": "rate_limit_exceeded"}},
                )

            # Enforce explicit resource ACL FIRST (prevents cross-resource enumeration even when model isn't deployed on the other resource!)
            if explicit_resource and "*" not in allowed_resources and explicit_resource not in allowed_resources:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "message": f"Tenant/Resource boundary blocks {principal['email']} from invoking pinned Azure resource '{explicit_resource}'. Allowed resources: {allowed_resources}",
                            "code": "resource_not_permitted",
                        }
                    },
                )

            # Resolve Candidate Deployments Strictly Within Permitted Regions, Resources AND Models (Zero Cross-Tenant Bleed!)
            cand_deps, res_lookup, cand_err, model_filter_blocked = self._resolve_candidate_deployments(
                principal=principal,
                requested_model=requested_model,
                allowed_models=allowed_models,
                allowed_regions=allowed_regions,
                allowed_resources=allowed_resources,
                explicit_resource=explicit_resource,
                target_region=target_region,
            )
            if cand_err is not None:
                if model_filter_blocked:
                    _rec(
                        principal_email=principal["email"],
                        team=principal["team"],
                        auth_mode=principal["auth_mode"],
                        region=target_region or (allowed_regions[0] if allowed_regions else "eastus2"),
                        resource_name="least-privilege-guard",
                        deployment_name=requested_model,
                        model_name=requested_model,
                        status_code=403,
                        ttft_ms=5,
                        latency_ms=9,
                        usage={},
                        prompt_preview=f"[Blocked: No granted deployment routes {requested_model} for {principal['email']}]",
                    )
                return cand_err

            primary_dep = cand_deps[0] if cand_deps else None
            resolved_region = primary_dep["region"] if primary_dep else (target_region or (allowed_regions[0] if allowed_regions else "eastus2"))
            resolved_resource = primary_dep["resource_name"] if primary_dep else "foundry-eastus2-prod"
            resolved_model = primary_dep["model_name"] if primary_dep else requested_model
            # The deployment we ACTUALLY route to (persisted as ledger `deployment_name`; updated on failover)
            routed_deployment = primary_dep["deployment_name"] if primary_dep else requested_model
            res_row = res_lookup.get(primary_dep["resource_id"], {}) if primary_dep else {}

            is_demo = self._is_demo_sandbox_mode()
            upstream = (
                self._build_upstream_target(res_row, routed_deployment, wire_api)
                if (res_row and not dry_run_hdr)
                else None
            )

            # Strict Live Honesty: in azure_live mode (unless X-FG-Dry-Run), NEVER silently return fake twin text!
            if not is_demo and not dry_run_hdr and upstream is None:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": {
                            "message": f"Live Azure Foundry upstream credentials or deployment '{requested_model}' unavailable in permitted regions {allowed_regions}. Sync Azure inventory or switch to Demo Sandbox.",
                            "code": "upstream_credentials_unavailable",
                        }
                    },
                )

            # Real Upstream Forwarding (with Cross-Region 429/503 Failover & 100% SSE Token Accounting)
            if upstream is not None:
                client = self._get_async_client()
                upstream_url = upstream[0]
                upstream_headers = self._with_client_protocol_headers(upstream[1], request, wire_api)

                if is_stream:
                    if wire_api == "chat":
                        body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}

                    try:
                        # Pre-flight stream open so upstream 401/429/500 errors return real HTTP status codes (and failover on 429!)
                        req_stream = client.build_request(
                            "POST", upstream_url, headers=upstream_headers, json=self._body_for_target(body, upstream_url, routed_deployment)
                        )
                        resp = await client.send(req_stream, stream=True)

                        # Dual-Path Responses API Fallback for preview Azure deployments (`/openai/v1/responses` -> `/openai/responses?api-version=2025-04-01-preview`)
                        if wire_api == "responses" and resp.status_code in (400, 404):
                            peek_err = (await resp.aread()).decode("utf-8", errors="ignore")
                            await resp.aclose()
                            if resp.status_code == 404 or "OperationNotSupported" in peek_err or "Resource not found" in peek_err:
                                fb_up = self._build_upstream_target(res_row, routed_deployment, "responses", legacy_responses_fallback=True)
                                if fb_up is not None:
                                    req_stream_fb = client.build_request(
                                        "POST",
                                        fb_up[0],
                                        headers=self._with_client_protocol_headers(fb_up[1], request, wire_api),
                                        json=self._body_for_target(body, fb_up[0], routed_deployment),
                                    )
                                    resp = await client.send(req_stream_fb, stream=True)
                            else:
                                try:
                                    err_j0 = json.loads(peek_err)
                                except Exception:
                                    err_j0 = {"error": {"message": peek_err[:300]}}
                                return JSONResponse(status_code=resp.status_code, content=err_j0)

                        if resp.status_code in (429, 503) and len(cand_deps) > 1:
                            alt_dep = cand_deps[1]
                            alt_res = res_lookup.get(alt_dep["resource_id"], {})
                            alt_up = self._build_upstream_target(alt_res, alt_dep["deployment_name"], wire_api)
                            if alt_up is not None:
                                await resp.aclose()
                                resolved_region = alt_dep["region"]
                                resolved_resource = alt_dep["resource_name"]
                                resolved_model = alt_dep["model_name"]
                                routed_deployment = alt_dep["deployment_name"]
                                req_stream2 = client.build_request(
                                    "POST",
                                    alt_up[0],
                                    headers=self._with_client_protocol_headers(alt_up[1], request, wire_api),
                                    json=self._body_for_target(body, alt_up[0], routed_deployment),
                                )
                                resp = await client.send(req_stream2, stream=True)
                    except httpx.HTTPError as exc:
                        elapsed_ms = max(20, int((time.perf_counter() - t0) * 1000))
                        _rec(
                            evaluate_alerts=False,
                            principal_email=principal["email"],
                            team=principal["team"],
                            auth_mode=principal["auth_mode"],
                            region=resolved_region,
                            resource_name=resolved_resource,
                            deployment_name=routed_deployment,
                            model_name=resolved_model,
                            status_code=502,
                            ttft_ms=elapsed_ms,
                            latency_ms=elapsed_ms,
                            usage={},
                            prompt_preview=f"[Live Upstream 502 Error: {exc.__class__.__name__}]",
                        )
                        return JSONResponse(status_code=502, content={"error": {"message": f"Upstream Azure Foundry error: {exc}", "code": "upstream_error"}})

                    if resp.status_code >= 400:
                        err_bytes = await resp.aread()
                        try:
                            await resp.aclose()
                        except Exception:
                            pass
                        elapsed_ms = max(15, int((time.perf_counter() - t0) * 1000))
                        try:
                            err_json = json.loads(err_bytes.decode("utf-8", errors="replace"))
                        except Exception:
                            err_json = {"error": {"message": err_bytes.decode("utf-8", errors="replace")[:300]}}
                        _rec(
                            principal_email=principal["email"],
                            team=principal["team"],
                            auth_mode=principal["auth_mode"],
                            region=resolved_region,
                            resource_name=resolved_resource,
                            deployment_name=routed_deployment,
                            model_name=resolved_model,
                            status_code=resp.status_code,
                            ttft_ms=elapsed_ms,
                            latency_ms=elapsed_ms,
                            usage={},
                            prompt_preview=f"[Live Upstream Error HTTP {resp.status_code}]",
                        )
                        return JSONResponse(status_code=resp.status_code, content=err_json)

                    upstream_resp = resp
                    s_region, s_resource, s_model, s_dep = resolved_region, resolved_resource, resolved_model, routed_deployment
                    # Shared accounting state: survives even if the generator is never started / never finalized.
                    st: dict[str, Any] = {
                        "merged": {},
                        "delta_chars": 0,
                        "final_usage_seen": False,
                        "ttft": None,
                        "written": False,
                    }

                    def _finish_stream(aborted: bool) -> None:
                        # 1) ledger row FIRST (synchronous; must not depend on awaiting the upstream close)
                        if not st["written"]:
                            st["written"] = True
                            total_ms = max(20, int((time.perf_counter() - t0) * 1000))
                            usage_final, usage_src = finalize_stream_usage(
                                st["merged"],
                                int(st["delta_chars"]),
                                est_tokens,
                                aborted=aborted,
                                final_usage_seen=bool(st["final_usage_seen"]),
                            )
                            if usage_src == "estimated":
                                tag = "[Live Aborted Stream Estimated]" if aborted else "[Live Streamed Azure Foundry Inference · usage estimated]"
                            elif usage_src == "missing":
                                tag = "[Live Stream Closed Without Usage]"
                            else:
                                tag = "[Live Streamed Azure Foundry Inference]"
                            _rec(
                                principal_email=principal["email"],
                                team=principal["team"],
                                auth_mode=principal["auth_mode"],
                                region=s_region,
                                resource_name=s_resource,
                                deployment_name=s_dep,
                                model_name=s_model,
                                status_code=upstream_resp.status_code,
                                ttft_ms=st["ttft"] or total_ms,
                                latency_ms=total_ms,
                                usage=usage_final,
                                usage_source=usage_src,
                                prompt_preview=tag,
                            )
                        # 2) exactly-once budget reservation release
                        _release_reservation()

                    async def _sse_generator() -> AsyncIterator[bytes]:
                        stream_aborted = False
                        try:
                            async for line in upstream_resp.aiter_lines():
                                if st["ttft"] is None and line:
                                    st["ttft"] = max(10, int((time.perf_counter() - t0) * 1000))
                                if line.startswith("data:"):
                                    payload_txt = line[5:].strip()
                                    if payload_txt and payload_txt != "[DONE]":
                                        try:
                                            evt = json.loads(payload_txt)
                                            if isinstance(evt, dict):
                                                st["delta_chars"] += _sse_delta_chars(evt)
                                                if _merge_sse_usage(st["merged"], evt):
                                                    st["final_usage_seen"] = True
                                        except Exception:
                                            pass
                                yield (line + "\n").encode("utf-8")
                        except BaseException:
                            stream_aborted = True
                            raise
                        finally:
                            _finish_stream(stream_aborted)
                            try:
                                await upstream_resp.aclose()
                            except Exception:
                                pass

                    async def _on_stream_close() -> None:
                        # Body iterator never started or was abandoned mid-flight (client disconnect): account once, release once.
                        _finish_stream(True)
                        try:
                            await upstream_resp.aclose()
                        except Exception:
                            pass

                    stream_handoff = True
                    return _GuardedStreamingResponse(
                        _sse_generator(),
                        media_type="text/event-stream",
                        headers={
                            "X-Foundry-Resource": s_resource,
                            "X-Foundry-Region": s_region,
                            "Cache-Control": "no-cache, no-transform",
                            "X-Accel-Buffering": "no",
                            **budget_extra_hdrs,
                        },
                        on_close=_on_stream_close,
                    )

                # Non-streaming real upstream request (with max_completion_tokens normalization, Chat->Responses bridge & Cross-Region 429/503 Failover)
                bridge_result: tuple[dict[str, Any], dict[str, Any]] | None = None
                try:
                    req_body = dict(body)
                    if wire_api == "chat" and "max_tokens" in req_body and "max_completion_tokens" not in req_body:
                        m_low = resolved_model.lower()
                        if any(k in m_low for k in ("gpt-5", "gpt-6", "o1", "o3", "o4", "sol", "astra", "terra", "luna")):
                            req_body["max_completion_tokens"] = req_body.pop("max_tokens")

                    routed_res_row = res_row
                    resp = await client.post(
                        upstream_url, headers=upstream_headers, json=self._body_for_target(req_body, upstream_url, routed_deployment)
                    )
                    if wire_api == "responses" and resp.status_code in (400, 404) and (
                        resp.status_code == 404 or "OperationNotSupported" in resp.text or "Resource not found" in resp.text
                    ):
                        fb_up_sync = self._build_upstream_target(res_row, routed_deployment, "responses", legacy_responses_fallback=True)
                        if fb_up_sync is not None:
                            resp = await client.post(
                                fb_up_sync[0],
                                headers=self._with_client_protocol_headers(fb_up_sync[1], request, wire_api),
                                json=self._body_for_target(req_body, fb_up_sync[0], routed_deployment),
                            )
                    if resp.status_code in (429, 503) and len(cand_deps) > 1:
                        alt_dep = cand_deps[1]
                        alt_res = res_lookup.get(alt_dep["resource_id"], {})
                        alt_up = self._build_upstream_target(alt_res, alt_dep["deployment_name"], wire_api)
                        if alt_up is not None:
                            resolved_region = alt_dep["region"]
                            resolved_resource = alt_dep["resource_name"]
                            resolved_model = alt_dep["model_name"]
                            routed_deployment = alt_dep["deployment_name"]
                            routed_res_row = alt_res
                            resp = await client.post(
                                alt_up[0],
                                headers=self._with_client_protocol_headers(alt_up[1], request, wire_api),
                                json=self._body_for_target(req_body, alt_up[0], routed_deployment),
                            )

                    # Automatic Chat -> /openai/v1/responses Protocol Bridge for Responses-only Foundry models (e.g. gpt-6-astra, gpt-6.2-astra, gpt-5.3-codex)
                    if wire_api == "chat" and resp.status_code in (400, 404) and "OperationNotSupported" in resp.text:
                        r_up = self._build_upstream_target(routed_res_row, routed_deployment, "responses")
                        if r_up is not None:
                            r_payload: dict[str, Any] = {
                                "model": routed_deployment,
                                "input": req_body.get("messages") or "ping",
                            }
                            max_out = req_body.get("max_completion_tokens") or req_body.get("max_tokens")
                            if isinstance(max_out, int) and max_out > 0:
                                r_payload["max_output_tokens"] = max(16, max_out)
                            r_bridge = await client.post(r_up[0], headers=r_up[1], json=r_payload)
                            if 200 <= r_bridge.status_code < 300:
                                rj = r_bridge.json()
                                out_txt = str(rj.get("output_text") or "")
                                if not out_txt:
                                    parts_txt: list[str] = []
                                    for item in rj.get("output") or []:
                                        if isinstance(item, dict):
                                            for c_blk in item.get("content") or []:
                                                if isinstance(c_blk, dict) and c_blk.get("text"):
                                                    parts_txt.append(str(c_blk["text"]))
                                    out_txt = "\n".join(parts_txt)
                                r_usage = rj.get("usage") or {}
                                in_tok = int(r_usage.get("input_tokens") or 0)
                                out_tok = int(r_usage.get("output_tokens") or 0)
                                cached_tok = int((r_usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
                                synth_chat = {
                                    "id": rj.get("id", f"chatcmpl-{secrets.token_hex(6)}"),
                                    "object": "chat.completion",
                                    "created": int(time.time()),
                                    "model": requested_model,
                                    "choices": [
                                        {
                                            "index": 0,
                                            "message": {"role": "assistant", "content": out_txt},
                                            "finish_reason": "stop",
                                        }
                                    ],
                                    "usage": {
                                        "prompt_tokens": in_tok,
                                        "prompt_tokens_details": {"cached_tokens": cached_tok},
                                        "completion_tokens": out_tok,
                                        "total_tokens": in_tok + out_tok,
                                    },
                                }
                                bridge_result = (synth_chat, r_usage)

                    if bridge_result is None:
                        if resp.headers.get("content-type", "").startswith("application/json"):
                            try:
                                resp_json = resp.json()
                            except ValueError:
                                resp_json = {"raw": resp.text[:4000]}
                        else:
                            resp_json = {"raw": resp.text}
                except Exception as exc:
                    elapsed_ms = max(20, int((time.perf_counter() - t0) * 1000))
                    _rec(
                        evaluate_alerts=False,
                        principal_email=principal["email"],
                        team=principal["team"],
                        auth_mode=principal["auth_mode"],
                        region=resolved_region,
                        resource_name=resolved_resource,
                        deployment_name=routed_deployment,
                        model_name=resolved_model,
                        status_code=502,
                        ttft_ms=elapsed_ms,
                        latency_ms=elapsed_ms,
                        usage={},
                        prompt_preview=f"[Live Upstream 502 Error: {exc.__class__.__name__}]",
                    )
                    return JSONResponse(status_code=502, content={"error": {"message": f"Upstream Azure Foundry error: {exc}", "code": "upstream_error"}})

                # Ledger accounting happens OUTSIDE the upstream try-block: a ledger/DB failure is logged by `_safe_record`
                # and can never turn a real upstream 200 (already billed by Azure) into a gateway 502.
                elapsed_ms = max(20, int((time.perf_counter() - t0) * 1000))
                if bridge_result is not None:
                    synth_chat, r_usage = bridge_result
                    _rec(
                        principal_email=principal["email"],
                        team=principal["team"],
                        auth_mode=principal["auth_mode"],
                        region=resolved_region,
                        resource_name=resolved_resource,
                        deployment_name=routed_deployment,
                        model_name=resolved_model,
                        wire_api="responses",
                        status_code=200,
                        ttft_ms=int(elapsed_ms * 0.35),
                        latency_ms=elapsed_ms,
                        usage=r_usage,
                        usage_source="upstream" if r_usage else "missing",
                        prompt_preview="[Live Azure Foundry Inference · Auto Chat->Responses]",
                    )
                    return JSONResponse(
                        status_code=200,
                        headers={"X-Foundry-Resource": resolved_resource, "X-Foundry-Region": resolved_region},
                        content=synth_chat,
                    )

                usage_obj = resp_json.get("usage") if isinstance(resp_json, dict) else {}
                if not isinstance(usage_obj, dict):
                    usage_obj = {}
                _rec(
                    principal_email=principal["email"],
                    team=principal["team"],
                    auth_mode=principal["auth_mode"],
                    region=resolved_region,
                    resource_name=resolved_resource,
                    deployment_name=routed_deployment,
                    model_name=resolved_model,
                    status_code=resp.status_code,
                    ttft_ms=int(elapsed_ms * 0.35),
                    latency_ms=elapsed_ms,
                    usage=usage_obj,
                    usage_source="upstream" if usage_obj else "missing",
                    prompt_preview="[Live Azure Foundry Inference]",
                )
                return JSONResponse(
                    status_code=resp.status_code,
                    headers={"X-Foundry-Resource": resolved_resource, "X-Foundry-Region": resolved_region, **budget_extra_hdrs},
                    content=resp_json,
                )

            # Demo Sandbox / Explicit Dry-Run Simulation (NEVER touches upstream)
            est_in = max(120, est_tokens * 2)
            cached_hit = int(est_in * 0.65) if wire_api != "embeddings" else 0
            out_toks = 0 if wire_api == "embeddings" else 180
            elapsed_ms = max(45, int((time.perf_counter() - t0) * 1000) + 120)
            usage_payload = {
                "input_tokens": est_in + cached_hit,
                "input_tokens_details": {"cached_tokens": cached_hit},
                "output_tokens": out_toks,
                "output_tokens_details": {"reasoning_tokens": 40 if ("gpt-5" in resolved_model or "gpt-6" in resolved_model) else 0},
            }
            # `[Governed Sandbox Inference]` is the marker `is_simulated_row()` uses to flag simulated ledger rows
            inv = _rec(
                principal_email=principal["email"],
                team=principal["team"],
                auth_mode=principal["auth_mode"],
                region=resolved_region,
                resource_name=resolved_resource,
                deployment_name=routed_deployment,
                model_name=resolved_model,
                status_code=200,
                ttft_ms=min(elapsed_ms, 95),
                latency_ms=elapsed_ms,
                usage=usage_payload,
                usage_source="estimated",
                prompt_preview="[Governed Sandbox Inference] X-FG-Dry-Run simulated" if dry_run_hdr else "[Governed Sandbox Inference]",
            )
            inv_info = inv or {"id": "", "cost_usd": 0.0, "cache_savings_usd": 0.0}

            res_hdrs = {"X-Foundry-Resource": resolved_resource, "X-Foundry-Region": resolved_region, **budget_extra_hdrs}
            if dry_run_hdr:
                res_hdrs["X-FG-Dry-Run"] = "simulated"

            if is_stream:
                async def _twin_sse() -> AsyncIterator[bytes]:
                    chunk_text = f"[Foundry Guard Governed Stream via {resolved_region}/{requested_model}]"
                    yield f'data: {json.dumps({"type": "response.output_text.delta", "delta": chunk_text})}\n\n'.encode("utf-8")
                    yield f'data: {json.dumps({"type": "response.completed", "response": {"usage": usage_payload}})}\n\n'.encode("utf-8")
                    yield b"data: [DONE]\n\n"

                return StreamingResponse(
                    _twin_sse(),
                    media_type="text/event-stream",
                    headers={**res_hdrs, "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
                )

            if wire_api == "embeddings":
                return JSONResponse(
                    headers=res_hdrs,
                    content={
                        "object": "list",
                        "model": requested_model,
                        "data": [{"object": "embedding", "index": 0, "embedding": [0.0125, -0.0241, 0.0412, 0.0089]}],
                        "usage": {"prompt_tokens": est_in, "total_tokens": est_in},
                    },
                )

            if wire_api == "messages":
                return JSONResponse(
                    headers=res_hdrs,
                    content={
                        "id": f"msg_{secrets.token_hex(8)}",
                        "type": "message",
                        "role": "assistant",
                        "model": requested_model,
                        "content": [{"type": "text", "text": f"[Foundry Guard Governed Claude Message via {resolved_region}/{requested_model}]"}],
                        "usage": {"input_tokens": est_in, "cache_read_input_tokens": cached_hit, "output_tokens": out_toks},
                    },
                )

            if wire_api == "responses":
                return JSONResponse(
                    headers=res_hdrs,
                    content={
                        "id": f"resp_{secrets.token_hex(8)}",
                        "object": "response",
                        "model": requested_model,
                        "region": resolved_region,
                        "output_text": f"[Foundry Guard Governed Response via {resolved_region}/{requested_model}] Request verified under {principal['auth_mode']}.",
                        "usage": usage_payload,
                        "foundry_guard": {"invocation_id": inv_info["id"], "cost_usd": inv_info["cost_usd"], "cache_savings_usd": inv_info["cache_savings_usd"]},
                    },
                )
            return JSONResponse(
                headers=res_hdrs,
                content={
                    "id": f"chatcmpl-{secrets.token_hex(8)}",
                    "object": "chat.completion",
                    "model": requested_model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": f"[Foundry Guard Governed Completion via {resolved_region}/{requested_model}]",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": est_in + cached_hit,
                        "prompt_tokens_details": {"cached_tokens": cached_hit},
                        "completion_tokens": out_toks,
                        "total_tokens": est_in + cached_hit + out_toks,
                    },
                }
            )
        finally:
            # Streaming requests hand the single release over to the SSE generator / close hook.
            if not stream_handoff:
                _release_reservation()

    async def handle_count_tokens(self, request: Request, pinned_resource: str | None = None) -> Response:
        """
        Anthropic `POST /v1/messages/count_tokens` (and `/anthropic/v1/...`, `/res/{name}/...` aliases).
        Same VK authentication + frozen/expiry/IP/resource/model/region gates and deployment resolution as
        `handle_request(wire_api="messages")`, then POSTs to `{endpoint}/anthropic/v1/messages/count_tokens` with
        server-side upstream auth + anthropic headers. Writes NO ledger cost. Returns upstream status/body verbatim
        (upstream 404 -> JSON 404 `{"error":{"type":"not_found_error","message":...}}`).
        """

        def _anth_err(status: int, err_type: str, message: str, code: str = "") -> JSONResponse:
            err: dict[str, Any] = {"type": err_type, "message": message}
            if code:
                err["code"] = code
            return JSONResponse(status_code=status, content={"type": "error", "error": err})

        if pinned_resource is not None and not str(pinned_resource).strip():
            return _anth_err(400, "invalid_request_error", "Pinned resource name cannot be empty.", "invalid_pinned_resource")
        pinned_url_resource = str(pinned_resource or "").strip()
        bearer = self._extract_bearer(request)
        client_ip = self._extract_client_ip(request)
        user_agent = request.headers.get("User-Agent", "anthropic-sdk")
        endpoint_path = request.url.path
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        raw_model_field = str(body.get("model") or "").strip()
        if not raw_model_field:
            return _anth_err(400, "invalid_request_error", "`model` is required for count_tokens.", "model_required")
        explicit_resource = pinned_url_resource or request.headers.get("X-Foundry-Resource", "").strip()
        if raw_model_field.startswith(("openai/", "azure/", "anthropic/")):
            raw_model_field = raw_model_field.split("/", 1)[1]
        elif "/" in raw_model_field:
            cand_prefix, cand_rest = raw_model_field.split("/", 1)
            with self.db.connect() as conn:
                has_pref_res = conn.execute("SELECT 1 FROM foundry_resources WHERE name = ?", (cand_prefix,)).fetchone()
            if has_pref_res:
                if pinned_url_resource and cand_prefix != pinned_url_resource:
                    return _anth_err(
                        403,
                        "permission_error",
                        f"Model resource prefix '{cand_prefix}' conflicts with URL-pinned resource '{pinned_url_resource}'.",
                        "pinned_resource_mismatch",
                    )
                explicit_resource = cand_prefix
                raw_model_field = cand_rest
        requested_model = raw_model_field
        target_region = request.headers.get("X-Foundry-Region")

        principal = self.db.find_principal_by_virtual_key(bearer) if bearer else None
        principal_exp = str((principal or {}).get("expires_at") or "").strip()
        vk_is_active_principal = bool(
            principal and principal.get("status") == "active" and not (principal_exp and principal_exp <= utc_now_iso())
        )
        if self.sentinel is not None:
            early_intercept = self.sentinel.maybe_intercept_with_countermeasure(
                client_ip=client_ip,
                bearer=bearer,
                principal_email="",
                endpoint=endpoint_path,
                user_agent=user_agent,
                requested_model=requested_model,
                wire_api="messages",
                is_stream=False,
                check_ip_countermeasures=not vk_is_active_principal,
            )
            if early_intercept is not None:
                return early_intercept
        if not principal:
            if self.sentinel is not None:
                self.sentinel.observe_auth_failure(client_ip, endpoint_path, user_agent, bearer[:12])
            return _anth_err(401, "authentication_error", "Invalid or missing Foundry Guard Virtual Key", "invalid_api_key")
        if principal["status"] != "active":
            err_code = "account_offboarded" if principal["status"] == "offboarded" else "principal_frozen"
            return _anth_err(
                403, "permission_error", f"Principal {principal['email']} is {principal['status']} by Foundry Guard JML policy.", err_code
            )
        if principal_exp and principal_exp <= utc_now_iso():
            return _anth_err(
                403,
                "permission_error",
                f"Temporary access lease for {principal['email']} expired at {principal_exp}; contact IT Admin to renew.",
                "account_expired",
            )
        if self.sentinel is not None:
            p_intercept = self.sentinel.maybe_intercept_with_countermeasure(
                client_ip=client_ip,
                bearer=bearer,
                principal_email=str(principal["email"]),
                endpoint=endpoint_path,
                user_agent=user_agent,
                requested_model=requested_model,
                wire_api="messages",
                is_stream=False,
                check_ip_countermeasures=False,
            )
            if p_intercept is not None:
                return p_intercept

        allowed_ips = json.loads(principal["allowed_ips_json"] or "[]")
        if allowed_ips and not _ip_permitted(client_ip, allowed_ips):
            return _anth_err(
                403, "permission_error", f"Client IP {client_ip} is not in allowed_ips for {principal['email']}.", "ip_not_permitted"
            )
        allowed_models = json.loads(principal["allowed_models_json"])
        allowed_regions = json.loads(principal["allowed_regions_json"])
        allowed_resources = json.loads(principal.get("allowed_resources_json") or '["*"]')
        if explicit_resource and "*" not in allowed_resources and explicit_resource not in allowed_resources:
            return _anth_err(
                403,
                "permission_error",
                f"Tenant/Resource isolation blocks {principal['email']} from accessing Foundry resource '{explicit_resource}'.",
                "resource_not_permitted",
            )
        model_permitted = "*" in allowed_models or requested_model in allowed_models
        if not model_permitted:
            # Alias grant: permitted when ANY deployment matching the requested name is itself granted (by deployment or
            # model name). Routing below is then restricted to exactly those granted deployments.
            with self.db.connect() as conn:
                dep_alias_rows = conn.execute(
                    "SELECT model_name, deployment_name FROM foundry_deployments WHERE deployment_name = ? OR model_name = ?",
                    (requested_model, requested_model),
                ).fetchall()
            if any(r["model_name"] in allowed_models or r["deployment_name"] in allowed_models for r in dep_alias_rows):
                model_permitted = True
        if not model_permitted:
            return _anth_err(
                403,
                "permission_error",
                f"Least-privilege policy blocks {principal['email']} from invoking model '{requested_model}'. Allowed: {allowed_models}",
                "model_not_permitted",
            )
        if target_region and allowed_regions and target_region not in allowed_regions:
            return _anth_err(
                403, "permission_error", f"Region '{target_region}' is outside permitted regions {allowed_regions}.", "region_not_permitted"
            )

        cand_deps, res_lookup, cand_err, _blocked = self._resolve_candidate_deployments(
            principal=principal,
            requested_model=requested_model,
            allowed_models=allowed_models,
            allowed_regions=allowed_regions,
            allowed_resources=allowed_resources,
            explicit_resource=explicit_resource,
            target_region=target_region,
        )
        if cand_err is not None:
            return cand_err
        primary_dep = cand_deps[0] if cand_deps else None

        if self._is_demo_sandbox_mode() or _header_flag(request, "X-FG-Dry-Run"):
            # Sandbox: deterministic local estimate, never calls upstream, never writes the ledger.
            est_payload = [body.get("system") or "", body.get("messages") or "", body.get("tools") or ""]
            return JSONResponse(
                status_code=200,
                headers={"X-FG-Simulated": "true"},
                content={"input_tokens": _estimate_prompt_tokens(est_payload)},
            )

        if primary_dep is None:
            return _anth_err(404, "not_found_error", f"Model '{requested_model}' is not deployed on any permitted Foundry resource.", "model_not_found")
        res_row = res_lookup.get(primary_dep["resource_id"], {})
        upstream = self._build_upstream_target(res_row, primary_dep["deployment_name"], "messages") if res_row else None
        if upstream is None:
            return _anth_err(
                503,
                "api_error",
                f"Live Azure Foundry upstream credentials or deployment '{requested_model}' unavailable. Sync Azure inventory or switch to Demo Sandbox.",
                "upstream_credentials_unavailable",
            )
        base_url = upstream[0].split("?", 1)[0].rstrip("/")
        count_url = f"{base_url}/count_tokens"
        count_headers = self._with_client_protocol_headers(upstream[1], request, "count_tokens")
        send_body = {**body, "model": primary_dep["deployment_name"]}
        send_body.pop("stream", None)
        try:
            resp = await self._get_async_client().post(count_url, headers=count_headers, json=send_body)
        except httpx.HTTPError as exc:
            return _anth_err(502, "api_error", f"Upstream Azure Foundry error: {exc.__class__.__name__}", "upstream_error")
        if resp.status_code == 404:
            return _anth_err(
                404,
                "not_found_error",
                f"count_tokens is not available for deployment '{primary_dep['deployment_name']}' on Foundry resource '{primary_dep['resource_name']}'.",
            )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type") or "application/json",
            headers={"X-Foundry-Resource": str(primary_dep["resource_name"]), "X-Foundry-Region": str(primary_dep["region"])},
        )
