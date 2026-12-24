"""Go-live hardening regression tests (v6.5.1): auth/health leaks, /join key delivery, Cloudflare Access binding,
Claude Code Foundry mode, Copilot AI-Credits dual price list, FinOps reconciliation and Anthropic route table."""

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from foundry_guard.main import create_app


RAW_VK_RE = re.compile(r"fg-vk-[0-9a-f]{24}")

# Test-only 2048-bit RSA key (two random 1024-bit primes generated offline with Miller-Rabin). NEVER use for real.
_P = int(
    "dead1640f00d80bd45d34c4364c398bdf4cc6e245fa83f295ed8e49ca13444e1dc3bc0a37e16c66b962a75ea619a947ed820874c4d42ede9c8955e0937188221"
    "404246d7fdb544dd750a90fa1e5758842565aee354dcefcab424716726bc5d600236e3cb460fc46a8d044a140ec288cc521c269ec58e299205114c80d5b736cd",
    16,
)
_Q = int(
    "ee40ef5e54022bba7a0644d7d3554baaad391831fceb3e289aca36313aeb387c17756d439627feb47a26084e6882277a75c87c15a3c141fbfd84e4b6df902ef9"
    "c5f1d0e72e0dd0f4b28c73c55fade59822661eb3ad7ea90587d9fc306cbdd7b6b6ace89bfbfdbe0f47661775bd5c805eea9c5070ddb05370c87376d527363503",
    16,
)
_E = 65537
_N = _P * _Q
_D = pow(_E, -1, (_P - 1) * (_Q - 1))
_KID = "fg-test-kid-1"
TEAM = "acme-test.cloudflareaccess.com"
AUD = "aud-tag-0123456789abcdef"


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _int_b64u(v: int) -> str:
    return _b64u(v.to_bytes((v.bit_length() + 7) // 8, "big"))


def _jwks() -> dict[str, Any]:
    return {"keys": [{"kty": "RSA", "kid": _KID, "alg": "RS256", "use": "sig", "n": _int_b64u(_N), "e": _int_b64u(_E)}]}


def _sign_jwt(claims: dict[str, Any], header: dict[str, Any] | None = None) -> str:
    from foundry_guard.cf_access import emsa_pkcs1_v1_5_sha256

    hdr = header or {"alg": "RS256", "kid": _KID, "typ": "JWT"}
    signing_input = f"{_b64u(json.dumps(hdr).encode())}.{_b64u(json.dumps(claims).encode())}"
    k_len = (_N.bit_length() + 7) // 8
    em = emsa_pkcs1_v1_5_sha256(signing_input.encode("ascii"), k_len)
    sig = pow(int.from_bytes(em, "big"), _D, _N).to_bytes(k_len, "big")
    return f"{signing_input}.{_b64u(sig)}"


def _claims(email: str, **over: Any) -> dict[str, Any]:
    now = int(time.time())
    base = {"aud": [AUD], "email": email, "exp": now + 600, "iat": now, "nbf": now - 5, "iss": f"https://{TEAM}", "sub": "u-1"}
    base.update(over)
    return base


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    for k in ("FG_REQUIRE_CONSOLE_AUTH", "FG_ADMIN_PASSCODE", "FG_MEMBER_PASSCODE", "FG_CF_ACCESS_TEAM_DOMAIN", "FG_CF_ACCESS_AUD", "FG_PUBLIC_ORIGIN"):
        monkeypatch.delenv(k, raising=False)
    app = create_app(db_path=str(tmp_path / "golive.db"))
    return TestClient(app)


def _create_link(c: TestClient, email: str = "carol@contoso.com", headers: dict[str, str] | None = None) -> dict[str, Any]:
    lnk = c.post(
        "/api/v1/onboarding/links",
        headers=headers or {},
        json={"email": email, "display_name": "Carol", "recommended_harnesses": ["codex", "claude-code"]},
    )
    assert lnk.status_code == 200, lnk.text
    return lnk.json()


def _lease_vk(c: TestClient, bootstrap_cmd: str, device_fp: str = "golive-test-fp-01") -> str:
    code = re.search(r"code=(fgr_[A-Za-z0-9_\-]+)", bootstrap_cmd)
    assert code
    lease = c.post("/api/v1/onboarding/lease", json={"code": code.group(1), "device_fp": device_fp, "hostname": "ws", "os_family": "linux"})
    assert lease.status_code == 200, lease.text
    vk = lease.json()["virtual_key"]
    assert vk.startswith("fg-vk-")
    return vk


# --- 1. Unauthenticated health is minimal; session endpoint leaks no az identity ---
def test_unauthenticated_health_is_minimal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "golive-admin-pass-1")
    app = create_app(db_path=str(tmp_path / "health.db"))
    with TestClient(app) as c:
        h = c.get("/api/v1/health")
        assert h.status_code == 200
        body = h.json()
        assert set(body.keys()) == {"status", "db_integrity", "version", "git_sha", "require_console_auth"}
        assert body["db_integrity"] == "ok" and body["status"] == "ok"

        sess = c.get("/api/v1/auth/session").json()
        assert sess["authenticated"] is False
        assert sess["email"] == ""
        assert "tenant" not in json.dumps(sess).lower()

        tok = c.post("/api/v1/auth/login", json={"email": "admin@contoso.com", "passcode": "golive-admin-pass-1"}).json()["session_token"]
        full = c.get("/api/v1/health", headers={"X-FG-Session": tok}).json()
        assert "azure" in full and "workspace_mode" in full


# --- 2. Login role decided by server; client role ignored ---
def test_login_role_is_server_decided(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "golive-admin-pass-2")
    monkeypatch.setenv("FG_MEMBER_PASSCODE", "golive-member-pass-2")
    app = create_app(db_path=str(tmp_path / "roles.db"))
    with TestClient(app) as c:
        adm = c.post("/api/v1/auth/login", json={"passcode": "golive-admin-pass-2", "role": "member"}).json()
        assert adm["role"] == "admin"
        mem = c.post("/api/v1/auth/login", json={"passcode": "golive-member-pass-2", "role": "admin"}).json()
        assert mem["role"] == "member"
        assert c.post("/api/v1/auth/login", json={"passcode": "nope", "role": "admin"}).status_code == 401
        # Member cannot mutate even though it asked for admin
        r = c.post("/api/v1/principals", headers={"X-FG-Session": mem["session_token"]}, json={"email": "x@contoso.com", "display_name": "X"})
        assert r.status_code == 403


# --- 3. GET /gateways never un-archives ---
def test_get_gateways_does_not_unarchive(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    state_base = Path(bundle.db.db_path).resolve().parent
    gw_dir = state_base / "gateway-litellm-4000"
    gw_dir.mkdir(parents=True, exist_ok=True)
    (gw_dir / "docker-compose.yml").write_text("services:\n  litellm:\n    image: litellm\n", encoding="utf-8")
    archived_at = "2026-12-04T03:05:00Z"
    with bundle.db.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO gateway_nodes (
                id, name, engine, target_type, host, os_family, port, endpoint, action,
                skipped_install, detected_version, synced_models_count, last_checked_at,
                upstream_mode, upstream_resource_name, upstream_region, archived_at
            ) VALUES ('gw-golive-ll', 'LITELLM (localhost:4000)', 'litellm', 'local', 'localhost', 'linux',
                4000, 'http://127.0.0.1:4000', 'deployed', 1, 'v1', 1, '2026-12-04T03:00:00Z', 'fg_bridge', '', 'multi', ?)
            """,
            (archived_at,),
        )
    poll = {"gw-golive-ll": {"status": "unreachable:ConnectError", "polled_at": "2026-12-04T03:04:00Z"}}
    bundle.db.set_setting("gateway_poll_status", poll)

    res = client.get("/api/v1/gateways").json()
    assert all(g["id"] != "gw-golive-ll" for g in res["items"])
    arch = next(g for g in res["archived_items"] if g["id"] == "gw-golive-ll")
    assert arch["local_compose_present"] is True
    with bundle.db.connect() as conn:
        assert conn.execute("SELECT archived_at FROM gateway_nodes WHERE id = 'gw-golive-ll'").fetchone()[0] == archived_at
    assert bundle.db.get_setting("gateway_poll_status") == poll


# --- 4. /join: default single use, no raw key in redeem / rotate responses ---
def test_join_redeem_returns_no_raw_key_and_default_single_use(client: TestClient) -> None:
    lnk = _create_link(client)
    assert lnk["max_uses"] == 1
    red = client.post("/api/v1/onboarding/redeem", json={"token": lnk["token_once"], "selected_harnesses": ["codex", "claude-code"]})
    assert red.status_code == 200, red.text
    body = red.json()
    assert "me_session_token_once" not in body
    assert not RAW_VK_RE.search(red.text)
    assert body["key_delivery"] == "device_bound_lease"
    # second use of a default (max_uses=1) link is rejected
    again = client.post("/api/v1/onboarding/redeem", json={"token": lnk["token_once"]})
    assert again.status_code == 400

    vk = _lease_vk(client, body["bootstrap_command_macos_linux"])
    rot = client.post("/api/v1/me/rotate-key", headers={"X-FG-Me-Token": vk})
    assert rot.status_code == 200, rot.text
    assert "virtual_key_once" not in rot.json()
    assert not RAW_VK_RE.search(rot.text)
    assert "bootstrap_command_macos_linux" in rot.json()
    me_sess = rot.json()["me_portal_session_token"]
    regen = client.post("/api/v1/me/regenerate-bootstrap", headers={"X-FG-Me-Token": me_sess}, json={"selected_harnesses": ["codex"]})
    assert regen.status_code == 200
    assert not RAW_VK_RE.search(regen.text)


# --- 5. Cloudflare Access JWT verification vectors ---
def test_cf_access_rs256_verify_vectors() -> None:
    from foundry_guard.cf_access import parse_jwks, verify_jwt

    keys = parse_jwks(_jwks())
    iss = f"https://{TEAM}"
    good = _sign_jwt(_claims("Carol@Contoso.com"))
    claims = verify_jwt(good, keys, issuer=iss, audience=AUD)
    assert claims and claims["email"] == "Carol@Contoso.com"

    h, p, s = good.split(".")
    tampered_payload = _b64u(json.dumps(_claims("mallory@contoso.com")).encode())
    assert verify_jwt(f"{h}.{tampered_payload}.{s}", keys, issuer=iss, audience=AUD) is None
    assert verify_jwt(_sign_jwt(_claims("carol@contoso.com", aud=["other-aud"])), keys, issuer=iss, audience=AUD) is None
    assert verify_jwt(_sign_jwt(_claims("carol@contoso.com", exp=int(time.time()) - 3600)), keys, issuer=iss, audience=AUD) is None
    assert verify_jwt(_sign_jwt(_claims("carol@contoso.com", iss="https://evil.cloudflareaccess.com")), keys, issuer=iss, audience=AUD) is None
    assert verify_jwt(_sign_jwt(_claims("carol@contoso.com"), header={"alg": "none", "kid": _KID}), keys, issuer=iss, audience=AUD) is None
    assert verify_jwt(_sign_jwt(_claims("carol@contoso.com"), header={"alg": "RS256", "kid": "unknown"}), keys, issuer=iss, audience=AUD) is None


def test_redeem_requires_matching_access_identity_when_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from foundry_guard import cf_access

    monkeypatch.setenv("FG_CF_ACCESS_TEAM_DOMAIN", TEAM)
    monkeypatch.setenv("FG_CF_ACCESS_AUD", AUD)
    cf_access.clear_jwks_cache()
    monkeypatch.setattr(cf_access, "_jwks_fetcher_override", lambda _team: _jwks())

    lnk = _create_link(client, email="carol@contoso.com")
    tok = lnk["token_once"]
    # forged plain email header alone is never trusted
    r0 = client.post("/api/v1/onboarding/redeem", headers={"Cf-Access-Authenticated-User-Email": "carol@contoso.com"}, json={"token": tok})
    assert r0.status_code == 403 and r0.json()["code"] == "access_identity_mismatch"
    r1 = client.post("/api/v1/onboarding/redeem", headers={"Cf-Access-Jwt-Assertion": _sign_jwt(_claims("mallory@contoso.com"))}, json={"token": tok})
    assert r1.status_code == 403 and r1.json()["code"] == "access_identity_mismatch"
    ok = client.post("/api/v1/onboarding/redeem", headers={"Cf-Access-Jwt-Assertion": _sign_jwt(_claims("Carol@Contoso.com"))}, json={"token": tok})
    assert ok.status_code == 200, ok.text

    vk = _lease_vk(client, ok.json()["bootstrap_command_macos_linux"])
    # /me key-revealing actions need the matching Access identity too (cookie fallback)
    assert client.post("/api/v1/me/rotate-key", headers={"X-FG-Me-Token": vk}).status_code == 403
    client.cookies.set("CF_Authorization", _sign_jwt(_claims("carol@contoso.com")))
    assert client.post("/api/v1/me/rotate-key", headers={"X-FG-Me-Token": vk}).status_code == 200
    cf_access.clear_jwks_cache()


# --- 6. Claude Code settings in Microsoft Foundry mode ---
def test_claude_code_settings_use_foundry_mode(client: TestClient) -> None:
    from foundry_guard.harness_and_onboarding import FG_VIRTUAL_KEY_PLACEHOLDER, build_claude_code_foundry_settings

    existing = {
        "theme": "dark",
        "apiKeyHelper": "~/.foundry-guard/get-governed-key.sh",
        "env": {"ANTHROPIC_BASE_URL": "http://old", "ANTHROPIC_AUTH_TOKEN": "x", "ANTHROPIC_MODEL": "m", "ANTHROPIC_FOUNDRY_RESOURCE": "r", "MY_VAR": "keep"},
    }
    out = build_claude_code_foundry_settings(existing, "https://fg.example.com", ["gpt-5.4", "claude-opus-4-1", "claude-sonnet-4-5"])
    env = out["env"]
    assert env["CLAUDE_CODE_USE_FOUNDRY"] == "1"
    assert env["ANTHROPIC_FOUNDRY_BASE_URL"] == "https://fg.example.com/anthropic"
    assert env["ANTHROPIC_FOUNDRY_API_KEY"] == FG_VIRTUAL_KEY_PLACEHOLDER
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "claude-opus-4-1"
    assert env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "claude-sonnet-4-5"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "claude-sonnet-4-5"
    for gone in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL", "ANTHROPIC_FOUNDRY_RESOURCE"):
        assert gone not in env
    assert env["MY_VAR"] == "keep" and out["theme"] == "dark" and "apiKeyHelper" not in out

    # Server-rendered manifest never contains the raw key
    lnk = _create_link(client, email="dave@contoso.com")
    red = client.post("/api/v1/onboarding/redeem", json={"token": lnk["token_once"]}).json()
    vk = _lease_vk(client, red["bootstrap_command_macos_linux"], device_fp="golive-test-fp-02")
    man = client.get("/api/v1/me/client-manifest", headers={"X-FG-Me-Token": vk})
    assert man.status_code == 200
    assert vk not in man.text
    settings = json.loads(man.json()["rendered_configs"][".claude/settings.json"])
    assert settings["env"]["CLAUDE_CODE_USE_FOUNDRY"] == "1"
    assert settings["env"]["ANTHROPIC_FOUNDRY_BASE_URL"].endswith("/anthropic")
    assert "ANTHROPIC_BASE_URL" not in settings["env"]


# --- 9. Copilot AI Credits parser & dual price list ---
def test_copilot_ai_credit_parser_and_dual_price_comparison(client: TestClient) -> None:
    from foundry_guard.github_copilot_governance import build_dual_price_comparison, parse_ai_credit_usage
    from foundry_guard.pricing_and_telemetry import TelemetryEngine

    db = client.app.state.live_bundle.db
    with db.connect() as conn:
        priced = str(conn.execute("SELECT model_name FROM model_pricing ORDER BY model_name LIMIT 1").fetchone()[0])
    tel = TelemetryEngine(db)

    camel = {
        "usageItems": [
            {"product": "copilot", "sku": "ai_credits", "model": priced, "unitType": "credits", "pricePerUnit": 0.01,
             "grossAmount": 5.0, "discountAmount": 1.0, "netAmount": 4.0, "tokenInput": 100000, "tokenOutput": 20000,
             "tokenCacheRead": 50000, "tokenCacheWrite": 0},
            {"product": "copilot", "sku": "ai_credits", "model": "acme-unknown-model-x", "netAmount": 1.5, "tokenInput": 1000, "tokenOutput": 10},
        ]
    }
    parsed = parse_ai_credit_usage(camel)
    assert parsed["ok"] and len(parsed["items"]) == 2
    snake = parse_ai_credit_usage({"usage_items": [{"model": priced, "net_amount": 2, "token_input": 10, "token_output": 5, "token_cache_read": 1, "token_cache_write": 2}]})
    assert snake["ok"] and snake["items"][0]["tokens"] == {"input": 10, "output": 5, "cache_read": 1, "cache_write": 2}
    assert parse_ai_credit_usage([{"model": priced, "tokenInput": 1}])["ok"]
    assert parse_ai_credit_usage({"unexpected": 1})["ok"] is False

    cmp_ = build_dual_price_comparison(parsed, tel, scope={"type": "org", "slug": "contoso"}, period={"year": 2026, "month": 12})
    assert cmp_["available"] is True
    rows = {r["model"]: r for r in cmp_["rows"]}
    assert rows[priced]["github_net_usd"] == 4.0 and rows[priced]["github_confidence"] == "actual"
    assert rows[priced]["foundry_status"] == "ok" and rows[priced]["foundry_confidence"] == "estimate"
    assert rows[priced]["foundry_equivalent_usd"] is not None
    assert rows["acme-unknown-model-x"]["foundry_status"] == "no_equivalent"
    assert rows["acme-unknown-model-x"]["foundry_equivalent_usd"] is None

    # Net amounts without token detail -> unavailable, and no fallback numbers anywhere
    no_tok = build_dual_price_comparison(parse_ai_credit_usage({"usageItems": [{"model": priced, "netAmount": 39.0}]}), tel)
    assert no_tok["available"] is False and no_tok["rows"] == []
    assert no_tok["totals"] == {"github_net_usd": 0.0, "foundry_equivalent_usd": 0.0, "models_without_equivalent": 0}

    summary = client.get("/api/v1/github-copilot").json()
    shadow = summary["commercial_shadow_eval"]
    assert shadow["available"] is False
    for legacy in ("observed_classic_pru", "external_enterprise_1seat_usd", "self_hosted_foundry_cached_usd"):
        assert legacy not in shadow
    assert "dual_price_comparison" in summary
    assert summary["quota_data_label"] == "unofficial"


def test_copilot_dual_price_unavailable_without_billing_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from foundry_guard.database import Database
    from foundry_guard.github_copilot_governance import GitHubCopilotGovernanceEngine

    monkeypatch.setenv("FG_AZURE_MODE", "live")
    gov = GitHubCopilotGovernanceEngine(Database(str(tmp_path / "gov.db")), None, session_store_path=tmp_path / "missing.db")
    monkeypatch.setattr(gov, "_discover_gh_keyring_logins", lambda: [])
    monkeypatch.setattr(gov, "_get_gh_token_for_user", lambda u="": "")
    summ = gov.get_summary(workspace_mode="azure_live")
    dp = summ["dual_price_comparison"]
    assert dp["available"] is False and dp["source"] == "none" and dp["rows"] == []


# --- 10. FinOps reconciliation (stubbed Cost Management) ---
def test_finops_reconciliation_with_stubbed_cost_management(client: TestClient) -> None:
    from datetime import datetime, timezone

    from foundry_guard.finops_reconciliation import _effective_subscriptions, build_finops_reconciliation

    db = client.app.state.live_bundle.db
    subs = _effective_subscriptions(db)
    assert subs
    with db.connect() as conn:
        res = conn.execute(
            f"SELECT name, subscription_id FROM foundry_resources WHERE subscription_id IN ({','.join('?' * len(subs))}) LIMIT 1",
            subs,
        ).fetchone()
    res_name, sub = (str(res["name"]), str(res["subscription_id"])) if res else ("res-golive-fake", subs[0])

    class _Ctl:
        def get_bearer_token(self, scope: str = "", *, subscription_id: str = "", tenant_override: str = "") -> str:
            return "arm-token"

    today = datetime(2026, 12, 24, tzinfo=timezone.utc)

    def _ok_post(url: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        assert body["type"] == "ActualCost" and body["dataset"]["granularity"] == "Daily"
        if f"/subscriptions/{sub}/" not in url:
            return 200, {"properties": {"columns": [], "rows": []}}
        return 200, {
            "properties": {
                "columns": [{"name": "Cost"}, {"name": "CostUSD"}, {"name": "ResourceId"}, {"name": "UsageDate"}, {"name": "Currency"}],
                "rows": [[12.5, 12.5, f"/subscriptions/{sub}/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/{res_name}", 20261223, "USD"]],
            }
        }

    rep = build_finops_reconciliation(db, _Ctl(), days=3, http_post=_ok_post, today=today)
    assert rep["available"] is True
    row = next(r for r in rep["rows"] if r["date"] == "2026-12-23" and r["resource_name"].lower() == res_name.lower())
    assert row["actual"] == 12.5 and row["actual_currency"] == "USD" and row["currency_mismatch"] is False

    rep403 = build_finops_reconciliation(db, _Ctl(), days=3, http_post=lambda u, h, b: (403, {}), today=today)
    assert rep403["available"] is False
    assert any("Cost Management Reader" in e["message"] for e in rep403["errors"])

    assert client.get("/api/v1/finops/reconciliation?days=7").status_code == 200


# --- C1. Anthropic / Foundry-mode routes registered before catch-alls ---
def test_anthropic_foundry_routes_registered_before_catch_alls(client: TestClient) -> None:
    paths: list[tuple[str, set[str]]] = [(getattr(r, "path", ""), set(getattr(r, "methods", None) or [])) for r in client.app.routes]
    idx = {p: i for i, (p, _m) in reversed(list(enumerate(paths)))}
    required = [
        "/anthropic/v1/messages",
        "/res/{resource_name}/anthropic/v1/messages",
        "/v1/messages/count_tokens",
        "/anthropic/v1/messages/count_tokens",
        "/res/{resource_name}/v1/messages/count_tokens",
        "/res/{resource_name}/anthropic/v1/messages/count_tokens",
    ]
    for p in required:
        assert p in idx, p
        assert "POST" in paths[idx[p]][1]
        assert idx[p] < idx["/v1/{unmatched_v1:path}"]
        assert idx[p] < idx["/res/{resource_name}/v1/{unmatched_v1:path}"]

    r = client.post("/anthropic/v1/messages", json={"model": "claude-sonnet-4-5", "max_tokens": 8, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code != 404
    r2 = client.post("/v1/messages/count_tokens", json={"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]})
    assert r2.status_code != 404
