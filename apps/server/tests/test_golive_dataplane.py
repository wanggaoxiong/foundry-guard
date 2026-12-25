"""v6.6 go-live data-plane hardening regression suite.

Covers: Sentinel false positives (1), gateway identity spoofing + timestamp parsing (3), exactly-once budget
reservation release (4), ledger provenance (5/C3/C4), streaming accounting (6), deterministic pricing (7),
X-FG-Dry-Run (8), XFF parsing (9), env key scoping (10), allowlist-aware routing (11), indexed VK lookup (12),
voice copilot override/atomicity (13), Anthropic-on-Foundry headers + count_tokens (C1) and schema versioning (C2).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from foundry_guard.database import SCHEMA_VERSION, UNMAPPED_GATEWAY_TEAM, Database, hash_virtual_key
from foundry_guard.main import create_app
from foundry_guard.pricing_and_telemetry import extract_4d_tokens, match_model_price_row
from foundry_guard.proxy_and_ratelimit import GovernedInferenceProxy, finalize_stream_usage

RES_ID = "res-golive-01"
RES_NAME = "fg-golive-res"
RES_ENDPOINT = "https://fg-golive-res.services.ai.azure.com"


# --------------------------------------------------------------------------------------------------------------------
# Fixtures & helpers
# --------------------------------------------------------------------------------------------------------------------
@pytest.fixture()
def app_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    for k in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "FG_TRUSTED_PROXIES"):
        monkeypatch.delenv(k, raising=False)
    app = create_app(db_path=str(tmp_path / "golive.db"))
    return app, app.state.demo_bundle


@pytest.fixture()
def client(app_bundle: tuple[Any, Any]) -> TestClient:
    return TestClient(app_bundle[0])


def _add_principal(
    db: Database,
    email: str,
    raw_vk: str,
    *,
    allowed_models: list[str] | None = None,
    allowed_resources: list[str] | None = None,
    status: str = "active",
    target_channel: str = "builtin",
    bound_node: str = "",
    gateway_token_id: str = "",
    daily_budget: float = 50.0,
    economy_fallback_model: str = "",
) -> None:
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO principals (
                id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit,
                daily_budget_usd, allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                target_channel, bound_gateway_node_id, gateway_token_id, economy_fallback_model
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"usr-{hashlib.sha256(email.encode()).hexdigest()[:8]}",
                email,
                email.split("@")[0],
                "GoLive QA",
                "developer",
                "key_vault",
                "[sha256-hashed-only]",
                "fg-vk-••••",
                json.dumps([]),
                json.dumps(allowed_models or ["*"]),
                json.dumps(allowed_resources or ["*"]),
                1000,
                50_000_000,
                daily_budget,
                json.dumps([]),
                status,
                "2026-12-01T00:00:00+00:00",
                hash_virtual_key(raw_vk),
                max(500.0, daily_budget * 20),
                target_channel,
                bound_node,
                db.encrypt_secret(gateway_token_id) if gateway_token_id else "",
                economy_fallback_model,
            ),
        )


def _add_resource_and_deployments(db: Database, deployments: list[tuple[str, str, int]], *, res_id: str = RES_ID, res_name: str = RES_NAME) -> None:
    with db.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO foundry_resources (
                id, name, subscription_id, resource_group, region, endpoint, kind, security_mode,
                disable_local_auth, diagnostic_logging, key_vault_name, active_key_slot,
                key1_masked, key2_masked, token_renewal_minutes, token_expires_at,
                rotation_interval_days, last_rotated_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                res_id, res_name, "sub-golive", "rg-golive", "eastus2", f"https://{res_name}.services.ai.azure.com",
                "AIServices", "entra_rbac", 1, 1, "", "key1", "", "", 45, "", 14, "", "2026-12-01T00:00:00+00:00",
            ),
        )
        for dep_name, model_name, cap in deployments:
            conn.execute(
                """
                INSERT OR REPLACE INTO foundry_deployments (
                    id, resource_id, resource_name, region, deployment_name, model_name,
                    model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (f"dep-{res_name}-{dep_name}", res_id, res_name, "eastus2", dep_name, model_name, "1", "GlobalStandard", cap, 600, 0, "Succeeded", "2026-12-01T00:00:00+00:00"),
            )


def _install_live_upstream(bundle: Any, monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]) -> None:
    proxy = bundle.proxy
    monkeypatch.setattr(proxy, "_is_demo_sandbox_mode", lambda: False)
    monkeypatch.setattr(
        proxy,
        "_resolve_resource_auth_headers",
        lambda _row: {"Authorization": "Bearer server-side-entra-token", "Content-Type": "application/json"},
    )
    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(proxy, "_get_async_client", lambda: mock_client)


def _make_request(path: str, body: dict[str, Any], headers: dict[str, str], client_host: str = "testclient") -> Request:
    raw = json.dumps(body).encode("utf-8")
    sent = False

    async def _receive() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [(k.lower().encode("utf-8"), v.encode("utf-8")) for k, v in headers.items()],
        "client": (client_host, 50000),
        "server": ("127.0.0.1", 8787),
    }
    return Request(scope, _receive)


async def _drain(resp: Any) -> tuple[list[bytes], BaseException | None]:
    chunks: list[bytes] = []
    try:
        async for c in resp.body_iterator:
            chunks.append(c if isinstance(c, bytes) else str(c).encode())
    except Exception as exc:  # upstream reset surfaces here, exactly like a real client disconnect
        return chunks, exc
    return chunks, None


def _last_ledger(db: Database, email: str) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM request_ledger WHERE principal_email = ? ORDER BY rowid DESC LIMIT 1", (email,)
        ).fetchone()
    assert row is not None, f"no ledger row for {email}"
    return dict(row)


class _BrokenStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):  # type: ignore[override]
        for c in self._chunks:
            yield c
        raise httpx.ReadError("upstream connection reset mid-stream")

    async def aclose(self) -> None:
        return None


# --------------------------------------------------------------------------------------------------------------------
# C2 / C3 / item 2 / item 12: schema version, ledger columns, alert seed, indexed VK lookup
# --------------------------------------------------------------------------------------------------------------------
def test_schema_version_ledger_columns_and_alert_seed(app_bundle: tuple[Any, Any], tmp_path: Path) -> None:
    _, bundle = app_bundle
    st = bundle.db.get_schema_status()
    assert st == {"code_version": SCHEMA_VERSION, "db_version": SCHEMA_VERSION, "newer_than_code": False}
    with bundle.db.connect() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(request_ledger)").fetchall()}
        idx = {r["name"] for r in conn.execute("PRAGMA index_list(principals)").fetchall()}
        rule = conn.execute("SELECT auto_freeze FROM alert_rules WHERE metric_type = 'multi_ip_anomaly'").fetchone()
    assert {"requested_model", "rate_source", "usage_source", "is_probe"} <= cols
    assert {"idx_principals_vk_hash", "idx_principals_prev_vk_hash"} <= idx
    assert int(rule["auto_freeze"]) == 0

    # A DB stamped by a NEWER build is reported (warning only, never lowered, never crashes)
    import sqlite3

    newer = tmp_path / "newer.db"
    Database(db_path=str(newer), seed_demo=False)
    c = sqlite3.connect(str(newer))
    c.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    c.commit()
    c.close()
    reopened = Database(db_path=str(newer), seed_demo=False)
    assert reopened.get_schema_status() == {"code_version": SCHEMA_VERSION, "db_version": SCHEMA_VERSION + 5, "newer_than_code": True}


def test_indexed_virtual_key_lookup_keeps_grace_window(app_bundle: tuple[Any, Any]) -> None:
    _, bundle = app_bundle
    db = bundle.db
    _add_principal(db, "rotator@contoso.com", "fg-vk-rotator-old")
    pid = db.find_principal_by_virtual_key("fg-vk-rotator-old")["id"]
    rot = db.rotate_principal_virtual_key(pid, grace_hours=24)
    assert db.find_principal_by_virtual_key(rot["one_time_virtual_key"])["id"] == pid
    assert db.find_principal_by_virtual_key("fg-vk-rotator-old")["id"] == pid  # still inside grace window
    with db.connect() as conn:
        conn.execute("UPDATE principals SET prev_key_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (pid,))
    assert db.find_principal_by_virtual_key("fg-vk-rotator-old") is None  # expired grace
    assert db.find_principal_by_virtual_key("") is None
    assert db.find_principal_by_virtual_key("fg-vk-unknown") is None


# --------------------------------------------------------------------------------------------------------------------
# Item 1: Sentinel false positives
# --------------------------------------------------------------------------------------------------------------------
def test_sentinel_ip_tarpit_never_traps_valid_active_vk(client: TestClient, app_bundle: tuple[Any, Any]) -> None:
    from foundry_guard.schemas import SentinelAnalyzeRequest, SentinelCountermeasureRequest

    _, bundle = app_bundle
    _add_principal(bundle.db, "shared-nat@contoso.com", "fg-vk-shared-nat-1")
    _add_principal(bundle.db, "frozen-nat@contoso.com", "fg-vk-frozen-nat-1", status="frozen")
    bundle.sentinel.apply_countermeasure(
        SentinelCountermeasureRequest(target_type="ip", target_value="203.0.113.50", mode="tarpit_deception", reason="attacker on shared NAT", ttl_hours=1)
    )
    hdr_ip = {"X-Forwarded-For": "203.0.113.50"}

    ok = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer fg-vk-shared-nat-1", **hdr_ip},
        json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert ok.status_code == 200
    assert ok.headers.get("X-Sentinel-Mode") is None
    assert "FG-DECOY" not in ok.text

    # Unknown / frozen credentials from the same IP are still tarpitted
    for bearer in ("fg-vk-not-a-real-key", "fg-vk-frozen-nat-1"):
        trapped = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {bearer}", **hdr_ip},
            json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert trapped.headers.get("X-Sentinel-Mode") == "tarpit-deception"

    # Canary trap keys keep being intercepted regardless of IP
    canary_key = bundle.sentinel._mint_canary_trap_key("198.51.100.9")
    canary = client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {canary_key}", "X-Forwarded-For": "198.51.100.9"},
        json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "steal"}]},
    )
    assert canary.headers.get("X-Sentinel-Mode") == "tarpit-deception"

    # The bypass is audited (once) as a low-severity sentinel event
    with bundle.db.connect() as conn:
        bypass_events = conn.execute(
            "SELECT COUNT(*) AS c FROM sentinel_security_events WHERE event_type = 'ip_countermeasure_bypassed_valid_vk'"
        ).fetchone()["c"]
    assert bypass_events == 1

    # Policy default: auto_tarpit_on_canary OFF unless explicitly stored
    assert bundle.sentinel.get_policy()["auto_tarpit_on_canary"] is False
    bundle.db.set_setting("sentinel_policy", {"auto_tarpit_on_canary": True})
    assert bundle.sentinel.get_policy()["auto_tarpit_on_canary"] is True

    # L2 "AI analysis" is honestly labelled as the rule engine and costs $0
    l2 = bundle.sentinel.run_l2_ai_threat_analysis(SentinelAnalyzeRequest(authorized_model="gpt-5.4"))
    assert l2["model_used"] == "rule-engine"
    assert l2["analysis_cost_usd"] == 0.0


# --------------------------------------------------------------------------------------------------------------------
# Item 3: gateway-log identity spoofing + LiteLLM timestamp parsing
# --------------------------------------------------------------------------------------------------------------------
def test_gateway_logs_only_trust_fg_issued_identities(app_bundle: tuple[Any, Any]) -> None:
    _, bundle = app_bundle
    db = bundle.db
    raw_ll_key = "sk-litellm-golive-0001"
    _add_principal(db, "ll.dev@contoso.com", "fg-vk-ll-dev", target_channel="litellm", bound_node="gw-ll", gateway_token_id=raw_ll_key)
    _add_principal(db, "na.dev@contoso.com", "fg-vk-na-dev", target_channel="newapi", bound_node="gw-na", gateway_token_id="77")

    bundle.collector.ingest_litellm_webhook(
        [
            # 1) client-supplied free text naming a REAL principal -> unverified
            {"request_id": "spoof-1", "model": "gpt-5.4", "user": "alice@contoso.com", "prompt_tokens": 100, "completion_tokens": 10},
            # 2) request metadata.principal_email spoof -> unverified
            {"request_id": "spoof-2", "model": "gpt-5.4", "metadata": {"principal_email": "alice@contoso.com"}, "prompt_tokens": 100, "completion_tokens": 10},
            # 3) FG-issued key alias -> mapped
            {"request_id": "ok-alias", "model": "gpt-5.4", "metadata": {"user_api_key_alias": "fg:ll.dev@contoso.com"}, "prompt_tokens": 100, "completion_tokens": 10},
            # 4) FG-issued key hash -> mapped (with timezone-aware ISO timestamp)
            {
                "request_id": "ok-hash",
                "model": "gpt-5.4",
                "startTime": "2026-12-24 18:00:00+08:00",
                "metadata": {"user_api_key_hash": hashlib.sha256(raw_ll_key.encode()).hexdigest()},
                "prompt_tokens": 100,
                "completion_tokens": 10,
            },
            # 5) alias claims a principal but the key's user_id disagrees -> unverified
            {"request_id": "bad-alias", "model": "gpt-5.4", "metadata": {"user_api_key_alias": "fg:ll.dev@contoso.com", "user_api_key_user_id": "mallory"}, "prompt_tokens": 100, "completion_tokens": 10},
        ],
        node_id="gw-ll",
    )
    with db.connect() as conn:
        rows = {
            r["prompt_preview"] + "|" + r["id"]: dict(r)
            for r in conn.execute("SELECT * FROM request_ledger WHERE client_tool = 'litellm-proxy'").fetchall()
        }
        alice_rows = conn.execute("SELECT COUNT(*) AS c FROM request_ledger WHERE principal_email = 'alice@contoso.com' AND client_tool = 'litellm-proxy'").fetchone()["c"]
        unverified = [dict(r) for r in conn.execute("SELECT principal_email, team FROM request_ledger WHERE principal_email LIKE 'unverified:%'").fetchall()]
        mapped = conn.execute("SELECT COUNT(*) AS c FROM request_ledger WHERE principal_email = 'll.dev@contoso.com'").fetchone()["c"]
        ts_row = conn.execute(
            """
            SELECT l.timestamp, l.principal_email FROM request_ledger l
            JOIN ingested_external_logs x ON x.ledger_id = l.id
            WHERE x.external_uid = 'litellm:ok-hash'
            """
        ).fetchone()
    assert rows
    assert alice_rows == 0
    assert mapped == 2
    assert {u["principal_email"] for u in unverified} >= {"unverified:alice@contoso.com", "unverified:fg:ll.dev@contoso.com"}
    assert all(u["team"] == UNMAPPED_GATEWAY_TEAM for u in unverified)
    assert ts_row["principal_email"] == "ll.dev@contoso.com"
    assert ts_row["timestamp"] == "2026-12-24T10:00:00+00:00"  # 18:00+08:00 -> 10:00 UTC (was mislabelled 18:00+00:00)

    # NewAPI: arbitrary token names never map; FG-created `fg:<email>` token (or stored token id) on the bound node does
    added, _ = bundle.collector._ingest_newapi_log_items(
        [
            {"id": 1, "username": "alice", "token_name": "alice@contoso.com", "model_name": "gpt-5.4", "prompt_tokens": 50, "completion_tokens": 5},
            {"id": 2, "username": "root", "token_name": "fg:na.dev@contoso.com", "model_name": "gpt-5.4", "prompt_tokens": 50, "completion_tokens": 5},
            {"id": 3, "username": "root", "token_name": "renamed", "token_id": 77, "model_name": "gpt-5.4", "prompt_tokens": 50, "completion_tokens": 5},
            {"id": 4, "user_id": 9, "username": "eve", "token_name": "fg:na.dev@contoso.com", "model_name": "gpt-5.4", "prompt_tokens": 50, "completion_tokens": 5},
        ],
        "gw-na",
    )
    assert added == 4
    with db.connect() as conn:
        na_mapped = conn.execute("SELECT COUNT(*) AS c FROM request_ledger WHERE principal_email = 'na.dev@contoso.com'").fetchone()["c"]
        na_alice = conn.execute("SELECT COUNT(*) AS c FROM request_ledger WHERE principal_email = 'alice@contoso.com' AND client_tool = 'newapi-gateway'").fetchone()["c"]
        na_unv = conn.execute("SELECT COUNT(*) AS c FROM request_ledger WHERE client_tool = 'newapi-gateway' AND principal_email LIKE 'unverified:%'").fetchone()["c"]
    assert na_mapped == 2
    assert na_alice == 0
    assert na_unv == 2


# --------------------------------------------------------------------------------------------------------------------
# Item 7: deterministic pricing (no bidirectional startswith fuzz)
# --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "model, expected_catalog, expected_source",
    [
        ("gpt-4.1", None, "fallback_unpriced"),  # must NOT borrow gpt-4.1-mini rates
        ("GPT-5.4", "gpt-5.4", "catalog"),  # must NOT get gpt-5.4-pro rates
        ("gpt-5.4", "gpt-5.4", "catalog"),
        ("gpt-5.4-2026-03-01", "gpt-5.4", "catalog_normalized"),
        ("gpt-4.1-mini-2025-04-14", "gpt-4.1-mini", "catalog_normalized"),
        ("claude-sonnet-4-5-20250929", "claude-sonnet-4.5", "catalog_alias"),
        ("gpt-5", None, "fallback_unpriced"),  # must NOT match gpt-5.4 by prefix
        ("gpt-5.4-pro", "gpt-5.4-pro", "catalog"),
    ],
)
def test_pricing_match_is_exact_normalized_or_alias(
    app_bundle: tuple[Any, Any], model: str, expected_catalog: str | None, expected_source: str
) -> None:
    _, bundle = app_bundle
    with bundle.db.connect() as conn:
        rows = conn.execute("SELECT * FROM model_pricing").fetchall()
        rates = {str(r["model_name"]): (float(r["input_per_1m"]), float(r["output_per_1m"])) for r in rows}
    row, src = match_model_price_row(model, rows)
    assert src == expected_source
    assert (row["model_name"] if row is not None else None) == expected_catalog
    info = bundle.telemetry.get_model_rates_info(model)
    assert info["rate_source"] == expected_source
    if model.lower() == "gpt-4.1":
        assert (info["input_per_1m"], info["output_per_1m"]) != rates["gpt-4.1-mini"]
    if model == "GPT-5.4":
        assert (info["input_per_1m"], info["output_per_1m"]) == rates["gpt-5.4"]
        assert (info["input_per_1m"], info["output_per_1m"]) != rates["gpt-5.4-pro"]


def test_rate_source_and_probe_flag_persisted(client: TestClient, app_bundle: tuple[Any, Any]) -> None:
    _, bundle = app_bundle
    _add_principal(bundle.db, "probe@contoso.com", "fg-vk-probe-1")
    r = client.post(
        "/v1/responses",
        headers={"Authorization": "Bearer fg-vk-probe-1", "X-FG-Probe": "1"},
        json={"model": "gpt-5.4", "input": "probe"},
    )
    assert r.status_code == 200
    row = _last_ledger(bundle.db, "probe@contoso.com")
    assert row["is_probe"] == 1
    assert row["cost_usd"] > 0  # probes are REAL spend
    assert row["rate_source"] == "catalog"
    assert row["requested_model"] == "gpt-5.4"
    assert row["deployment_name"] == "gpt-5.4"


# --------------------------------------------------------------------------------------------------------------------
# Item 6: null-safe token extraction + stream usage finalization (pure)
# --------------------------------------------------------------------------------------------------------------------
def test_extract_4d_tokens_is_null_safe() -> None:
    assert extract_4d_tokens({"input_tokens": 10, "output_tokens": None, "cache_read_input_tokens": None})["total_tokens"] == 10
    assert extract_4d_tokens({"prompt_tokens": None, "completion_tokens": 7, "prompt_tokens_details": None})["output_tokens"] == 7
    assert extract_4d_tokens({"uncached_input_tokens": None, "output_tokens": None})["total_tokens"] == 0
    assert extract_4d_tokens({})["total_tokens"] == 0


def test_finalize_stream_usage_provenance() -> None:
    # Anthropic stream cut after message_start (placeholder output_tokens=1) but 400 chars streamed -> estimated
    u, src = finalize_stream_usage({"input_tokens": 500, "cache_read_input_tokens": 0, "output_tokens": 1}, 400, 64, aborted=True, final_usage_seen=False)
    assert src == "estimated"
    assert u["output_tokens"] == 100
    assert u["input_tokens"] == 500
    # Normal completion with final usage -> upstream, untouched
    u, src = finalize_stream_usage({"prompt_tokens": 10, "completion_tokens": 3}, 12, 64, aborted=False, final_usage_seen=True)
    assert (src, u["completion_tokens"]) == ("upstream", 3)
    # No usage at all but text streamed -> estimated from deltas
    u, src = finalize_stream_usage({}, 40, 64, aborted=True, final_usage_seen=False)
    assert src == "estimated" and u["output_tokens"] == 10 and u["uncached_input_tokens"] == 64
    # Nothing streamed, no usage -> missing ($0)
    assert finalize_stream_usage({}, 0, 64, aborted=True, final_usage_seen=False) == ({}, "missing")


# --------------------------------------------------------------------------------------------------------------------
# Items 4 / 5 / 6 / 11 / C1: live-upstream data plane (httpx.MockTransport)
# --------------------------------------------------------------------------------------------------------------------
def test_anthropic_stream_interrupted_is_estimated_released_once_and_headers_forwarded(
    app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bundle = app_bundle
    _add_resource_and_deployments(bundle.db, [("claude-golive-dep", "claude-sonnet-4.5", 999)])
    _add_principal(bundle.db, "claude.dev@contoso.com", "fg-vk-claude-dev")
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        frames = [
            b"event: message_start\n",
            b'data: {"type":"message_start","message":{"usage":{"input_tokens":500,"cache_read_input_tokens":0,"output_tokens":1}}}\n\n',
            b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"' + b"x" * 400 + b'"}}\n\n',
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_BrokenStream(frames))

    _install_live_upstream(bundle, monkeypatch, handler)
    releases: list[float] = []
    orig_release = bundle.proxy.limiter.release_budget
    monkeypatch.setattr(bundle.proxy.limiter, "release_budget", lambda e, c: (releases.append(c), orig_release(e, c)))

    async def _run() -> tuple[int, list[bytes], BaseException | None]:
        req = _make_request(
            "/anthropic/v1/messages",
            {"model": "claude-sonnet-4.5", "stream": True, "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}]},
            {"Authorization": "Bearer fg-vk-claude-dev", "anthropic-beta": "prompt-caching-2024-07-31", "api-key": "client-must-not-leak"},
        )
        resp = await bundle.proxy.handle_request(req, "messages")
        assert releases == []  # streaming: the reservation is NOT released before the body is streamed
        chunks, err = await _drain(resp)
        return resp.status_code, chunks, err

    status, chunks, err = asyncio.run(_run())
    assert status == 200
    assert err is not None  # upstream reset propagated to the client
    assert len(releases) == 1  # exactly one release
    assert bundle.proxy.limiter._inflight_usd == {}

    up = seen[0]
    assert str(up.url) == f"{RES_ENDPOINT}/anthropic/v1/messages"
    assert up.headers["anthropic-version"] == "2023-06-01"
    assert up.headers["anthropic-beta"] == "prompt-caching-2024-07-31"
    assert up.headers["authorization"] == "Bearer server-side-entra-token"
    assert "api-key" not in up.headers
    assert json.loads(up.content)["model"] == "claude-golive-dep"

    row = _last_ledger(bundle.db, "claude.dev@contoso.com")
    assert row["usage_source"] == "estimated"
    assert row["output_tokens"] == 100
    assert row["uncached_input_tokens"] == 500
    assert row["deployment_name"] == "claude-golive-dep"
    assert row["requested_model"] == "claude-sonnet-4.5"


def test_nonstream_ledger_failure_keeps_upstream_200_and_allowlist_routing(
    app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bundle = app_bundle
    _add_resource_and_deployments(bundle.db, [("fg-big-dep", "fg-test-model", 900), ("fg-cheap-dep", "fg-test-model", 100)])
    _add_principal(bundle.db, "cheap.only@contoso.com", "fg-vk-cheap-only", allowed_models=["fg-cheap-dep"])
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"id": "chatcmpl-1", "model": json.loads(req.content)["model"], "usage": {"prompt_tokens": 20, "completion_tokens": 5}})

    _install_live_upstream(bundle, monkeypatch, handler)

    async def _call(headers: dict[str, str] | None = None) -> Any:
        req = _make_request(
            "/v1/chat/completions",
            {"model": "fg-test-model", "messages": [{"role": "user", "content": "hi"}]},
            {"Authorization": "Bearer fg-vk-cheap-only", **(headers or {})},
        )
        return await bundle.proxy.handle_request(req, "chat")

    # Allowlist-aware routing: higher-capacity fg-big-dep is NOT granted -> must route to fg-cheap-dep (body model rewritten)
    resp = asyncio.run(_call())
    assert resp.status_code == 200
    assert json.loads(seen[-1].content)["model"] == "fg-cheap-dep"
    assert str(seen[-1].url) == f"{RES_ENDPOINT}/openai/v1/chat/completions"
    row = _last_ledger(bundle.db, "cheap.only@contoso.com")
    assert row["deployment_name"] == "fg-cheap-dep"
    assert row["requested_model"] == "fg-test-model"
    assert row["usage_source"] == "upstream"

    # Ledger write failure must not turn the (already billed) upstream 200 into a 502
    def _boom(**_kw: Any) -> dict[str, Any]:
        raise RuntimeError("sqlite disk I/O error")

    monkeypatch.setattr(bundle.telemetry, "record_invocation", _boom)
    resp2 = asyncio.run(_call())
    assert resp2.status_code == 200
    assert bundle.proxy.limiter._inflight_usd == {}


def test_model_filter_blocks_when_no_granted_deployment_is_routable(
    app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bundle = app_bundle
    _add_resource_and_deployments(bundle.db, [("fg-a-dep", "fg-shared-model", 500)], res_id="res-golive-a", res_name="fg-golive-a")
    _add_resource_and_deployments(bundle.db, [("fg-b-dep", "fg-shared-model", 500)], res_id="res-golive-b", res_name="fg-golive-b")
    # Granted ONLY fg-b-dep, but ONLY allowed to use resource A -> no routable granted deployment
    _add_principal(bundle.db, "split@contoso.com", "fg-vk-split", allowed_models=["fg-b-dep"], allowed_resources=["fg-golive-a"])
    _install_live_upstream(bundle, monkeypatch, lambda req: pytest.fail("upstream must not be called"))

    req = _make_request("/v1/chat/completions", {"model": "fg-shared-model", "messages": "hi"}, {"Authorization": "Bearer fg-vk-split"})
    resp = asyncio.run(bundle.proxy.handle_request(req, "chat"))
    assert resp.status_code == 403
    assert json.loads(resp.body)["error"]["code"] == "model_not_permitted"
    assert bundle.proxy.limiter._inflight_usd == {}


def test_dry_run_never_calls_upstream_and_is_marked_simulated(
    app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bundle = app_bundle
    _add_resource_and_deployments(bundle.db, [("fg-dry-dep", "gpt-5.4", 100)])
    _add_principal(bundle.db, "dry@contoso.com", "fg-vk-dry", allowed_models=["fg-dry-dep"])
    _install_live_upstream(bundle, monkeypatch, lambda req: pytest.fail("X-FG-Dry-Run must never reach upstream"))
    req = _make_request("/v1/responses", {"model": "fg-dry-dep", "input": "hi"}, {"Authorization": "Bearer fg-vk-dry", "X-FG-Dry-Run": "1"})
    resp = asyncio.run(bundle.proxy.handle_request(req, "responses"))
    assert resp.status_code == 200
    assert resp.headers.get("X-FG-Dry-Run") == "simulated"
    row = _last_ledger(bundle.db, "dry@contoso.com")
    assert row["prompt_preview"].startswith("[Governed Sandbox Inference]")
    from foundry_guard.ledger_and_topology import is_simulated_row

    assert is_simulated_row(row) is True


def test_budget_reservation_released_exactly_once(app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _, bundle = app_bundle
    proxy = bundle.proxy
    _add_principal(bundle.db, "budget@contoso.com", "fg-vk-budget", economy_fallback_model="gpt-4.1-mini")
    releases: list[str] = []
    orig_release = proxy.limiter.release_budget
    monkeypatch.setattr(proxy.limiter, "release_budget", lambda e, c: (releases.append(e), orig_release(e, c)))

    async def _call(body: dict[str, Any]) -> Any:
        resp = await proxy.handle_request(_make_request("/v1/responses", body, {"Authorization": "Bearer fg-vk-budget"}), "responses")
        if hasattr(resp, "body_iterator"):
            await _drain(resp)
        return resp

    # Sandbox non-stream and stream: one release each
    assert asyncio.run(_call({"model": "gpt-5.4", "input": "a"})).status_code == 200
    assert releases == ["budget@contoso.com"]
    assert asyncio.run(_call({"model": "gpt-5.4", "input": "b", "stream": True})).status_code == 200
    assert releases == ["budget@contoso.com", "budget@contoso.com"]

    # Reservation refused -> economy fallback proceeds WITHOUT a reservation -> NO release (no phantom decrement)
    monkeypatch.setattr(proxy.limiter, "reserve_budget", lambda *a, **k: (False, "Daily budget cap reached"))
    fb = asyncio.run(_call({"model": "gpt-5.4", "input": "c"}))
    assert fb.status_code == 200
    assert fb.headers.get("X-FG-Budget-Fallback") == "gpt-5.4->gpt-4.1-mini"
    assert len(releases) == 2
    assert proxy.limiter._inflight_usd == {}


def test_count_tokens_contract(app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _, bundle = app_bundle
    _add_resource_and_deployments(bundle.db, [("claude-ct-dep", "claude-sonnet-4.5", 999)])
    _add_principal(bundle.db, "ct@contoso.com", "fg-vk-ct")
    _add_principal(bundle.db, "ct.frozen@contoso.com", "fg-vk-ct-frozen", status="frozen")
    seen: list[httpx.Request] = []
    state = {"status": 200}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if state["status"] == 404:
            return httpx.Response(404, json={"error": {"code": "404", "message": "Resource not found"}})
        return httpx.Response(200, json={"input_tokens": 1234})

    _install_live_upstream(bundle, monkeypatch, handler)
    with bundle.db.connect() as conn:
        before = conn.execute("SELECT COUNT(*) AS c FROM request_ledger").fetchone()["c"]

    body = {"model": "claude-sonnet-4.5", "messages": [{"role": "user", "content": "count me"}]}
    resp = asyncio.run(bundle.proxy.handle_count_tokens(_make_request("/v1/messages/count_tokens", body, {"Authorization": "Bearer fg-vk-ct"})))
    assert resp.status_code == 200
    assert json.loads(resp.body) == {"input_tokens": 1234}
    assert str(seen[-1].url) == f"{RES_ENDPOINT}/anthropic/v1/messages/count_tokens"
    assert seen[-1].headers["anthropic-version"] == "2023-06-01"
    assert json.loads(seen[-1].content)["model"] == "claude-ct-dep"

    state["status"] = 404
    resp404 = asyncio.run(
        bundle.proxy.handle_count_tokens(
            _make_request(f"/res/{RES_NAME}/anthropic/v1/messages/count_tokens", body, {"Authorization": "Bearer fg-vk-ct"}),
            pinned_resource=RES_NAME,
        )
    )
    assert resp404.status_code == 404
    assert json.loads(resp404.body)["error"]["type"] == "not_found_error"

    frozen = asyncio.run(bundle.proxy.handle_count_tokens(_make_request("/v1/messages/count_tokens", body, {"Authorization": "Bearer fg-vk-ct-frozen"})))
    assert frozen.status_code == 403
    unauth = asyncio.run(bundle.proxy.handle_count_tokens(_make_request("/v1/messages/count_tokens", body, {"Authorization": "Bearer nope"})))
    assert unauth.status_code == 401

    with bundle.db.connect() as conn:
        after = conn.execute("SELECT COUNT(*) AS c FROM request_ledger").fetchone()["c"]
    assert after == before  # count_tokens never writes ledger rows / cost


# --------------------------------------------------------------------------------------------------------------------
# Items 9 / 10: X-Forwarded-For parsing and env key scoping
# --------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "peer, headers, expected",
    [
        ("127.0.0.1", {"X-Forwarded-For": "6.6.6.6, 203.0.113.9, 172.18.0.2"}, "203.0.113.9"),  # right-most untrusted
        ("127.0.0.1", {"X-Forwarded-For": "203.0.113.9, not-an-ip"}, "203.0.113.9"),  # invalid entries skipped
        ("127.0.0.1", {"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "198.51.100.1"}, "198.51.100.1"),
        ("127.0.0.1", {"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "garbage"}, "1.1.1.1"),
        ("8.8.8.8", {"X-Forwarded-For": "6.6.6.6", "CF-Connecting-IP": "6.6.6.7"}, "8.8.8.8"),  # untrusted peer: headers ignored
        ("127.0.0.1", {}, "127.0.0.1"),
    ],
)
def test_extract_client_ip_walks_xff_from_the_right(peer: str, headers: dict[str, str], expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FG_TRUSTED_PROXIES", raising=False)
    req = _make_request("/v1/responses", {}, headers, client_host=peer)
    assert GovernedInferenceProxy._extract_client_ip(req) == expected


def test_env_api_key_only_sent_to_matching_endpoint_host(app_bundle: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _, bundle = app_bundle
    proxy = GovernedInferenceProxy(bundle.db, bundle.telemetry, bundle.alerts, token_provider=lambda: None, azure_ctl=None)
    row = {"endpoint": RES_ENDPOINT, "disable_local_auth": 0, "security_mode": "key_vault"}
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "env-static-key")
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    assert proxy._resolve_resource_auth_headers(row) is None
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://someone-else.openai.azure.com/")
    assert proxy._resolve_resource_auth_headers(row) is None
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", RES_ENDPOINT.upper() + "/")
    assert proxy._resolve_resource_auth_headers(row) == {"api-key": "env-static-key", "Content-Type": "application/json"}


# --------------------------------------------------------------------------------------------------------------------
# Item 13: voice copilot override allowlist, atomic execution, no demo-email default
# --------------------------------------------------------------------------------------------------------------------
def test_voice_override_allowlist_atomic_claim_and_no_default_target(client: TestClient, app_bundle: tuple[Any, Any]) -> None:
    _, bundle = app_bundle
    no_target = client.post("/api/v1/voice/command", json={"transcript": "立刻冻结那个人的权限"}).json()
    assert no_target["blueprint"] is None
    assert no_target["error"]["code"] == "target_principal_missing"
    unknown = client.post("/api/v1/voice/command", json={"transcript": "freeze ghost@nowhere.example now"}).json()
    assert unknown["blueprint"] is None
    assert unknown["error"]["code"] == "target_principal_not_found"

    plan = client.post("/api/v1/voice/command", json={"transcript": "立刻冻结 bob@contoso.com 的权限"}).json()
    bp_id = plan["blueprint"]["id"]
    res = client.post(
        "/api/v1/voice/execute-plan",
        json={
            "blueprint_id": bp_id,
            "confirmed_by": "secops@contoso.com",
            "override_params": {"target_email": "alice@contoso.com", "action": "provision_foundry_deployment", "rotate_keys": True},
        },
    )
    assert res.status_code == 200
    out = res.json()
    assert out["frozen_principal"] == "bob@contoso.com"
    assert out["rotation"] is None
    assert set(out["ignored_override_keys"]) == {"target_email", "action", "rotate_keys"}
    with bundle.db.connect() as conn:
        assert conn.execute("SELECT status FROM principals WHERE email = 'alice@contoso.com'").fetchone()["status"] == "active"
        assert conn.execute("SELECT status FROM principals WHERE email = 'bob@contoso.com'").fetchone()["status"] == "frozen"

    # Idempotent replay of an executed blueprint returns the stored outcome
    assert client.post("/api/v1/voice/execute-plan", json={"blueprint_id": bp_id}).json()["frozen_principal"] == "bob@contoso.com"

    # A blueprint already claimed by another executor (status=executing) cannot be executed twice
    plan2 = client.post("/api/v1/voice/command", json={"transcript": "freeze alice@contoso.com"}).json()
    with bundle.db.connect() as conn:
        conn.execute("UPDATE execution_blueprints SET status = 'executing' WHERE id = ?", (plan2["blueprint"]["id"],))
    dup = client.post("/api/v1/voice/execute-plan", json={"blueprint_id": plan2["blueprint"]["id"]})
    assert dup.status_code == 400
    with bundle.db.connect() as conn:
        assert conn.execute("SELECT status FROM principals WHERE email = 'alice@contoso.com'").fetchone()["status"] == "active"

    # Provisioning overrides: allowlisted fields apply, execute_live_azure is ignored
    prov = client.post("/api/v1/voice/command", json={"transcript": "在瑞典中部部署一个 gpt-5.4，120K TPM"}).json()
    exec_prov = client.post(
        "/api/v1/voice/execute-plan",
        json={
            "blueprint_id": prov["blueprint"]["id"],
            "override_params": {"deployment_name": "gpt-5.4-voice-qa", "capacity_tpm_k": 50, "execute_live_azure": True},
        },
    )
    assert exec_prov.status_code == 200
    assert exec_prov.json()["deployment"]["deployment_name"] == "gpt-5.4-voice-qa"
    assert exec_prov.json()["ignored_override_keys"] == ["execute_live_azure"]


def test_foundry_model_metrics_claude_selected_without_double_counting_openai() -> None:
    """Claude on Foundry emits ModelRequests/InputTokens/OutputTokens (no AzureOpenAI*): the collector must read them,
    while OpenAI buckets that also carry generic metrics keep using AzureOpenAI* only."""
    from foundry_guard.omni_collectors import FOUNDRY_MODEL_METRICS, select_foundry_model_series

    assert {"ModelRequests", "InputTokens", "OutputTokens"}.issubset(set(FOUNDRY_MODEL_METRICS))

    claude_cell = {
        "reqs": 0,
        "prompt": 0,
        "output": 0,
        "cache_read": 900,
        "fm_reqs": 12,
        "fm_in": 3000,
        "fm_out": 9000,
        "fm_cache_write_short": 400,
        "fm_cache_write_long": 150,
    }
    use_fm, fm = select_foundry_model_series(claude_cell)
    assert use_fm is True
    assert fm == {"reqs": 12, "uncached_in": 3000, "output": 9000, "cache_write_short": 400, "cache_write_long": 150}

    openai_cell = {"reqs": 5, "prompt": 2000, "output": 300, "cache_read": 0, "fm_reqs": 5, "fm_in": 2000, "fm_out": 300}
    use_fm2, _ = select_foundry_model_series(openai_cell)
    assert use_fm2 is False

    empty_cell = {"reqs": 0, "prompt": 0, "output": 0}
    assert select_foundry_model_series(empty_cell)[0] is False
