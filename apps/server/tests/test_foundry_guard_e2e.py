from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from foundry_guard.main import create_app
from foundry_guard.pricing_and_telemetry import extract_4d_tokens


REPO_ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP_SH = REPO_ROOT / "packages" / "bootstrap" / "bootstrap-gateway.sh"
CODEX_SYNC_PY = REPO_ROOT / "packages" / "codex-sync" / "foundry-codex-sync.py"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    db_file = tmp_path / "test_foundry_guard.db"
    app = create_app(db_path=str(db_file))
    return TestClient(app)


def test_4d_token_extraction_across_openai_and_anthropic_formats() -> None:
    # 1. OpenAI Responses API usage with cached_tokens & reasoning_tokens
    openai_usage = {
        "input_tokens": 20000,
        "input_tokens_details": {"cached_tokens": 15000},
        "output_tokens": 1200,
        "output_tokens_details": {"reasoning_tokens": 400},
    }
    res1 = extract_4d_tokens(openai_usage)
    assert res1["uncached_input_tokens"] == 5000
    assert res1["cache_read_tokens"] == 15000
    assert res1["cache_write_tokens"] == 0
    assert res1["output_tokens"] == 1200
    assert res1["reasoning_tokens"] == 400
    assert res1["total_tokens"] == 21200

    # 2. Anthropic-on-Foundry usage with explicit cache_write & cache_read
    claude_usage = {
        "input_tokens": 2000,
        "cache_read_input_tokens": 30000,
        "cache_creation_input_tokens": 8000,
        "output_tokens": 900,
    }
    res2 = extract_4d_tokens(claude_usage)
    assert res2["uncached_input_tokens"] == 2000
    assert res2["cache_read_tokens"] == 30000
    assert res2["cache_write_tokens"] == 8000
    assert res2["output_tokens"] == 900
    assert res2["total_tokens"] == 40900


def test_pulse_diagnostics_remediation_and_dual_key_rotation(client: TestClient) -> None:
    pulse = client.get("/api/v1/pulse").json()
    initial_score = pulse["security_score"]
    assert pulse["window_24h"]["cache_savings_usd"] > 0
    assert len(pulse["watermarks"]) >= 5

    # Enable diagnostics on research resource -> posture score improves
    diag_resp = client.post("/api/v1/foundry/resources/res-westus3-01/enable-diagnostics")
    assert diag_resp.status_code == 200
    assert diag_resp.json()["diagnostic_logging"] == 1
    new_score = client.get("/api/v1/pulse").json()["security_score"]
    assert new_score > initial_score

    # Refresh Entra STS 60m token
    sts_resp = client.post("/api/v1/foundry/resources/res-eastus2-01/refresh-sts-token")
    assert sts_resp.status_code == 200
    assert "expires_at" in sts_resp.json()

    # Execute 6-step zero-downtime Key1 -> Key2 rotation
    rot1 = client.post("/api/v1/foundry/resources/res-eastus2-01/rotate-keys").json()
    assert rot1["previous_slot"] == "key1"
    assert rot1["active_slot"] == "key2"
    assert len(rot1["steps"]) == 6

    # Rotate again -> flips cleanly back to key1
    rot2 = client.post("/api/v1/foundry/resources/res-eastus2-01/rotate-keys").json()
    assert rot2["previous_slot"] == "key2"
    assert rot2["active_slot"] == "key1"


def test_smart_quota_auto_region_switch_and_scaling(client: TestClient) -> None:
    # eastus2 only has 100K remaining for gpt-5.4 (400K total - 300K used), while swedencentral has 650K remaining
    resp = client.post(
        "/api/v1/foundry/deployments",
        json={
            "region": "eastus2",
            "deployment_name": "gpt-5.4-codex-team",
            "model_name": "gpt-5.4",
            "capacity_tpm_k": 250,
            "security_mode": "entra_rbac",
            "sync_gateway": True,
            "sync_codex": True,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["auto_switched_region"] is True
    assert data["region"] == "swedencentral"
    assert client.get("/api/v1/codex/fleet").json()["model"] == "gpt-5.4-codex-team"

    # Scale deployment capacity
    scale_resp = client.patch(f"/api/v1/foundry/deployments/{data['deployment_id']}", json={"capacity_tpm_k": 300})
    assert scale_resp.status_code == 200
    assert scale_resp.json()["capacity_tpm_k"] == 300


def test_least_privilege_proxy_and_multi_ip_theft_auto_freeze(client: TestClient) -> None:
    created = client.post(
        "/api/v1/principals",
        json={
            "email": "charlie@contoso.com",
            "display_name": "Charlie Dev",
            "team": "Mobile",
            "auth_mode": "key_vault",
            "allowed_regions": ["swedencentral"],
            "allowed_models": ["gpt-4.1-mini"],
            "rpm_limit": 30,
            "tpm_limit": 80000,
            "daily_budget_usd": 10.0,
        },
    ).json()
    vk = created["virtual_key"]

    # 1. Calling unpermitted high-cost model claude-sonnet-4.5 is blocked (403)
    forbidden = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {vk}", "X-Forwarded-For": "103.21.10.1", "User-Agent": "codex-cli/1.2"},
        json={"model": "claude-sonnet-4.5", "input": "Explain zero trust"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "model_not_permitted"

    # 2. Calling permitted model gpt-4.1-mini from IP #1 succeeds
    ok1 = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {vk}", "X-Forwarded-For": "103.21.10.1", "User-Agent": "codex-cli/1.2"},
        json={"model": "gpt-4.1-mini", "input": "Write unit test"},
    )
    assert ok1.status_code == 200
    assert ok1.json()["foundry_guard"]["cost_usd"] > 0

    # 3. IP #2 (Tokyo) + IP #3 (Frankfurt) within 5 minutes triggers Multi-IP Token Theft Auto-Freeze!
    ok2 = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {vk}", "X-Forwarded-For": "52.184.22.9"},
        json={"model": "gpt-4.1-mini", "input": "Second geo call"},
    )
    assert ok2.status_code == 200

    ok3 = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {vk}", "X-Forwarded-For": "185.19.88.4"},
        json={"model": "gpt-4.1-mini", "input": "Third geo call triggers kill-switch"},
    )
    assert ok3.status_code == 200

    # 4. Subsequent request is immediately rejected with 403 principal_frozen!
    blocked = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {vk}", "X-Forwarded-For": "103.21.10.1"},
        json={"model": "gpt-4.1-mini", "input": "Should be frozen now"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "principal_frozen"

    alerts_state = client.get("/api/v1/alerts").json()
    assert any("盗刷" in e["title"] for e in alerts_state["events"])


def test_voice_copilot_l0_l1_l2_closed_loop(client: TestClient) -> None:
    # L0 Read-Only command -> immediate answer without confirmation
    r0 = client.post("/api/v1/voice/command", json={"transcript": "帮我看一下今天花了多少钱，缓存省了多少？"}).json()
    assert r0["risk_tier"] == "L0_READ"
    assert r0["requires_confirmation"] is False
    assert "$" in r0["spoken_reply"]

    # L1 Mutating command -> generates Execution Blueprint -> execute-plan provisions model
    r1 = client.post(
        "/api/v1/voice/command",
        json={"transcript": "在瑞典中部部署一个 gpt-5.4，120K TPM，走 Entra 模式并同步到 Codex"},
    ).json()
    assert r1["risk_tier"] == "L1_MUTATE"
    assert r1["requires_confirmation"] is True
    bp_id = r1["blueprint"]["id"]

    exec_res = client.post("/api/v1/voice/execute-plan", json={"blueprint_id": bp_id, "confirmed_by": "eric@contoso.com"})
    assert exec_res.status_code == 200
    assert exec_res.json()["deployment"]["region"] == "swedencentral"

    # L2 Critical command -> emergency freeze + key rotation blueprint
    r2 = client.post(
        "/api/v1/voice/command",
        json={"transcript": "立刻冻结 bob@contoso.com 的权限并紧急轮换密钥"},
    ).json()
    assert r2["risk_tier"] == "L2_CRITICAL"
    exec_l2 = client.post("/api/v1/voice/execute-plan", json={"blueprint_id": r2["blueprint"]["id"]})
    assert exec_l2.status_code == 200
    assert exec_l2.json()["frozen_principal"] == "bob@contoso.com"
    assert exec_l2.json()["rotation"] is not None


def test_idempotent_bootstrap_adopt_vs_dry_run_provision(tmp_path: Path) -> None:
    # Case A: Absent service -> dry-run generates docker-compose & litellm_config.yaml cleanly
    install_dir = tmp_path / "gw-litellm"
    proc_new = subprocess.run(
        [
            "bash",
            str(BOOTSTRAP_SH),
            "--engine",
            "litellm",
            "--port",
            "59411",
            "--install-dir",
            str(install_dir),
            "--dry-run",
            "--json-only",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    report_new = json.loads(proc_new.stdout)
    assert report_new["action"] == "dry_run_prepared"
    assert (install_dir / "docker-compose.yml").exists()
    assert (install_dir / "litellm_config.yaml").exists()

    # Case B: Existing LiteLLM service running on port -> Bootstrapper detects HTTP health & ADOPTS (skips install!)
    class MockLiteLLMHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health/liveliness":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'"I\'m alive!"')
            elif self.path == "/health/readiness":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"healthy","litellm_version":"1.68.2"}')
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    httpd = HTTPServer(("127.0.0.1", 0), MockLiteLLMHandler)
    live_port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        proc_adopt = subprocess.run(
            [
                "bash",
                str(BOOTSTRAP_SH),
                "--engine",
                "litellm",
                "--port",
                str(live_port),
                "--json-only",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        report_adopt = json.loads(proc_adopt.stdout)
        assert report_adopt["existing_detected"] is True
        assert report_adopt["skipped_install"] is True
        assert report_adopt["action"] == "adopted"
        assert report_adopt["detected_version"] == "1.68.2"
    finally:
        httpd.shutdown()


def test_codex_sync_cli_writes_responses_wire_api_and_shell_block(tmp_path: Path) -> None:
    fake_home = tmp_path / "dev-home"
    (fake_home / ".codex").mkdir(parents=True)
    original_toml = '# User original codex config\nmodel = "my-custom-model"\n'
    original_zprofile = "# existing user zprofile\nexport PATH=$PATH:/usr/local/bin\n"
    (fake_home / ".codex" / "config.toml").write_text(original_toml, encoding="utf-8")
    (fake_home / ".zprofile").write_text(original_zprofile, encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(CODEX_SYNC_PY),
            "--home-dir",
            str(fake_home),
            "--base-url",
            "http://127.0.0.1:8787/v1",
            "--model",
            "gpt-5.4",
            "--reasoning-effort",
            "high",
            "--api-key",
            "fg-vk-alice-testkey",
            "--no-os-env",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    summary = json.loads(proc.stdout)
    assert summary["status"] == "synced"
    assert summary["snapshot_id"]
    toml_text = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert 'wire_api = "responses"' in toml_text
    assert 'model = "gpt-5.4"' in toml_text
    assert 'model_reasoning_effort = "high"' in toml_text
    zprofile_text = (fake_home / ".zprofile").read_text(encoding="utf-8")
    assert "fg-vk-alice-testkey" in zprofile_text

    # List snapshots and rollback -> must restore original config.toml and .zprofile byte-for-byte!
    list_proc = subprocess.run(
        [sys.executable, str(CODEX_SYNC_PY), "--home-dir", str(fake_home), "--list-backups"],
        capture_output=True,
        text=True,
        check=True,
    )
    snaps = json.loads(list_proc.stdout)["snapshots"]
    assert len(snaps) == 1
    assert snaps[0]["had_original_config"] is True

    rb_proc = subprocess.run(
        [sys.executable, str(CODEX_SYNC_PY), "--home-dir", str(fake_home), "--rollback", "--no-os-env"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(rb_proc.stdout)["status"] == "rolled_back"
    assert (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8") == original_toml
    assert (fake_home / ".zprofile").read_text(encoding="utf-8") == original_zprofile


def test_gateway_bootstrap_api_and_codex_profile_endpoint(client: TestClient) -> None:
    # Bootstrap NewAPI & LiteLLM via control-plane API (dry-run idempotent mode)
    gw_litellm = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "litellm", "mode": "auto", "port": 59421, "dry_run": True},
    )
    assert gw_litellm.status_code == 200
    assert gw_litellm.json()["engine"] == "litellm"

    gw_newapi = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "newapi", "mode": "auto", "port": 59422, "dry_run": True},
    )
    assert gw_newapi.status_code == 200
    assert gw_newapi.json()["engine"] == "newapi"
    assert len(client.get("/api/v1/gateways").json()["items"]) == 2

    # Verify per-user Codex profile sync endpoint + SPA serving
    prof = client.get("/api/v1/codex/profile?email=alice@contoso.com")
    assert prof.status_code == 200
    assert prof.json()["wire_api"] == "responses"
    assert prof.json()["api_key"].startswith("fg-vk-")

    # Verify Dashboard isolated sandbox sync & one-click rollback API
    sb_sync = client.post("/api/v1/codex/sandbox-sync?email=alice@contoso.com")
    assert sb_sync.status_code == 200
    assert sb_sync.json()["status"] == "synced"
    sb_rb = client.post("/api/v1/codex/sandbox-rollback")
    assert sb_rb.status_code == 200
    assert sb_rb.json()["status"] == "rolled_back"

    spa = client.get("/")
    assert spa.status_code == 200
    assert "Foundry Guard" in spa.text

