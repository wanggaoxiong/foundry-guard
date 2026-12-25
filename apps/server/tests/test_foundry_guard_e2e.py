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


def _bootstrap_code_from_cmd(cmd: str) -> str:
    """Extracts the `fgr_*` redeem code from `curl -fsSL '<origin>/api/v1/onboarding/bootstrap.sh?code=fgr_...' | bash`."""
    return cmd.split("code=", 1)[1].split("'", 1)[0].split('"', 1)[0].split(" ", 1)[0]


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

    # Execute 6-step zero-downtime Key1 -> Key2 rotation (dry-run / twin: honest simulation, slot NEVER flips)
    rot1 = client.post("/api/v1/foundry/resources/res-eastus2-01/rotate-keys").json()
    assert rot1["previous_slot"] == "key1"
    assert rot1["target_slot"] == "key2"
    assert rot1["active_slot"] == rot1["previous_slot"]
    assert rot1["slot_flipped"] is False
    assert rot1["execution_mode"] == "simulated_dry_run"
    assert len(rot1["steps"]) == 6

    # Rotate again -> still a dry-run, active slot remains key1
    rot2 = client.post("/api/v1/foundry/resources/res-eastus2-01/rotate-keys").json()
    assert rot2["previous_slot"] == "key1"
    assert rot2["active_slot"] == "key1"
    assert rot2["slot_flipped"] is False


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
    # v6.6: the multi-IP rule is seeded observe-only (auto_freeze=0) -> explicitly opt into auto-freeze for this scenario
    with client.app.state.demo_bundle.db.connect() as conn:
        conn.execute("UPDATE alert_rules SET auto_freeze = 1 WHERE metric_type = 'multi_ip_anomaly'")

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
    # v6.6 honest rotation: the plan is still reported, but in twin / dry-run the key slot never flips
    rot_l2 = exec_l2.json()["rotation"]
    assert rot_l2 is None or rot_l2.get("slot_flipped") is False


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


def test_voice_ai_disambiguation_gpt_6_242_and_menu_override(client: TestClient) -> None:
    """Regression test for noisy voice ASR: '帮我在美东地区创建gpt 6.242的模型。' -> 'gpt-6.2-sol' + editable menu execution."""
    cmd_resp = client.post(
        "/api/v1/voice/command",
        json={"transcript": "帮我在美东地区创建gpt 6.242的模型。"},
    )
    assert cmd_resp.status_code == 200
    payload = cmd_resp.json()
    assert payload["risk_tier"] == "L1_MUTATE"
    assert payload["disambiguation"]["was_corrected"] is True
    assert "6.242" in payload["disambiguation"]["raw_model_mention"]
    assert payload["disambiguation"]["selected_model"] == "gpt-6.2-sol"
    assert "gpt-6.2-astra" in payload["disambiguation"]["alternatives"]
    assert len(payload["menu_options"]["models"]) >= 10

    # User modifies dropdowns in Menu Spec Sheet (picks gpt-6.2-astra, eastus, 300K TPM) and confirms
    exec_resp = client.post(
        "/api/v1/voice/execute-plan",
        json={
            "blueprint_id": payload["blueprint"]["id"],
            "confirmed_by": "eric@contoso.com",
            "override_params": {
                "region": "eastus",
                "model_name": "gpt-6.2-astra",
                "deployment_name": "gpt-6.2-astra-prod",
                "capacity_tpm_k": 300,
                "sku": "GlobalStandard",
            },
        },
    )
    assert exec_resp.status_code == 200
    dep = exec_resp.json()["deployment"]
    assert dep["model_name"] == "gpt-6.2-astra"
    assert dep["deployment_name"] == "gpt-6.2-astra-prod"
    assert dep["capacity_tpm_k"] == 300
    assert "az cognitiveservices account deployment create" in dep["equivalent_az_cli"]


def test_sha256_virtual_key_zero_plaintext_streaming_and_429_limiter(client: TestClient) -> None:
    created = client.post(
        "/api/v1/principals",
        json={
            "email": "stream-user@contoso.com",
            "display_name": "Stream Tester",
            "team": "Core",
            "allowed_regions": ["eastus2"],
            "allowed_models": ["gpt-5.4"],
            "rpm_limit": 2,
            "tpm_limit": 500000,
            "daily_budget_usd": 50.0,
        },
    ).json()
    vk = created["virtual_key"]

    # GET /principals must NEVER expose plaintext virtual_key or virtual_key_hash
    listed = client.get("/api/v1/principals").json()["items"]
    target = next(p for p in listed if p["email"] == "stream-user@contoso.com")
    assert "virtual_key" not in target
    assert "virtual_key_hash" not in target

    # Call #1: SSE Streaming /v1/responses succeeds & emits [DONE]
    with client.stream(
        "POST",
        "/v1/responses",
        headers={"Authorization": f"Bearer {vk}"},
        json={"model": "gpt-5.4", "input": "Hello stream", "stream": True},
    ) as s_resp:
        assert s_resp.status_code == 200
        body_text = "".join(s_resp.iter_text())
        assert "[DONE]" in body_text

    # Call #2 within same minute succeeds (rpm_limit=2)
    r2 = client.post("/v1/responses", headers={"Authorization": f"Bearer {vk}"}, json={"model": "gpt-5.4", "input": "Second call"})
    assert r2.status_code == 200

    # Call #3 exceeds rpm_limit=2 -> atomic 429 rate_limit_exceeded!
    r3 = client.post("/v1/responses", headers={"Authorization": f"Bearer {vk}"}, json={"model": "gpt-5.4", "input": "Third call"})
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "rate_limit_exceeded"
    assert "Retry-After" in r3.headers


def test_local_5d_security_scan_diff_vault_and_fg_cli_rollback(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # v6.6: vault rollback only writes under $HOME / FG sandbox / FG_VAULT_EXTRA_ROOTS -> allow this test's tmp_path
    monkeypatch.setenv("FG_VAULT_EXTRA_ROOTS", str(tmp_path))
    proj_dir = tmp_path / "messy-ai-project"
    (proj_dir / ".git").mkdir(parents=True)
    env_file = proj_dir / ".env"
    original_env = "# Custom project comment\nAZURE_API_KEY=plain_leaked_secret_9988776655443322\nKEEP_VAR=hello\n"
    env_file.write_text(original_env, encoding="utf-8")
    env_file.chmod(0o644)

    # 1. Read-only scan detects PLAINTEXT_SECRET_SPRAWL, GITIGNORE_MISSING, INSECURE_FILE_MODE
    scan = client.post("/api/v1/local/scan", json={"scan_scope": "custom", "custom_path": str(proj_dir)}).json()
    cats = {f["category"] for f in scan["findings"]}
    assert {"PLAINTEXT_SECRET_SPRAWL", "GITIGNORE_MISSING", "INSECURE_FILE_MODE"}.issubset(cats)
    # Masked preview must NOT leak raw secret
    assert "99887766" not in json.dumps(scan)

    # 2. Preview unified diff leaves original file untouched
    prev = client.post(
        "/api/v1/local/harden",
        json={"scan_scope": "custom", "custom_path": str(proj_dir), "preview_only": True},
    ).json()
    assert prev["preview_only"] is True
    assert len(prev["diffs"]) >= 2
    assert env_file.read_text(encoding="utf-8") == original_env

    # 3. Apply hardening -> creates Vault v1, writes .gitignore, tightens .env to 0600, preserves comments & KEEP_VAR
    applied = client.post(
        "/api/v1/local/harden",
        json={"scan_scope": "custom", "custom_path": str(proj_dir), "preview_only": False, "commit_label": "v1 Harden"},
    ).json()
    ver_id = applied["version"]["version_id"]
    assert (proj_dir / ".gitignore").exists()
    hardened_text = env_file.read_text(encoding="utf-8")
    assert "plain_leaked_secret" not in hardened_text
    assert "# Custom project comment" in hardened_text
    assert "KEEP_VAR=hello" in hardened_text
    assert (env_file.stat().st_mode & 0o777) == 0o600

    # 4. Rollback to v1 -> restores exact original bytes, 0644 mode, and removes newly added .gitignore!
    rb = client.post("/api/v1/local/vault/rollback", json={"version_id": ver_id}).json()
    assert rb["status"] == "rolled_back"
    assert env_file.read_text(encoding="utf-8") == original_env
    assert (env_file.stat().st_mode & 0o777) == 0o644
    assert not (proj_dir / ".gitignore").exists()

    # 5. Permanent Regression (v5.0.2): Default 2-key `sandbox` scope emits `ENV_CONFIG_DRIFT` (whose file_path is a directory)
    #    and MUST cleanly preview diffs, commit Vault snapshot, and roll back with ZERO IsADirectoryError!
    sb_scan = client.post("/api/v1/local/scan", json={"scan_scope": "sandbox"}).json()
    assert any(f["category"] == "ENV_CONFIG_DRIFT" for f in sb_scan["findings"])
    sb_prev = client.post("/api/v1/local/harden", json={"scan_scope": "sandbox", "preview_only": True})
    assert sb_prev.status_code == 200
    assert sb_prev.json()["preview_only"] is True
    assert len(sb_prev.json()["diffs"]) >= 3

    sb_apply = client.post(
        "/api/v1/local/harden",
        json={"scan_scope": "sandbox", "preview_only": False, "commit_label": "Sandbox 2-Key Convergence"},
    )
    assert sb_apply.status_code == 200
    sb_ver = sb_apply.json()["version"]["version_id"]
    sb_rb = client.post("/api/v1/local/vault/rollback", json={"version_id": sb_ver})
    assert sb_rb.status_code == 200
    assert sb_rb.json()["status"] == "rolled_back"

    # 6. Also verify standalone `fg-cli disambiguate` CLI entrypoint
    cli_proc = subprocess.run(
        [sys.executable, "-m", "foundry_guard.cli", "--state-dir", str(tmp_path / "cli-state"), "disambiguate", "帮我在美东地区创建gpt 6.242的模型。"],
        capture_output=True,
        text=True,
        check=True,
    )
    cli_out = json.loads(cli_proc.stdout)
    assert cli_out["selected_model"] == "gpt-6.2-sol"


def test_optional_az_cli_installer_and_pricing_api(client: TestClient) -> None:
    az_dry = client.post("/api/v1/settings/az-cli/install", json={"method": "auto", "dry_run": True})
    assert az_dry.status_code == 200
    assert az_dry.json()["status"] == "dry_run_ready"

    up_price = client.put(
        "/api/v1/pricing",
        json={
            "model_name": "gpt-6.2-sol",
            "input_per_1m": 3.2,
            "cache_read_per_1m": 0.32,
            "cache_write_per_1m": 3.2,
            "output_per_1m": 12.8,
        },
    )
    assert up_price.status_code == 200
    prices = client.get("/api/v1/pricing").json()["items"]
    assert any(p["model_name"] == "gpt-6.2-sol" and p["input_per_1m"] == 3.2 for p in prices)


def test_quota_cleansing_provider_grouping_benchmark_arena_and_local_edge_dashboard(client: TestClient) -> None:
    # 1. Inject a polluted AccountCount row into regional_quotas and verify get_quota_matrix filters & classifies cleanly
    inv = client.get("/api/v1/foundry/inventory").json()
    assert inv["cache_meta"]["ttl_seconds"] == 300
    quotas = inv["quotas"]
    assert len(quotas) > 0
    assert all("accountcount" not in q["model_family"].lower() for q in quotas)
    assert any(q["provider"] == "OpenAI" for q in quotas)
    assert all("provenance" in q for q in quotas)

    # 2. Run Multi-Model Benchmark Arena (Cloud + Local Edge)
    bench = client.post(
        "/api/v1/benchmark/run",
        json={
            "target_models": ["gpt-6.2-sol", "gpt-5.4", "local:foundry-local"],
            "prompt_preset": "coding_refactor",
            "expected_output_tokens": 300,
            "live_probe": False,
        },
    )
    assert bench.status_code == 200
    b_data = bench.json()
    assert len(b_data["results"]) == 3
    local_row = next(r for r in b_data["results"] if r["model_name"] == "local:foundry-local")
    assert local_row["cached_70_cost_usd"] == 0.0
    assert local_row["ttft_ms"] > 0
    assert local_row["output_tps"] > 0

    # 3. Equal-condition What-If Cost Simulator
    sim = client.post(
        "/api/v1/benchmark/cost-sim",
        json={
            "daily_requests": 10000,
            "avg_input_tokens": 10000,
            "cache_hit_ratio": 0.75,
            "cache_write_ratio": 0.05,
            "avg_output_tokens": 1000,
        },
    )
    assert sim.status_code == 200
    comps = sim.json()["comparisons"]
    assert any(c["tier"] == "local_edge" and c["monthly_cost_usd"] == 0.0 for c in comps)
    gpt62 = next(c for c in comps if c["model_name"] == "gpt-6.2-sol")
    assert gpt62["monthly_cache_savings_usd"] > 0

    # 4. Dedicated Local Edge Dashboard Metrics
    edge = client.get("/api/v1/pulse/local-edge")
    assert edge.status_code == 200
    edge_json = edge.json()
    assert edge_json["hardware"]["cpu_cores"] >= 1
    assert edge_json["hardware"]["unified_memory_gb"] > 0
    assert "privacy_locality" in edge_json["telemetry"]


def test_three_path_remote_gateway_pull_webhook_dedup_and_alert_cooldown(client: TestClient) -> None:
    # 1. LiteLLM Webhook Push + Idempotent Retry Deduplication
    webhook_payload = {
        "call_id": "call-litellm-9911",
        "user": "remote-dev@contoso.com",
        "team_id": "Remote Team",
        "model": "azure/gpt-6.2-sol",
        "api_base": "https://foundry-eastus2-prod.cognitiveservices.azure.com",
        "response_time": 0.92,
        "metadata": {"requester_ip_address": "20.112.52.89"},
        "response_obj": {
            "usage": {
                "prompt_tokens": 10000,
                "prompt_tokens_details": {"cached_tokens": 8000},
                "completion_tokens": 500,
            }
        },
    }
    wh1 = client.post("/api/v1/telemetry/litellm-webhook", json=webhook_payload).json()
    assert wh1["ingested_count"] == 1
    # Retry with exact same call_id must be skipped cleanly
    wh2 = client.post("/api/v1/telemetry/litellm-webhook", json=webhook_payload).json()
    assert wh2["ingested_count"] == 0
    assert wh2["skipped_duplicates"] == 1

    # 2. Remote NewAPI Active Pull Poller (works across NAT without public IP on Guard!)
    class MockRemoteNewAPIHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/api/status"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"success":true,"data":{"version":"v0.9.4"}}')
            elif self.path.startswith("/api/log/"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                payload = {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": 7001,
                                "username": "newapi_alice",
                                "token_name": "prod-token",
                                "model_name": "gpt-5.4",
                                "prompt_tokens": 6400,
                                "completion_tokens": 420,
                                "ip": "52.184.91.12",
                                "use_time": 1.2,
                            }
                        ]
                    },
                }
                self.wfile.write(json.dumps(payload).encode("utf-8"))
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    httpd = HTTPServer(("127.0.0.1", 0), MockRemoteNewAPIHandler)
    remote_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        reg = client.post(
            "/api/v1/gateways/bootstrap",
            json={
                "target_type": "external_url",
                "external_endpoint": f"http://127.0.0.1:{remote_port}",
                "admin_key": "newapi-root-token",
                "engine": "newapi",
            },
        )
        assert reg.status_code == 200
        assert reg.json()["action"] == "adopted_remote_url"

        polled1 = client.post("/api/v1/gateways/poll").json()
        assert polled1["total_ingested"] == 1
        # Polling again must deduplicate log id 7001!
        polled2 = client.post("/api/v1/gateways/poll").json()
        assert polled2["total_ingested"] == 0
    finally:
        httpd.shutdown()

    pulse = client.get("/api/v1/pulse").json()
    assert pulse["three_path_sources"]["external_gateways"]["calls"] == 2

    # 3. Verify 5-Minute Alert Deduplication Cooldown (no duplicate alert spam on subsequent calls!)
    before_alerts = len(client.get("/api/v1/alerts").json()["events"])
    client.post("/api/v1/ledger/simulate?scenario=theft")
    client.post("/api/v1/ledger/simulate?scenario=normal")
    client.post("/api/v1/ledger/simulate?scenario=normal")
    after_alerts = len(client.get("/api/v1/alerts").json()["events"])
    assert (after_alerts - before_alerts) == 1

    # 4. Verify Daemon status & online logs endpoints
    dm = client.get("/api/v1/system/daemon")
    assert dm.status_code == 200
    assert dm.json()["pid"] > 0
    logs_resp = client.get("/api/v1/system/logs?lines=20")
    assert logs_resp.status_code == 200
    assert "lines" in logs_resp.json()


def test_unified_3path_attribution_timeseries_multi_account_and_consent(client: TestClient) -> None:
    from foundry_guard.database import utc_now_iso

    pulse_before = client.get("/api/v1/pulse").json()
    base_cost = pulse_before["window_24h"]["total_cost_usd"]
    base_calls = pulse_before["window_24h"]["total_requests"]

    # 1. Insert direct Azure Monitor bucket (simulating unproxied Codex `gpt-6-astra` on eastus2)
    now_iso = utc_now_iso()
    db = client.app.state.demo_bundle.db
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO cloud_direct_metrics (bucket_id, bucket_timestamp, region, resource_name, deployment_name, "
            "model_name, requests_count, prompt_tokens, cache_read_tokens, output_tokens, total_tokens, "
            "estimated_cost_usd, synced_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "bkt-direct-gpt6-astra",
                now_iso,
                "eastus2",
                "foundry-eastus2-prod",
                "gpt-6-astra",
                "gpt-6-astra",
                11,
                400000,
                100000,
                6000,
                406000,
                0.835,
                now_iso,
            ),
        )

    pulse_merged = client.get("/api/v1/pulse?path_filter=all").json()
    assert pulse_merged["window_24h"]["total_requests"] == base_calls + 11
    assert pulse_merged["window_24h"]["total_cost_usd"] > base_cost + 0.8
    # Top callers must now include the unproxied direct bypass entry!
    assert any("云端直连旁路" in c["principal_email"] for c in pulse_merged["top_callers"])
    # Path filter = direct isolates ONLY the 11 direct calls
    pulse_direct_only = client.get("/api/v1/pulse?path_filter=direct").json()
    assert pulse_direct_only["window_24h"]["total_requests"] == 11
    # Path filter = builtin isolates ONLY the gateway calls
    pulse_builtin_only = client.get("/api/v1/pulse?path_filter=builtin").json()
    assert pulse_builtin_only["window_24h"]["total_requests"] == base_calls

    # 2. Multi-Account Connector Pool (Isolated AZURE_CONFIG_DIR + Sovereign Cloud)
    acct_resp = client.post(
        "/api/v1/accounts",
        json={
            "alias": "Subsidiary China Cloud",
            "cloud_env": "AzureChinaCloud",
            "auth_type": "isolated_az_profile",
        },
    )
    assert acct_resp.status_code == 200
    created_acct = acct_resp.json()
    assert created_acct["cloud_env"] == "AzureChinaCloud"
    assert "az-profiles" in created_acct["az_config_dir"]
    assert len(client.get("/api/v1/accounts").json()["items"]) >= 2

    # 3. Verify Architecture Blueprint & Explicit Consent Gate
    arch0 = client.get("/api/v1/architecture").json()
    assert arch0["consent"]["l2_log_analytics_ingestion"] is False
    assert len(arch0["components"]) >= 6
    assert "az role assignment create" in arch0["least_privilege_cli_script"]

    arch1 = client.put(
        "/api/v1/architecture/consent",
        json={
            **arch0["consent"],
            "l2_log_analytics_ingestion": True,
            "estimated_daily_log_gb": 1.0,
        },
    ).json()
    assert arch1["consent"]["l2_log_analytics_ingestion"] is True
    assert arch1["estimated_monthly_meta_cost_usd"] >= 75.0

    # 4. Verify 24h Time-Series, Model 4D Breakdown & Account/Sub Chargeback
    assert len(pulse_merged["timeseries_24h"]) == 24
    assert any(b["direct_calls"] == 11 for b in pulse_merged["timeseries_24h"])
    assert any(m["model_name"] == "gpt-6-astra" for m in pulse_merged["by_model"])
    assert len(pulse_merged["by_account_sub"]) >= 1

    # Delete custom account cleanly (while host default remains protected)
    assert client.delete("/api/v1/accounts/acct-host-default").status_code == 400
    assert client.delete(f"/api/v1/accounts/{created_acct['id']}").status_code == 200


def test_v45_5d_unified_4d_ledger_topology_copilot_acr_smtp_and_local_isolation(client: TestClient) -> None:
    # 1. Verify Live Topology endpoint returns 4 distinct Foundry paths (Direct, :8787, LiteLLM, NewAPI) + active resources
    topo = client.get("/api/v1/topology/live?window_hours=24").json()
    assert len(topo["paths"]) == 4
    assert [p["id"] for p in topo["paths"]] == ["direct", "builtin", "litellm", "newapi"]
    assert len(topo["foundry_targets"]) >= 1
    assert "github_copilot_track" in topo

    # 2. Simulate normal & theft canary drills, verify 5D Unified Ledger Analytics (including 4D Cache Write & Key Usage Time)
    client.post("/api/v1/ledger/simulate?scenario=normal")
    client.post("/api/v1/ledger/simulate?scenario=theft")

    analytics_with_drills = client.get(
        "/api/v1/ledger/analytics?window_hours=24&include_simulated=true"
    ).json()
    assert analytics_with_drills["simulated_rows_detected"] >= 2
    assert "cache_write_tokens" in analytics_with_drills["totals"]
    assert len(analytics_with_drills["by_key_lifecycle"]) >= 1
    assert len(analytics_with_drills["by_model_4d"]) >= 1
    assert len(analytics_with_drills["by_time_shift"]) >= 1
    assert len(analytics_with_drills["by_org_sub"]) >= 1

    # Verify 127.0.0.1 cloud proxy calls are NEVER miscounted as Local Edge compute
    local_edge = client.get("/api/v1/pulse/local-edge").json()
    assert local_edge["telemetry"]["local_requests_24h"] == 0

    # 3. Verify 1-click cleanup purges simulated drills cleanly
    purge = client.delete("/api/v1/ledger/cleanup-simulated").json()
    assert purge["deleted_simulated_ledger_rows"] >= 2
    analytics_after_purge = client.get(
        "/api/v1/ledger/analytics?window_hours=24&include_simulated=true"
    ).json()
    assert analytics_after_purge["simulated_rows_detected"] == 0

    # 4. Verify GitHub Copilot Enterprise (EMEU) + Azure ACR Dual-Track Governance
    cp_put = client.put(
        "/api/v1/github-copilot",
        json={
            "enabled": True,
            "plan_tier": "enterprise",
            "scope_type": "enterprise",
            "org_or_enterprise": "contoso-emeu",
            "auth_mode": "pat_token",
            "github_token": "ghp_secret_emeu_readonly_pat",
            "monthly_overage_cap_usd": 300.0,
            "assigned_seats_override": 25,
            "azure_acr_subscription_id": "",
        },
    )
    assert cp_put.status_code == 200
    cp_summary = cp_put.json()
    assert cp_summary["enabled"] is True
    assert cp_summary["plan_tier"] == "enterprise"
    assert cp_summary["total_seats"] >= 3
    assert cp_summary["overage_acr_usd"] > 0
    assert cp_summary["total_azure_acr_impact_usd"] > 100.0
    assert cp_summary["config"]["github_token"] == "••••••••"

    # Grand total in Unified Ledger now reconciles Foundry + Copilot SaaS + ACR overage
    reconciled = client.get("/api/v1/ledger/analytics?window_hours=24").json()
    assert reconciled["totals"]["github_copilot_acr_usd"] == cp_summary["total_azure_acr_impact_usd"]
    assert reconciled["totals"]["combined_enterprise_ai_usd"] >= cp_summary["total_azure_acr_impact_usd"]

    # 5. Verify Benchmark Arena defaults to gpt-6.2-terra & exposes Azure Evaluate Scenario Presets
    bench_ov = client.get("/api/v1/benchmark/overview").json()
    assert len(bench_ov["scenario_presets"]) >= 4
    bench_run = client.post("/api/v1/benchmark/run", json={}).json()
    assert any(r["model_name"] == "gpt-6.2-terra" for r in bench_run["results"])

    # 6. Verify Enterprise SMTP Password Envelope Encryption & Masking + Per-Channel Test
    ch_put = client.put(
        "/api/v1/alerts/channels",
        json={
            "email_to": "secops@contoso.com",
            "smtp_host": "smtp.office365.com",
            "smtp_port": 587,
            "smtp_user": "bot@contoso.com",
            "smtp_password": "super-secret-smtp-app-pw",
            "smtp_from": "foundry-guard@contoso.com",
            "smtp_use_tls": True,
            "sms_to": "+8613800138000",
            "sms_webhook_url": "",
            "teams_webhook_url": "",
        },
    )
    assert ch_put.status_code == 200
    alerts_get = client.get("/api/v1/alerts").json()
    assert alerts_get["channels_config"]["smtp_password"] == "••••••••"
    test_teams = client.post("/api/v1/alerts/test?channel=teams")
    assert test_teams.status_code == 200


def test_v36_strict_path_scope_4d_unit_rates_calibration_and_direct_ledger(client: TestClient) -> None:
    from foundry_guard.database import utc_now_iso

    # 1. Trigger a gateway theft alert so builtin has alerts > 0, then insert a direct Azure Monitor bucket
    client.post("/api/v1/ledger/simulate?scenario=theft")
    now_iso = utc_now_iso()
    db = client.app.state.demo_bundle.db
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_direct_metrics (bucket_id, bucket_timestamp, region, resource_name, deployment_name, "
            "model_name, requests_count, prompt_tokens, cache_read_tokens, output_tokens, total_tokens, "
            "estimated_cost_usd, synced_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "bkt-v36-direct-astra",
                now_iso,
                "eastus2",
                "foundry-eastus2-prod",
                "gpt-6-astra",
                "gpt-6-astra",
                10,
                500000,
                100000,
                10000,
                510000,
                1.125,
                now_iso,
            ),
        )

    # 2. Verify strict path isolation: gateway alerts must NOT leak into path_filter="direct"!
    p_builtin = client.get("/api/v1/pulse?path_filter=builtin&window_hours=6").json()
    p_direct = client.get("/api/v1/pulse?path_filter=direct&window_hours=6").json()
    assert p_builtin["window_24h"]["alerts_triggered"] >= 1
    assert p_direct["window_24h"]["alerts_triggered"] == 0
    assert p_direct["window_24h"]["total_requests"] == 10
    assert p_direct["timeseries_meta"]["step_minutes"] == 15
    assert len(p_direct["timeseries_24h"]) == 24

    # 3. Verify transparent 4D sub-costs + unit rates on by_model, then live-calibrate unit price!
    astra_before = next(m for m in p_direct["by_model"] if m["model_name"] == "gpt-6-astra")
    assert astra_before["uncached_input_tokens"] == 400000
    assert astra_before["cache_read_tokens"] == 100000
    assert astra_before["output_tokens"] == 10000
    assert astra_before["rates"]["input_per_1m"] == 2.5
    # (400k * 2.5 + 100k * 0.25 + 10k * 10.0) / 1M = 1.0 + 0.025 + 0.1 = 1.125
    assert abs(astra_before["cost_usd"] - 1.125) < 0.001

    # Calibrate gpt-6-astra rate to 50% enterprise discount ($1.25 / $0.125 / $1.25 / $5.00)
    up = client.put(
        "/api/v1/pricing",
        json={
            "model_name": "gpt-6-astra",
            "input_per_1m": 1.25,
            "cache_read_per_1m": 0.125,
            "cache_write_per_1m": 1.25,
            "output_per_1m": 5.0,
        },
    )
    assert up.status_code == 200

    p_direct_after = client.get("/api/v1/pulse?path_filter=direct&window_hours=6").json()
    astra_after = next(m for m in p_direct_after["by_model"] if m["model_name"] == "gpt-6-astra")
    assert astra_after["rates"]["rate_source"] == "custom"
    assert abs(astra_after["cost_usd"] - 0.5625) < 0.001

    # 4. Verify /api/v1/ledger returns direct_buckets with matching recalibrated cost!
    ledger_data = client.get("/api/v1/ledger").json()
    assert len(ledger_data["direct_buckets"]) >= 1
    dbkt = next(b for b in ledger_data["direct_buckets"] if b["bucket_id"] == "bkt-v36-direct-astra")
    assert abs(dbkt["cost_usd"] - 0.5625) < 0.001


def test_v40_rollback_safe_explicit_inserts_and_sqlite_wal_full_pragma(client: TestClient) -> None:
    import re

    # 1. Verify SQLite Crash-Durability PRAGMAs (WAL + synchronous=FULL=2)
    db = client.app.state.demo_bundle.db
    with db.connect() as conn:
        jm = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        sync_val = conn.execute("PRAGMA synchronous;").fetchone()[0]
        assert str(jm).lower() == "wal"
        assert int(sync_val) == 2  # 2 == FULL

    # 2. Iron-Gate Code Scan: ZERO column-less positional `INSERT INTO <table> VALUES` across all backend modules!
    server_pkg = REPO_ROOT / "apps" / "server" / "foundry_guard"
    positional_insert_re = re.compile(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+[a-zA-Z0-9_]+\s+VALUES", re.IGNORECASE)
    offenders: list[str] = []
    for py_file in sorted(server_pkg.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        for m in positional_insert_re.finditer(src):
            offenders.append(f"{py_file.name}: {m.group(0)}")
    assert offenders == [], f"Found rollback-unsafe positional INSERTs: {offenders}"


def test_v40_console_auth_fail_closed_empty_passcode_expiry_and_rbac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from foundry_guard.database import hash_virtual_key
    from foundry_guard.main import create_app

    # 1. Fail-Closed when FG_REQUIRE_CONSOLE_AUTH=true and NO passcode is set -> must reject empty login!
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.delenv("FG_ADMIN_PASSCODE", raising=False)
    monkeypatch.delenv("FG_ADMIN_TOKEN", raising=False)

    app_nopass = create_app(db_path=str(tmp_path / "nopass_demo.db"))
    with TestClient(app_nopass) as c_no:
        assert c_no.get("/api/v1/health").status_code == 200
        assert c_no.get("/api/v1/pulse").status_code == 401
        bad_login = c_no.post("/api/v1/auth/login", json={"email": "attacker@lan", "passcode": ""})
        assert bad_login.status_code == 503

    # 2. Set FG_ADMIN_PASSCODE -> verify login, RBAC (member blocked from mutating), and session expiry enforcement!
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "prod-strong-pass-2026")
    # v6.6: role is decided server-side by WHICH passcode matched (client `role` is ignored)
    monkeypatch.setenv("FG_MEMBER_PASSCODE", "prod-member-pass-2026")
    app_sec = create_app(db_path=str(tmp_path / "sec_demo.db"))
    with TestClient(app_sec) as c_sec:
        assert c_sec.post("/api/v1/auth/login", json={"passcode": "wrong"}).status_code == 401

        # Admin passcode + client-asserted role=member still yields an ADMIN session (role not client-controlled)
        spoof = c_sec.post(
            "/api/v1/auth/login",
            json={"email": "viewer@contoso.com", "passcode": "prod-strong-pass-2026", "role": "member"},
        )
        assert spoof.status_code == 200
        assert spoof.json()["role"] == "admin"

        member_login = c_sec.post(
            "/api/v1/auth/login",
            json={"email": "viewer@contoso.com", "passcode": "prod-member-pass-2026"},
        )
        assert member_login.status_code == 200
        assert member_login.json()["role"] == "member"
        member_tok = member_login.json()["session_token"]
        assert c_sec.get("/api/v1/pulse", headers={"X-FG-Session": member_tok}).status_code == 200
        # Member cannot execute mutating admin endpoints!
        assert (
            c_sec.post(
                "/api/v1/principals",
                headers={"X-FG-Session": member_tok},
                json={"email": "x@contoso.com", "display_name": "X"},
            ).status_code
            == 403
        )

        admin_tok = c_sec.post(
            "/api/v1/auth/login",
            json={"email": "admin@contoso.com", "passcode": "prod-strong-pass-2026", "role": "admin"},
        ).json()["session_token"]
        assert (
            c_sec.post(
                "/api/v1/principals",
                headers={"X-FG-Session": admin_tok},
                json={"email": "ok@contoso.com", "display_name": "OK"},
            ).status_code
            == 200
        )

        # Force-expire the session in SQLite and verify immediate 401 rejection
        with app_sec.state.live_bundle.db.connect() as conn:
            conn.execute(
                "UPDATE auth_sessions SET expires_at = '2020-01-01T00:00:00+00:00' WHERE token_hash = ?",
                (hash_virtual_key(admin_tok),),
            )
        assert c_sec.get("/api/v1/pulse", headers={"X-FG-Session": admin_tok}).status_code == 401


def test_v40_zero_plaintext_secrets_at_rest_idempotent_codex_and_grace_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from foundry_guard.main import create_app

    monkeypatch.setenv("FG_AZURE_MODE", "auto")
    monkeypatch.setenv("FG_DISABLE_BG_COLLECTOR", "true")
    monkeypatch.setenv("IGNORE_RUNTIME_SETTINGS", "1")
    live_db_file = tmp_path / "foundry_guard_live.db"
    demo_db_file = tmp_path / "foundry_guard_demo.db"

    app = create_app(db_path=str(live_db_file))
    raw_sp_secret = "SUPER_SECRET_SP_VALUE_99887766"
    raw_bearer = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.SUPER_SECRET_BEARER_TOKEN"
    raw_gw_key = "sk-litellm-master-secret-55443322"
    raw_webhook = "https://contoso.webhook.office.com/webhookb2/secret-guid-token-1234567890"

    with TestClient(app) as c:
        c.put(
            "/api/v1/settings/connection",
            json={
                "workspace_mode": "demo_sandbox",
                "auth_method": "service_principal",
                "tenant_id": "t-123",
                "client_id": "c-123",
                "client_secret": raw_sp_secret,
                "bearer_token": raw_bearer,
            },
        )
        c.post(
            "/api/v1/accounts",
            json={
                "alias": "Encrypted SP Account",
                "cloud_env": "AzureCloud",
                "auth_type": "service_principal",
                "tenant_id": "t-456",
                "client_id": "c-456",
                "client_secret": raw_sp_secret,
                "bearer_token": raw_bearer,
            },
        )
        c.post(
            "/api/v1/gateways/bootstrap",
            json={
                "target_type": "external_url",
                "external_endpoint": "http://127.0.0.1:59991",
                "admin_key": raw_gw_key,
                "engine": "litellm",
            },
        )
        c.put(
            "/api/v1/alerts/channels",
            json={
                "email_to": "sec@contoso.com",
                "smtp_host": "",
                "sms_to": "+8613800000000",
                "sms_webhook_url": raw_webhook,
                "teams_webhook_url": raw_webhook,
            },
        )
        c.post(
            "/api/v1/telemetry/ingest",
            json={
                "principal_email": "alice@contoso.com",
                "prompt_preview": "Leaked AZURE_API_KEY=sk-live-abcdef1234567890987654321 in prompt",
            },
        )

        # Alerts API must mask webhook URLs; Ledger must redact inline secrets
        alerts_json = c.get("/api/v1/alerts").json()
        assert raw_webhook not in json.dumps(alerts_json)
        assert "••••" in alerts_json["channels_config"]["teams_webhook_url"]
        ledger_json = c.get("/api/v1/ledger").json()
        assert "sk-live-abcdef1234567890987654321" not in json.dumps(ledger_json)

        # Idempotent Multi-Device Codex Profile + 24h Grace Window on explicit key rotation!
        prof1 = c.get("/api/v1/codex/profile?email=alice@contoso.com").json()
        prof2 = c.get("/api/v1/codex/profile?email=alice@contoso.com").json()
        assert prof1["api_key"] == prof2["api_key"]  # Laptop A & DevBox B receive the SAME key without killing each other!

        old_key = prof1["api_key"]
        principals = c.get("/api/v1/principals").json()["items"]
        alice_id = next(p["id"] for p in principals if p["email"] == "alice@contoso.com")
        rot = c.post(f"/api/v1/principals/{alice_id}/rotate-key").json()
        new_key = rot["one_time_virtual_key"]
        assert new_key != old_key

        # Both old_key (within 24h grace window) and new_key work seamlessly on /v1/models!
        assert c.get("/v1/models", headers={"Authorization": f"Bearer {old_key}"}).status_code == 200
        assert c.get("/v1/models", headers={"Authorization": f"Bearer {new_key}"}).status_code == 200

    # Inspect raw bytes of BOTH live & demo SQLite files (including -wal) -> ZERO plaintext secrets!
    for fpath in tmp_path.glob("foundry_guard_*"):
        raw_bytes = fpath.read_bytes()
        for secret_str in (raw_sp_secret, raw_bearer, raw_gw_key, raw_webhook, "sk-live-abcdef1234567890987654321"):
            assert secret_str.encode("utf-8") not in raw_bytes, f"Plaintext secret leaked in {fpath.name}!"
    assert demo_db_file.exists()


def test_v40_ide_endpoints_budget_cutoff_ext_dedup_ptu_and_lossless_toml(client: TestClient, tmp_path: Path) -> None:
    from foundry_guard.database import utc_now_iso

    # 1. Create a tight-budget developer and verify GET /v1/models, /v1/embeddings, /v1/messages & Pre-Flight Budget Gate!
    created = client.post(
        "/api/v1/principals",
        json={
            "email": "tight@contoso.com",
            "display_name": "Tight Budget Dev",
            "allowed_regions": ["eastus2", "swedencentral"],
            "allowed_models": ["gpt-5.4", "claude-sonnet-4.5"],
            "daily_budget_usd": 0.50,
            "monthly_budget_usd": 5.00,
        },
    ).json()
    vk = created["virtual_key"]
    hdr = {"Authorization": f"Bearer {vk}"}

    models_res = client.get("/v1/models", headers=hdr)
    assert models_res.status_code == 200
    model_ids = [m["id"] for m in models_res.json()["data"]]
    assert "gpt-5.4" in model_ids and "deepseek-r1" not in model_ids

    msg_res = client.post("/v1/messages", headers=hdr, json={"model": "claude-sonnet-4.5", "messages": [{"role": "user", "content": "hi"}]})
    assert msg_res.status_code == 200
    assert msg_res.json()["type"] == "message"

    # Unmatched /v1/* endpoint must return JSON 404 (NEVER SPA HTML!)
    unmatched = client.get("/v1/unknown-ide-probe", headers=hdr)
    assert unmatched.status_code == 404
    assert unmatched.json()["error"]["code"] == "unknown_endpoint"

    # Insert $0.55 spend today for tight@contoso.com -> next request is blocked PRE-FLIGHT with 429 budget_exceeded!
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "tight@contoso.com",
            "region": "eastus2",
            "resource_name": "foundry-eastus2-prod",
            "deployment_name": "gpt-5.4",
            "model_name": "gpt-5.4",
            "usage": {"uncached_input_tokens": 250000, "output_tokens": 1000},
        },
    )
    over_budget = client.post("/v1/responses", headers=hdr, json={"model": "gpt-5.4", "input": "Blocked before upstream"})
    assert over_budget.status_code == 429
    assert over_budget.json()["error"]["code"] == "budget_exceeded"

    # 2. Verify External Gateway (LiteLLM) Deduplication against Azure Monitor Direct Metrics (No 200% Double Counting!)
    now_iso = utc_now_iso()
    db = client.app.state.demo_bundle.db
    with db.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_direct_metrics (
                bucket_id, bucket_timestamp, region, resource_name, deployment_name,
                model_name, requests_count, prompt_tokens, cache_read_tokens,
                output_tokens, total_tokens, estimated_cost_usd, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("bkt-dedup-ext", now_iso, "eastus2", "foundry-eastus2-prod", "gpt-5.4", "gpt-5.4", 5, 50000, 0, 5000, 55000, 0.175, now_iso),
        )
    # Ingest 3 LiteLLM calls hitting the SAME foundry-eastus2-prod / gpt-5.4 in the same hour
    for i in range(3):
        client.post(
            "/api/v1/telemetry/litellm-webhook",
            json={
                "id": f"ext-dedup-{i}",
                "model": "azure/gpt-5.4",
                "api_base": "https://foundry-eastus2-prod.cognitiveservices.azure.com",
                "prompt_tokens": 10000,
                "completion_tokens": 1000,
            },
        )
    p_dedup = client.get("/api/v1/pulse?path_filter=all").json()
    # Net direct calls on gpt-5.4 must be 5 - 3 = 2 (NOT 5!), preventing double-billing!
    dep_direct = next(
        d for d in p_dedup["three_path_sources"]["azure_monitor_direct"]["by_deployment"] if d["deployment_name"] == "gpt-5.4"
    )
    assert dep_direct["calls"] == 2

    # 3. Verify PTU (ProvisionedManaged) SKU Marginal Cost = $0.00 + PTU Commitment Summary!
    client.post(
        "/api/v1/foundry/deployments",
        json={
            "resource_name": "foundry-eastus2-prod",
            "region": "eastus2",
            "deployment_name": "gpt-5.4-ptu",
            "model_name": "gpt-5.4",
            "sku": "GlobalProvisionedManaged",
            "capacity_tpm_k": 50,
        },
    )
    ptu_ing = client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "alice@contoso.com",
            "region": "eastus2",
            "resource_name": "foundry-eastus2-prod",
            "deployment_name": "gpt-5.4-ptu",
            "model_name": "gpt-5.4",
            "usage": {"uncached_input_tokens": 100000, "output_tokens": 5000},
        },
    ).json()["invocation"]
    assert ptu_ing["cost_usd"] == 0.0
    assert ptu_ing["baseline_cost_usd"] > 0.25
    pulse_ptu = client.get("/api/v1/pulse").json()
    assert pulse_ptu["ptu_summary"]["ptu_deployments_count"] >= 1
    assert pulse_ptu["ptu_summary"]["window_commitment_usd"] > 0

    # 4. Verify Pure Read-Only Gateway Previewer & Lossless Codex TOML Merge preserving [mcp_servers.*]
    gw_before = len(client.get("/api/v1/gateways").json()["items"])
    prev = client.post("/api/v1/gateways/preview", json={"engine": "litellm", "upstream_mode": "fg_bridge"}).json()
    assert len(client.get("/api/v1/gateways").json()["items"]) == gw_before
    assert "your-foundry-resource" not in prev["litellm_config_yaml"]
    assert "gpt-5.4" in prev["discovered_models"]

    fake_codex_home = tmp_path / "dev-home"
    (fake_codex_home / ".codex").mkdir(parents=True)
    (fake_codex_home / ".codex" / "config.toml").write_text(
        'model = "old-model"\n\n[mcp_servers.github]\ncommand = "npx"\nargs = ["-y", "@modelcontextprotocol/server-github"]\n',
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(CODEX_SYNC_PY),
            "--home-dir",
            str(fake_codex_home),
            "--base-url",
            "http://127.0.0.1:8787/v1",
            "--model",
            "gpt-6.2-sol",
            "--api-key",
            "fg-vk-test-merge",
            "--no-os-env",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0
    merged_toml = (fake_codex_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert 'model = "gpt-6.2-sol"' in merged_toml
    assert "[mcp_servers.github]" in merged_toml
    assert "@modelcontextprotocol/server-github" in merged_toml


def test_v46_alert_ack_auto_archive_unarchive_honest_delivery_and_retention_sweep(client: TestClient) -> None:
    # 1. Clear any existing active alerts first via 1-click Inbox Zero
    client.post("/api/v1/alerts/archive-all")
    clean_state = client.get("/api/v1/alerts").json()
    assert clean_state["counts"]["active"] == 0

    # 2. Trigger an alert when NO external Teams/SMTP/SMS webhook is configured -> must honestly report local_only, NOT false external delivery!
    client.post("/api/v1/ledger/simulate?scenario=theft")
    after_sim = client.get("/api/v1/alerts").json()
    assert after_sim["counts"]["active"] == 1
    ev = after_sim["events"][0]
    assert ev["channels_dispatched"] == []
    assert ev["delivery_state"] == "local_only"
    assert "本地审计" in ev["delivery_label"]

    # 3. Acknowledge alert -> auto-archives immediately out of active inbox into archived_events & clears Pulse active alert counter
    ack_resp = client.post(f"/api/v1/alerts/{ev['id']}/ack")
    assert ack_resp.status_code == 200
    assert ack_resp.json()["archived_at"] != ""

    after_ack = client.get("/api/v1/alerts").json()
    assert after_ack["counts"]["active"] == 0
    assert any(a["id"] == ev["id"] for a in after_ack["archived_events"])
    assert client.get("/api/v1/pulse").json()["window_24h"]["alerts_triggered"] == 0

    # 4. 3.5s Undo (`unarchive`) restores the alert back into active inbox
    unarch = client.post(f"/api/v1/alerts/{ev['id']}/unarchive")
    assert unarch.status_code == 200
    assert client.get("/api/v1/alerts").json()["counts"]["active"] == 1

    # 5. Update retention policy & bulk archive + purge archived history
    ret_put = client.put(
        "/api/v1/alerts/retention",
        json={
            "auto_archive_on_ack": True,
            "auto_archive_stale_days": 14,
            "purge_archived_after_days": 60,
            "max_rotation_logs_keep": 40,
            "max_benchmark_runs_keep": 20,
        },
    )
    assert ret_put.status_code == 200
    assert ret_put.json()["policy"]["auto_archive_stale_days"] == 14

    client.post("/api/v1/alerts/archive-all")
    assert client.get("/api/v1/alerts").json()["counts"]["active"] == 0
    purged = client.delete("/api/v1/alerts/archived?older_than_days=0").json()
    assert purged["purged_count"] >= 1
    assert client.get("/api/v1/alerts").json()["counts"]["archived"] == 0


def test_v461_azure_openai_cache_match_rate_discount_and_topology_resource_routing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard import omni_collectors
    from foundry_guard.database import utc_now_iso

    now_iso = utc_now_iso()

    class _FakeMonitorResp:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {
                "value": [
                    {
                        "name": {"value": "AzureOpenAIRequests"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "total": 9}],
                            }
                        ],
                    },
                    {
                        "name": {"value": "ProcessedPromptTokens"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "total": 1854772}],
                            }
                        ],
                    },
                    {
                        "name": {"value": "GeneratedTokens"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "total": 2084}],
                            }
                        ],
                    },
                    {
                        "name": {"value": "AzureOpenAIContextTokensCacheMatchRate"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "average": 83.04078}],
                            }
                        ],
                    },
                ]
            }

    class _FakeHttpClient:
        def __enter__(self) -> "_FakeHttpClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> _FakeMonitorResp:
            if "foundry-eastus2-prod" in url:
                return _FakeMonitorResp()
            empty = _FakeMonitorResp()
            empty.json = lambda: {"value": []}  # type: ignore[method-assign]
            return empty

    bundle = client.app.state.demo_bundle
    orig_mode = bundle.azure_ctl.mode
    bundle.azure_ctl.mode = "live"
    bundle.db.set_setting("connection_settings", {**bundle.db.get_setting("connection_settings"), "workspace_mode": "azure_live"})
    monkeypatch.setattr(bundle.azure_ctl, "get_bearer_token", lambda *_a, **_kw: "fake-arm-token")
    monkeypatch.setattr(omni_collectors, "build_resilient_http_client", lambda: _FakeHttpClient())
    try:
        res = bundle.collector.sync_azure_monitor_metrics(force=True, lookback_hours=24)
        assert res["status"] == "ok"
        assert res["buckets_upserted"] == 1
    finally:
        bundle.azure_ctl.mode = orig_mode

    # 1. Verify OpenAI CacheMatchRate derived ~1.54M cache_read_tokens and discounted USD (~$1.19 instead of $4.66!)
    p_direct = client.get("/api/v1/pulse?path_filter=direct").json()
    assert p_direct["window_24h"]["total_requests"] == 9
    assert p_direct["window_24h"]["cache_read_tokens"] >= 1540000
    assert p_direct["window_24h"]["cache_hit_rate_pct"] >= 82.0
    assert p_direct["window_24h"]["total_cost_usd"] < 1.30
    assert p_direct["window_24h"]["cache_savings_usd"] > 3.40

    # 2. Verify Live Topology marks ONLY foundry-eastus2-prod as active on "direct" and sorts it first!
    topo = client.get("/api/v1/topology/live?window_hours=24").json()
    p1 = next(p for p in topo["paths"] if p["id"] == "direct")
    assert p1["calls"] == 9
    assert p1["active"] is True
    top_target = topo["foundry_targets"][0]
    assert top_target["name"] == "foundry-eastus2-prod"
    assert top_target["window_calls"] >= 9
    assert "direct" in top_target["active_paths"]
    idle_targets = [t for t in topo["foundry_targets"] if t["name"] != "foundry-eastus2-prod"]
    assert all("direct" not in t["active_paths"] for t in idle_targets)


def test_v47_long_context_cliff_service_tier_and_zero_config_copilot_mega_credit(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from foundry_guard.github_copilot_governance import GitHubCopilotGovernanceEngine

    # 1. Verify Standard vs Flex (0.5x) vs Priority (1.75x) vs Long-Context Cliff (>272K -> 2.0x Input / 1.5x Output) on gpt-6-astra!
    std_call = client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "alice@contoso.com",
            "deployment_name": "gpt-6-astra",
            "model_name": "gpt-6-astra",
            "service_tier": "default",
            "usage": {"uncached_input_tokens": 100000, "output_tokens": 0},
        },
    ).json()["invocation"]
    assert abs(std_call["cost_usd"] - 0.25) < 0.0001
    assert std_call["is_long_context"] is False

    flex_call = client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "alice@contoso.com",
            "deployment_name": "gpt-6-astra",
            "model_name": "gpt-6-astra",
            "service_tier": "flex",
            "usage": {"uncached_input_tokens": 100000, "output_tokens": 0},
        },
    ).json()["invocation"]
    assert abs(flex_call["cost_usd"] - 0.125) < 0.0001

    long_call = client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "alice@contoso.com",
            "deployment_name": "gpt-6-astra",
            "model_name": "gpt-6-astra",
            "service_tier": "default",
            "usage": {"uncached_input_tokens": 300000, "output_tokens": 10000},
        },
    ).json()["invocation"]
    # >272K cliff on gpt-6-astra ($2.50 * 2.0 = $5.00/1M input; $10.00 * 1.5 = $15.00/1M output) -> 0.3 * 5.0 + 0.01 * 15.0 = $1.65!
    assert long_call["is_long_context"] is True
    assert abs(long_call["cost_usd"] - 1.65) < 0.001

    pulse_models = client.get("/api/v1/pulse").json()["by_model"]
    astra_row = next(m for m in pulse_models if m["model_name"] == "gpt-6-astra")
    assert astra_row["long_context_calls"] >= 1
    assert "长程" in astra_row["pricing_tier_badge"]

    # Custom Long-Context Cliff calibration via PUT /api/v1/pricing
    cal = client.put(
        "/api/v1/pricing",
        json={
            "model_name": "gpt-6-astra",
            "input_per_1m": 2.50,
            "cache_read_per_1m": 0.25,
            "cache_write_per_1m": 2.50,
            "output_per_1m": 10.00,
            "context_cliff_tokens": 200000,
            "long_context_multiplier": 2.0,
        },
    )
    assert cal.status_code == 200
    assert cal.json()["context_cliff_tokens"] == 200000

    # 2. Verify Zero-Config GitHub Copilot Multi-Account Auto-Selection (Enterprise 1M Mega-Pool > Personal Free) + Local 4D/AIU SQLite Read-Only Aggregation!
    fake_store = tmp_path / "session-store.db"
    sconn = sqlite3.connect(str(fake_store))
    sconn.execute(
        """
        CREATE TABLE assistant_usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            model TEXT NOT NULL,
            copilot_usage_model TEXT,
            reasoning_effort TEXT,
            input_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_write_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            request_multiplier REAL,
            total_nano_aiu INTEGER,
            time_to_first_token_ms INTEGER,
            created_at TEXT
        )
        """
    )
    sconn.execute(
        """
        INSERT INTO assistant_usage_events (
            session_id, model, copilot_usage_model, reasoning_effort,
            input_tokens, cache_read_tokens, cache_write_tokens, output_tokens,
            reasoning_tokens, request_multiplier, total_nano_aiu, time_to_first_token_ms, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        """,
        ("sess-1", "gpt-6.2-sol", "gpt-6.2-sol", "high", 200000, 160000, 0, 4000, 1000, 1.0, 12_500_000_000, 260),
    )
    sconn.commit()
    sconn.close()

    bundle = client.app.state.demo_bundle
    eng = GitHubCopilotGovernanceEngine(bundle.db, bundle.azure_ctl, session_store_path=fake_store)
    monkeypatch.delenv("FG_AZURE_MODE", raising=False)
    monkeypatch.setattr(eng, "_discover_gh_keyring_logins", lambda: ["personal_free_user", "emeu_ms_user"])
    monkeypatch.setattr(eng, "_get_gh_token_for_user", lambda u: f"tok-{u}")

    def _fake_probe(token: str, cache_key: str, force: bool = False) -> dict:
        if "emeu_ms_user" in token:
            return {
                "login": "emeu_ms_user",
                "copilot_plan": "enterprise",
                "access_type_sku": "copilot_enterprise_seat_quota",
                "organizations": ["ms-copilot"],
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
        return {
            "login": "personal_free_user",
            "copilot_plan": "individual",
            "access_type_sku": "free_limited_copilot",
            "organizations": [],
            "token_based_billing": True,
            "quota_reset_date": "2026-12-01",
            "entitlement": 200,
            "credits_used": 0,
            "remaining": 200,
            "used_pct": 0.0,
            "remaining_pct": 100.0,
            "unlimited_chat": False,
            "overage_count": 0,
            "overage_permitted": False,
            "is_internal_mega_pool": False,
        }

    monkeypatch.setattr(eng, "_probe_copilot_user_quota", _fake_probe)
    # v6.6: dual price comparison queries the GitHub AI Credits billing API -> keep the test hermetic (no network)
    monkeypatch.setattr(eng, "fetch_ai_credit_usage", lambda *_a, **_kw: (0, None, "offline test"))
    live_summary = eng.get_summary(workspace_mode="azure_live", force_refresh=True)

    # Auto-selected the Enterprise 1M Mega-Pool account over the Free account!
    assert live_summary["detected_github_user"] == "emeu_ms_user"
    assert len(live_summary["discovered_accounts"]) == 2
    assert live_summary["personal_seat_quota"]["entitlement"] == 1000000
    assert live_summary["personal_seat_quota"]["credits_used"] == 85945
    assert live_summary["personal_seat_quota"]["is_internal_mega_pool"] is True

    # Read-only local SQLite aggregation extracted exact uncached input (200K - 160K = 40K), cache_read (160K), and 12.5 AI Credits!
    lu = live_summary["local_client_usage"]
    assert lu["available"] is True
    assert lu["totals"]["uncached_input_tokens"] == 40000
    assert lu["totals"]["cache_read_tokens"] == 160000
    assert lu["totals"]["ai_credits"] == 12.5
    # v6.6: the PRU-conversion shadow estimate is deprecated (no numbers); the honest view is `dual_price_comparison`
    assert live_summary["commercial_shadow_eval"].get("available") is False
    assert "external_enterprise_1seat_usd" not in live_summary["commercial_shadow_eval"]
    assert isinstance(live_summary.get("dual_price_comparison"), dict)


def test_v48_separate_litellm_newapi_paths_and_single_request_max_prompt_cliff_accuracy(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard import omni_collectors
    from foundry_guard.database import utc_now_iso

    # 1. Separate LiteLLM vs NewAPI path filtering & stream channel tags
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "alice@contoso.com",
            "user_agent": "litellm-proxy/1.55",
            "deployment_name": "gpt-6.2-sol",
            "model_name": "gpt-6.2-sol",
            "usage": {"uncached_input_tokens": 50000, "output_tokens": 1000},
        },
    )
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "bob@contoso.com",
            "user_agent": "new-api-gateway/0.6",
            "deployment_name": "gpt-6.1-luna",
            "model_name": "gpt-6.1-luna",
            "usage": {"uncached_input_tokens": 300000, "output_tokens": 2000},
        },
    )

    p_all = client.get("/api/v1/pulse?path_filter=all").json()
    assert p_all["three_path_sources"]["litellm_gateway"]["calls"] == 1
    assert p_all["three_path_sources"]["newapi_gateway"]["calls"] == 1
    assert p_all["three_path_sources"]["external_gateways"]["calls"] == 2

    p_litellm = client.get("/api/v1/pulse?path_filter=litellm").json()
    assert p_litellm["window_24h"]["total_requests"] == 1
    assert p_litellm["by_model"][0]["model_name"] == "gpt-6.2-sol"
    assert p_litellm["by_model"][0]["long_context_calls"] == 0

    p_newapi = client.get("/api/v1/pulse?path_filter=newapi").json()
    assert p_newapi["window_24h"]["total_requests"] == 1
    assert p_newapi["by_model"][0]["model_name"] == "gpt-6.1-luna"
    # 300K > 272K single-request cliff -> 1 long-context call identified (not blocked!)
    assert p_newapi["by_model"][0]["long_context_calls"] == 1

    ledger_an = client.get("/api/v1/ledger/analytics?window_hours=24").json()
    channels_seen = {r["channel"] for r in ledger_an["unified_stream"]}
    assert "litellm_gateway" in channels_seen
    assert "newapi_gateway" in channels_seen
    newapi_stream_row = next(r for r in ledger_an["unified_stream"] if r["channel"] == "newapi_gateway")
    assert newapi_stream_row["is_long_context"] is True

    # 2. Permanent Regression for Screenshot #1 ($5.32 vs $2.67):
    # A 25-call PT15M Azure Monitor bucket with Total = 5,368,293 (>272K!) but Maximum = 244,044 (<=272K!)
    # MUST have 0 long-context calls AND identical Standard cost in BOTH Pulse ($2.67) and Topology ($2.67)!
    now_iso = utc_now_iso()

    class _FakeMonitorMaxResp:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {
                "value": [
                    {
                        "name": {"value": "AzureOpenAIRequests"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "total": 25}],
                            }
                        ],
                    },
                    {
                        "name": {"value": "ProcessedPromptTokens"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "total": 5368293, "average": 214731.7, "maximum": 244044}],
                            }
                        ],
                    },
                    {
                        "name": {"value": "GeneratedTokens"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "total": 5695}],
                            }
                        ],
                    },
                    {
                        "name": {"value": "AzureOpenAIContextTokensCacheMatchRate"},
                        "timeseries": [
                            {
                                "metadatavalues": [{"name": {"value": "ModelDeploymentName"}, "value": "gpt-6-astra"}],
                                "data": [{"timeStamp": now_iso, "average": 89.4589}],
                            }
                        ],
                    },
                ]
            }

    class _FakeHttp:
        def __enter__(self) -> "_FakeHttp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> _FakeMonitorMaxResp:
            if "foundry-eastus2-prod" in url:
                return _FakeMonitorMaxResp()
            empty = _FakeMonitorMaxResp()
            empty.json = lambda: {"value": []}  # type: ignore[method-assign]
            return empty

    bundle = client.app.state.demo_bundle
    orig_mode = bundle.azure_ctl.mode
    bundle.azure_ctl.mode = "live"
    bundle.db.set_setting("connection_settings", {**bundle.db.get_setting("connection_settings"), "workspace_mode": "azure_live"})
    monkeypatch.setattr(bundle.azure_ctl, "get_bearer_token", lambda *_a, **_kw: "fake-arm-token")
    monkeypatch.setattr(omni_collectors, "build_resilient_http_client", lambda: _FakeHttp())
    try:
        bundle.collector.sync_azure_monitor_metrics(force=True, lookback_hours=24)
    finally:
        bundle.azure_ctl.mode = orig_mode

    p_dir = client.get("/api/v1/pulse?path_filter=direct").json()
    astra_m = next(m for m in p_dir["by_model"] if m["model_name"] == "gpt-6-astra")
    assert astra_m["long_context_calls"] == 0
    assert "长程 0笔" in astra_m["pricing_tier_badge"]
    assert "244K" in astra_m["pricing_tier_badge"]

    topo_v48 = client.get("/api/v1/topology/live?window_hours=24").json()
    path1_cost = next(p for p in topo_v48["paths"] if p["id"] == "direct")["cost_usd"]
    eastus2_target = next(t for t in topo_v48["foundry_targets"] if t["name"] == "foundry-eastus2-prod")
    p_all_after = client.get("/api/v1/pulse?path_filter=all").json()
    eastus2_acct_cost = sum(r["cost_usd"] for r in p_all_after["by_region"] if r["region"] == "eastus2")
    assert abs(path1_cost - 2.672) < 0.02
    assert abs(eastus2_target["window_cost_usd"] - eastus2_acct_cost) < 0.02


def test_v49_topology_active_models_and_4d_timeseries_bucket_parity(client: TestClient) -> None:
    # 1. Ingest a 4D cached Claude call with cache_read + cache_write + uncached_input + output on swedencentral
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "alice@contoso.com",
            "region": "swedencentral",
            "resource_name": "foundry-sweden-hub",
            "deployment_name": "claude-sonnet-4.5",
            "model_name": "claude-sonnet-4.5",
            "usage": {
                "uncached_input_tokens": 20000,
                "cache_read_tokens": 80000,
                "cache_write_tokens": 10000,
                "output_tokens": 5000,
            },
        },
    )

    # 2. Verify Live Topology target exposes sorted active_models with exact model names & call counts
    topo = client.get("/api/v1/topology/live?window_hours=24").json()
    sweden_target = next(t for t in topo["foundry_targets"] if t["name"] == "foundry-sweden-hub")
    assert "active_models" in sweden_target
    assert len(sweden_target["active_models"]) >= 1
    claude_entry = next(m for m in sweden_target["active_models"] if m["model_name"] == "claude-sonnet-4.5")
    assert claude_entry["calls"] >= 1
    assert claude_entry["tokens"] >= 115000
    assert claude_entry["cost_usd"] > 0

    # 3. Verify timeseries_24h exposes complete 4D token & 4D cost buckets matching window_24h sums!
    for pf in ("all", "builtin", "direct"):
        pulse = client.get(f"/api/v1/pulse?path_filter={pf}&window_hours=24").json()
        ts = pulse["timeseries_24h"]
        assert len(ts) >= 1
        sum_in = sum(b["uncached_input_tokens"] for b in ts)
        sum_cr = sum(b["cache_read_tokens"] for b in ts)
        sum_cw = sum(b["cache_write_tokens"] for b in ts)
        sum_out = sum(b["output_tokens"] for b in ts)
        for b in ts:
            assert (
                b["uncached_input_tokens"] + b["cache_read_tokens"] + b["cache_write_tokens"] + b["output_tokens"]
                == b["total_tokens"]
            )
            sub_cost = b["input_cost_usd"] + b["cache_read_cost_usd"] + b["cache_write_cost_usd"] + b["output_cost_usd"]
            assert abs(sub_cost - b["total_cost_usd"]) < 0.002
        assert sum_in == pulse["window_24h"]["uncached_input_tokens"]
        assert sum_cr == pulse["window_24h"]["cache_read_tokens"]
        assert sum_cw == pulse["window_24h"]["cache_write_tokens"]
        assert sum_out == pulse["window_24h"]["output_tokens"]


def test_v50_whatif_preset_recalc_realtime_track_and_transactional_auth_auto_rollback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard import security_and_azure

    # 1. Verify What-If presets have BOTH cache_hit_pct & cache_hit_ratio (no NaN%!), recalculate dynamically,
    #    apply >272K long-context multiplier, and strictly separate gpt-realtime-2.1 into the realtime_voice track!
    ov = client.get("/api/v1/benchmark/overview").json()
    presets = ov["scenario_presets"]
    assert len(presets) >= 5
    for sp in presets:
        assert isinstance(sp["cache_hit_pct"], int)
        assert 0.0 <= float(sp["cache_hit_ratio"]) <= 1.0

    codex_preset = next(p for p in presets if p["id"] == "codex_team_dev")
    batch_preset = next(p for p in presets if p["id"] == "batch_doc_extraction")

    sim_codex = client.post(
        "/api/v1/benchmark/cost-sim",
        json={
            "modality": "text",
            "daily_requests": codex_preset["daily_requests"],
            "avg_input_tokens": codex_preset["avg_input_tokens"],
            "cache_hit_ratio": codex_preset["cache_hit_ratio"],
            "avg_output_tokens": codex_preset["avg_output_tokens"],
        },
    ).json()
    sim_batch = client.post(
        "/api/v1/benchmark/cost-sim",
        json={
            "modality": "text",
            "daily_requests": batch_preset["daily_requests"],
            "avg_input_tokens": batch_preset["avg_input_tokens"],
            "cache_hit_ratio": batch_preset["cache_hit_ratio"],
            "avg_output_tokens": batch_preset["avg_output_tokens"],
        },
    ).json()

    text_models = {r["model_name"] for r in sim_codex["comparisons"]}
    assert "gpt-realtime-2.1" not in text_models
    assert "gpt-realtime" not in text_models
    c_sol = next(r["monthly_cost_usd"] for r in sim_codex["comparisons"] if r["model_name"] == "gpt-6.2-sol")
    b_sol = next(r["monthly_cost_usd"] for r in sim_batch["comparisons"] if r["model_name"] == "gpt-6.2-sol")
    assert c_sol != b_sol

    # Verify >272K single-request long-context cliff inside What-If simulator
    sim_long = client.post(
        "/api/v1/benchmark/cost-sim",
        json={
            "modality": "text",
            "daily_requests": 1000,
            "avg_input_tokens": 300000,
            "cache_hit_ratio": 0.70,
            "avg_output_tokens": 1000,
        },
    ).json()
    astra_long = next(r for r in sim_long["comparisons"] if r["model_name"] == "gpt-6-astra")
    assert astra_long["is_long_context"] is True

    # Verify dedicated Realtime Voice modality track
    sim_voice = client.post(
        "/api/v1/benchmark/cost-sim",
        json={
            "modality": "realtime_voice",
            "daily_voice_sessions": 800,
            "avg_session_minutes": 3.5,
            "cache_hit_ratio": 0.60,
        },
    ).json()
    assert sim_voice["modality"] == "realtime_voice"
    voice_names = [r["model_name"] for r in sim_voice["comparisons"]]
    assert any("gpt-realtime" in n for n in voice_names)
    assert any("Whisper STT" in n for n in voice_names)
    assert all(r["cost_per_minute_usd"] > 0 for r in sim_voice["comparisons"])

    # 2. Verify Live Transactional Auth Migration (`API Key -> Entra RBAC`) + Automatic Rollback on Failure!
    raw_secret_key1 = "raw-live-foundry-key1-secret-55667788"
    cloud_state = {"disableLocalAuth": False, "arm_patches": []}

    class _FakeHttpResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self) -> dict:
            return self._payload

    class _FakeMigrationHttpClient:
        def __init__(self, headers: dict[str, str] | None = None) -> None:
            self.headers = headers or {}

        def __enter__(self) -> "_FakeMigrationHttpClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> _FakeHttpResp:
            if "Microsoft.CognitiveServices/accounts/" in url:
                return _FakeHttpResp(200, {"properties": {"disableLocalAuth": cloud_state["disableLocalAuth"]}})
            return _FakeHttpResp(200, {"data": [{"id": "gpt-5.4"}]})

        def patch(self, url: str, json: dict | None = None, **kwargs: object) -> _FakeHttpResp:  # noqa: A002
            flag = bool(((json or {}).get("properties") or {}).get("disableLocalAuth"))
            cloud_state["disableLocalAuth"] = flag
            cloud_state["arm_patches"].append(flag)
            return _FakeHttpResp(200, {"properties": {"disableLocalAuth": flag}})

        def post(self, url: str, headers: dict[str, str] | None = None, json: dict | None = None, **kwargs: object) -> _FakeHttpResp:  # noqa: A002
            hdrs = {**self.headers, **(headers or {})}
            if "/listKeys" in url:
                return _FakeHttpResp(200, {"key1": raw_secret_key1, "key2": "raw-live-key2-99001122"})
            if "/openai/v1/responses" in url:
                if "api-key" in hdrs:
                    if cloud_state["disableLocalAuth"]:
                        return _FakeHttpResp(401, {"error": {"message": "Local auth is disabled"}})
                    return _FakeHttpResp(200, {"id": "resp-ok-key"})
                if "Authorization" in hdrs:
                    return _FakeHttpResp(200, {"id": "resp-ok-entra"})
            return _FakeHttpResp(200, {})

    bundle = client.app.state.demo_bundle
    orig_mode = bundle.azure_ctl.mode
    bundle.azure_ctl.mode = "live"
    bundle.db.set_setting("connection_settings", {**bundle.db.get_setting("connection_settings"), "workspace_mode": "azure_live"})
    client.put(
        "/api/v1/architecture/consent",
        json={
            "l1_read_only_inventory": True,
            "l1_azure_monitor_metrics": True,
            "l2_live_benchmark_probes": True,
            "l3_allow_resource_mutations": True,
            "confirmed_by": "test-admin@contoso.com",
        },
    )
    # Start res-sweden-01 in key_vault / API-Key-open state (disable_local_auth=0)
    client.patch(
        "/api/v1/foundry/resources/res-sweden-01/security-mode",
        json={"security_mode": "key_vault", "disable_local_auth": False},
    )
    monkeypatch.setattr(bundle.azure_ctl, "get_bearer_token", lambda *_a, **_kw: "fake-arm-token-xyz")
    monkeypatch.setattr(bundle.azure_ctl, "get_resource_cognitive_token", lambda *_a, **_kw: "fake-entra-cog-token-xyz")
    monkeypatch.setattr(security_and_azure, "build_resilient_http_client", lambda headers=None: _FakeMigrationHttpClient(headers))

    try:
        # 2a. Failure in post_probe AFTER ARM PATCH -> MUST automatically roll back ARM disableLocalAuth=False AND DB state, and verify recovery 200 OK!
        rb_res = client.post(
            "/api/v1/foundry/resources/res-sweden-01/migrate-auth",
            json={
                "target_mode": "entra_rbac",
                "probe_deployment": "claude-sonnet-4.5",
                "execution_mode": "live_azure",
                "simulate_failure_stage": "post_probe",
            },
        )
        assert rb_res.status_code == 200
        rb_json = rb_res.json()
        assert rb_json["status"] == "rolled_back"
        assert rb_json["rolled_back"] is True
        assert cloud_state["arm_patches"] == [True, False]
        assert cloud_state["disableLocalAuth"] is False
        assert rb_json["pre_probe"]["ok"] is True
        assert rb_json["rollback_probe"]["ok"] is True
        assert rb_json["rollback_probe"]["auth_kind"] == "api_key"
        assert raw_secret_key1 not in json.dumps(rb_json)

        with bundle.db.connect() as conn:
            restored_row = conn.execute("SELECT security_mode, disable_local_auth FROM foundry_resources WHERE id = 'res-sweden-01'").fetchone()
        assert restored_row["security_mode"] == "key_vault"
        assert int(restored_row["disable_local_auth"]) == 0

        # 2b. Clean End-to-End Success (`API Key -> Entra RBAC` + Old Key Rejection Verified + Codex Zsh Script Generated!)
        ok_res = client.post(
            "/api/v1/foundry/resources/res-sweden-01/migrate-auth",
            json={
                "target_mode": "entra_rbac",
                "probe_deployment": "claude-sonnet-4.5",
                "execution_mode": "live_azure",
            },
        )
        assert ok_res.status_code == 200
        ok_json = ok_res.json()
        assert ok_json["status"] == "succeeded"
        assert ok_json["rolled_back"] is False
        assert cloud_state["disableLocalAuth"] is True
        assert ok_json["pre_probe"]["auth_kind"] == "api_key"
        assert ok_json["post_probe"]["auth_kind"] == "entra_bearer"
        assert ok_json["post_probe"]["ok"] is True
        assert ok_json["post_probe"]["legacy_key_rejected"] is True
        assert ok_json["post_probe"]["legacy_key_status_code"] == 401
        assert "az account get-access-token" in ok_json["codex_entra_bundle"]["zsh_token_script"]
        assert raw_secret_key1 not in json.dumps(ok_json)

        hist = client.get("/api/v1/foundry/auth-migrations").json()["items"]
        assert len(hist) >= 2
        assert raw_secret_key1 not in json.dumps(hist)
    finally:
        bundle.azure_ctl.mode = orig_mode


def test_v501_classic_openai_vs_foundry_badge_fold_and_azure_policy_disable_local_auth_reconcile(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard import security_and_azure
    from foundry_guard.database import utc_now_iso

    bundle = client.app.state.demo_bundle
    now_iso = utc_now_iso()

    # 1. Insert a 0-deployment classic Azure OpenAI resource (`test-anta`, kind="OpenAI") with contradictory
    #    stale DB state (`security_mode='key_vault'` while corporate Azure Policy has `disable_local_auth=1`)
    with bundle.db.connect() as conn:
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
                "res-test-anta",
                "test-anta",
                "1c407d54-0f88-4ab5-bd4e-2ce2289ca6e3",
                "AI",
                "eastus",
                "https://test-anta.openai.azure.com/",
                "OpenAI",
                "key_vault",
                1,
                0,
                "kv-test-anta",
                "key1",
                "live••••key1",
                "live••••key2",
                45,
                now_iso,
                14,
                now_iso,
                now_iso,
            ),
        )

    # 2. Verify Pulse raises ZERO false remediation findings on `test-anta` (disable_local_auth=1 & 0-dep classic OpenAI!)
    pulse = client.get("/api/v1/pulse").json()
    finding_names = [f["resource_name"] for f in pulse["security_findings"]]
    assert "test-anta" not in finding_names

    # 3. Verify Inventory self-heals `security_mode` -> `entra_rbac` and flags `is_classic_empty_openai = True`!
    inv = client.get("/api/v1/foundry/inventory").json()
    anta = next(r for r in inv["resources"] if r["name"] == "test-anta")
    assert anta["security_mode"] == "entra_rbac"
    assert anta["disable_local_auth"] == 1
    assert anta["resource_kind_label"] == "经典 Azure OpenAI"
    assert anta["is_classic_empty_openai"] is True

    topo = client.get("/api/v1/topology/live").json()
    anta_topo = next(t for t in topo["foundry_targets"] if t["name"] == "test-anta")
    assert anta_topo["is_classic_empty_openai"] is True
    # Active/Foundry targets sort ahead of dormant classic empty OpenAI shells
    assert topo["foundry_targets"][0]["name"] != "test-anta"

    # 4. Verify Corporate Azure Policy `RequestDisallowedByPolicy` when attempting to enable local keys is caught & auto-rolled-back!
    class _PolicyDenyHttp:
        def __init__(self, headers: dict[str, str] | None = None) -> None:
            self.headers = headers or {}

        def __enter__(self) -> "_PolicyDenyHttp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> object:
            class _R:
                status_code = 200
                text = '{"properties":{"disableLocalAuth":true}}'

                @staticmethod
                def json() -> dict:
                    return {"properties": {"disableLocalAuth": True}}

            return _R()

        def patch(self, url: str, **kwargs: object) -> object:
            class _Deny:
                status_code = 403
                text = '{"error":{"code":"RequestDisallowedByPolicy","message":"Resource test-anta was disallowed by policy."}}'

            return _Deny()

    orig_mode = bundle.azure_ctl.mode
    bundle.azure_ctl.mode = "live"
    bundle.db.set_setting("connection_settings", {**bundle.db.get_setting("connection_settings"), "workspace_mode": "azure_live"})
    client.put(
        "/api/v1/architecture/consent",
        json={
            "l1_read_only_inventory": True,
            "l1_azure_monitor_metrics": True,
            "l2_live_benchmark_probes": True,
            "l3_allow_resource_mutations": True,
            "confirmed_by": "policy-test@contoso.com",
        },
    )
    monkeypatch.setattr(bundle.azure_ctl, "get_bearer_token", lambda *_a, **_kw: "fake-arm-tok")
    monkeypatch.setattr(bundle.azure_ctl, "get_resource_cognitive_token", lambda *_a, **_kw: "fake-cog-tok")
    monkeypatch.setattr(security_and_azure, "build_resilient_http_client", lambda headers=None: _PolicyDenyHttp(headers))
    try:
        pol_res = client.post(
            "/api/v1/foundry/resources/res-test-anta/migrate-auth",
            json={"target_mode": "auto_rotation", "execution_mode": "live_azure"},
        ).json()
        assert pol_res["status"] == "rolled_back"
        assert pol_res["rolled_back"] is True
        assert "Azure Policy" in pol_res["error_reason"]
    finally:
        bundle.azure_ctl.mode = orig_mode


def test_v51_ubuntu_imds_multiacct_isolation_gateway_idempotency_and_appsec(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard import multi_account_and_consent
    from foundry_guard.main import create_app

    import os
    import shutil

    # 1. Verify Ubuntu Turnkey Installer dry-run + permanent guard against `$SUDO_BIN -E` (`-E: command not found` under sudo!)
    ubuntu_sh = REPO_ROOT / "deploy" / "install-ubuntu.sh"
    ubuntu_txt = ubuntu_sh.read_text(encoding="utf-8")
    assert "$SUDO_BIN" not in ubuntu_txt, "Never expand empty $SUDO_BIN before flags like -E; always use run_root()!"
    assert "run_root env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a bash -" in ubuntu_txt
    u_proc = subprocess.run(["bash", str(ubuntu_sh), "--dry-run"], capture_output=True, text=True, check=True)
    assert "Dry-run OK" in u_proc.stdout

    # Simulate running `sudo ./deploy/install-ubuntu.sh --with-docker --with-az-cli` as root (`id -u` == 0) with mocked binaries
    fake_bin = tmp_path / "fake-root-bin"
    fake_bin.mkdir()
    mock_log = tmp_path / "root-calls.log"
    for tool_name, body in {
        "id": '#!/usr/bin/env bash\nif [[ "${1:-}" == "-u" ]]; then echo 0; else echo root; fi\n',
        "node": '#!/usr/bin/env bash\necho "v12.0.0"\n',
        "npm": '#!/usr/bin/env bash\necho "6.0.0"\n',
        "apt-get": f'#!/usr/bin/env bash\necho "apt-get $*" >> "{mock_log}"\n',
        "curl": '#!/usr/bin/env bash\necho "echo nodesource_or_az_ok"\n',
        "systemctl": f'#!/usr/bin/env bash\necho "systemctl $*" >> "{mock_log}"\n',
        "usermod": f'#!/usr/bin/env bash\necho "usermod $*" >> "{mock_log}"\n',
        "ufw": '#!/usr/bin/env bash\necho "Status: inactive"\n',
    }.items():
        p = fake_bin / tool_name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)

    sim_repo = tmp_path / "sim-ubuntu-repo"
    (sim_repo / "deploy").mkdir(parents=True)
    shutil.copy2(ubuntu_sh, sim_repo / "deploy" / "install-ubuntu.sh")
    fake_svc = sim_repo / "service-ctl.sh"
    fake_svc.write_text(f'#!/usr/bin/env bash\necho "service-ctl $*" >> "{mock_log}"\n', encoding="utf-8")
    fake_svc.chmod(0o755)
    sim_env = {
        **os.environ,
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "SUDO_USER": "azureuser",
    }
    sim_root_run = subprocess.run(
        ["bash", str(sim_repo / "deploy" / "install-ubuntu.sh"), "--with-docker", "--with-az-cli"],
        env=sim_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Ubuntu Server Ready!" in sim_root_run.stdout
    assert "azureuser@<VM_PUBLIC_IP>" in sim_root_run.stdout
    logged_cmds = mock_log.read_text(encoding="utf-8")
    assert "apt-get install -y -qq nodejs" in logged_cmds
    assert "service-ctl install --host 0.0.0.0 --port 8787 --system" in logged_cmds

    gw_dir = tmp_path / "gw-ubuntu-safe"
    b_proc = subprocess.run(
        [
            "bash",
            str(BOOTSTRAP_SH),
            "--engine",
            "litellm",
            "--port",
            "59421",
            "--bind-host",
            "127.0.0.1",
            "--install-dir",
            str(gw_dir),
            "--dry-run",
            "--json-only",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(b_proc.stdout)["action"] == "dry_run_prepared"
    compose_txt = (gw_dir / "docker-compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1:59421:4000" in compose_txt
    assert "FG_BRIDGE_VIRTUAL_KEY:" in compose_txt
    assert "AZURE_AD_TOKEN:" in compose_txt

    # 2. Verify Azure VM Managed Identity (IMDS) + Clean VM Multi-Account Detection when `~/.azure` is logged out!
    monkeypatch.setattr(multi_account_and_consent, "fetch_imds_managed_identity_token", lambda res_url, client_id="": f"imds-tok-{res_url[-9:]}")
    imds_acct = client.post(
        "/api/v1/accounts",
        json={
            "alias": "Ubuntu VM Managed Identity",
            "cloud_env": "AzureCloud",
            "auth_type": "managed_identity",
        },
    ).json()
    assert imds_acct["auth_type"] == "managed_identity"
    assert imds_acct["auth_ready"] is True

    bundle = client.app.state.demo_bundle
    orig_mode = bundle.azure_ctl.mode
    bundle.azure_ctl.mode = "live"
    bundle.db.set_setting("connection_settings", {**bundle.db.get_setting("connection_settings"), "workspace_mode": "azure_live"})
    monkeypatch.setattr(bundle.azure_ctl.az_manager, "resolve_az_binary", lambda: None)
    bundle.azure_ctl.invalidate_caches()
    try:
        st_imds = bundle.azure_ctl.detect_az_cli_status(force=True)
        assert st_imds["logged_in"] is True
        assert st_imds["active_mode"] == "multi_account_pool_live"
    finally:
        bundle.azure_ctl.mode = orig_mode
        bundle.azure_ctl.invalidate_caches()

    # Verify deleting secondary account removes its profile cleanly
    del_imds = client.delete(f"/api/v1/accounts/{imds_acct['id']}")
    assert del_imds.status_code == 200

    # 3. Verify Cross-Tenant / Multi-Account Principal Sub-Key Resource Isolation (`allowed_resources`) + `resource/model` Prefix!
    sweden_only_key = client.post(
        "/api/v1/principals",
        json={
            "email": "tenant-b-dev@partner.com",
            "display_name": "Tenant B Scoped Dev",
            "allowed_regions": [],
            "allowed_models": ["*"],
            "allowed_resources": ["foundry-sweden-hub"],
        },
    ).json()["virtual_key"]
    hdr_b = {"Authorization": f"Bearer {sweden_only_key}"}

    # GET /v1/models must expose ONLY deployments on foundry-sweden-hub (NOT foundry-eastus2-prod!)
    m_list = client.get("/v1/models", headers=hdr_b).json()["data"]
    assert all("foundry-sweden-hub" in m["owned_by"] for m in m_list)

    # Calling gpt-5.4 (deployed ONLY on Tenant A's foundry-eastus2-prod) MUST be blocked with 403 resource_not_permitted!
    cross_tenant_call = client.post("/v1/responses", headers=hdr_b, json={"model": "gpt-5.4", "input": "Attempt cross-tenant"})
    assert cross_tenant_call.status_code == 403
    assert cross_tenant_call.json()["error"]["code"] == "resource_not_permitted"

    # Calling explicit `foundry-sweden-hub/claude-sonnet-4.5` succeeds 200 OK!
    ok_scoped_call = client.post(
        "/v1/responses",
        headers=hdr_b,
        json={"model": "foundry-sweden-hub/claude-sonnet-4.5", "input": "Allowed tenant call"},
    )
    assert ok_scoped_call.status_code == 200

    # 4. Verify Docker `host.docker.internal` Bridge Rewrite, Auto-Generated `admin_key`, Bridge Multi-IP Exemption & ZERO 200% Double-Counting!
    gw_boot = client.post(
        "/api/v1/gateways/bootstrap",
        json={
            "target_type": "local",
            "engine": "litellm",
            "port": 59422,
            "admin_key": "",
            "upstream_mode": "fg_bridge",
            "upstream_resource_name": "foundry-sweden-hub",
            "fg_bridge_url": "http://127.0.0.1:8787/v1",
            "dry_run": True,
        },
    ).json()
    assert gw_boot["effective_bridge_url"] == "http://host.docker.internal:8787/v1"
    assert gw_boot["generated_admin_key"].startswith("sk-fg-")
    gw_items = client.get("/api/v1/gateways").json()["items"]
    booted_node = next(g for g in gw_items if g["id"] == gw_boot["node_id"])
    assert booted_node["has_admin_key"] == 1

    # Issue a service-bridge key (sending realistic User-Agent: litellm/1.63.0!) and send 4 calls from 4 different IPs
    # -> MUST NOT auto-freeze AND MUST NOT self-cancel to 0 before webhook arrives!
    pulse_baseline = client.get("/api/v1/pulse?path_filter=all").json()["window_24h"]["total_requests"]
    bridge_vk = bundle.db.ensure_service_bridge_principal(alias_tag="litellm-vm-test", allowed_resources=["foundry-sweden-hub"])
    for idx, caller_ip in enumerate(["20.1.1.1", "20.2.2.2", "20.3.3.3", "20.4.4.4"]):
        br_resp = client.post(
            "/v1/responses",
            headers={
                "Authorization": f"Bearer {bridge_vk}",
                "X-Forwarded-For": caller_ip,
                "User-Agent": "litellm/1.63.0",
            },
            json={"model": "claude-sonnet-4.5", "input": f"Bridged req {idx}"},
        )
        assert br_resp.status_code == 200

    # Before webhook arrives, the 4 bridge calls MUST be visible (+4, NOT self-cancelled to +0!)
    pulse_before_wh = client.get("/api/v1/pulse?path_filter=all").json()["window_24h"]["total_requests"]
    assert pulse_before_wh == pulse_baseline + 4

    # Now ingest 4 matching LiteLLM end-user logs -> Pulse, 5D Ledger & Live Topology MUST deduplicate the 4 bridge hops (no 200% double billing!)
    for idx in range(4):
        client.post(
            "/api/v1/telemetry/litellm-webhook",
            json={
                "call_id": f"vm-bridge-dedup-{idx}",
                "user": f"vm-user-{idx}@contoso.com",
                "model": "openai/claude-sonnet-4.5",
                "api_base": "http://host.docker.internal:8787/v1",
                "prompt_tokens": 2000,
                "completion_tokens": 200,
            },
        )
    pulse_after_wh = client.get("/api/v1/pulse?path_filter=all").json()["window_24h"]["total_requests"]
    assert pulse_after_wh == pulse_before_wh
    topo_live = client.get("/api/v1/topology/live?window_hours=24&account_id=acct-host-default").json()
    sweden_target = next(t for t in topo_live["foundry_targets"] if t["name"] == "foundry-sweden-hub")
    assert "litellm" in sweden_target["active_paths"]

    # 5. Verify SPA Path Traversal Block (`/%2e%2e/...` MUST NEVER leak files outside apps/web/dist!)
    trav_resp = client.get("/%2e%2e/%2e%2e/apps/server/pyproject.toml")
    assert "[project]" not in trav_resp.text

    # Verify 5D Ledger `account_id` / `subscription_id` scoping, `utc_offset_minutes`, and streaming CSV formula neutralization!
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "=cmd|' /C calc'!A0@evil.test",
            "region": "swedencentral",
            "resource_name": "foundry-sweden-hub",
            "deployment_name": "claude-sonnet-4.5",
            "model_name": "claude-sonnet-4.5",
            "usage": {"uncached_input_tokens": 1000, "output_tokens": 100},
        },
    )
    csv_resp = client.get("/api/v1/ledger/export.csv?window_hours=24&utc_offset_minutes=480")
    assert csv_resp.status_code == 200
    assert "\"'=cmd|" in csv_resp.text
    scoped_empty = client.get("/api/v1/ledger/analytics?subscription_id=non-existent-sub-999").json()
    assert scoped_empty["totals"]["calls"] == 0

    # 5. Verify AppSec Guards: SSH Option Injection RCE Block, IMDS SSRF Block, Member Blocked from Non-Preview `/codex/profile`, & Logout!
    ssh_inj = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "ssh", "ssh_host": "-oProxyCommand=id", "engine": "litellm", "dry_run": True},
    )
    assert ssh_inj.status_code == 400

    ssrf_inj = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "external_url", "external_endpoint": "http://169.254.169.254/metadata/identity", "engine": "litellm"},
    )
    assert ssrf_inj.status_code == 400

    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "ubuntu-vm-pass-2026")
    monkeypatch.setenv("FG_MEMBER_PASSCODE", "ubuntu-vm-member-pass-2026")
    app_vm = create_app(db_path=str(tmp_path / "vm_auth.db"))
    with TestClient(app_vm) as c_vm:
        mem_login = c_vm.post(
            "/api/v1/auth/login",
            json={"email": "viewer@contoso.com", "passcode": "ubuntu-vm-member-pass-2026"},
        ).json()
        assert mem_login["role"] == "member"
        mem_tok = mem_login["session_token"]
        # Member can read preview_only=true, but MUST get 403 on preview_only=false (prevents Virtual Key theft!)
        assert c_vm.get("/api/v1/codex/profile?preview_only=true", headers={"X-FG-Session": mem_tok}).status_code == 200
        assert c_vm.get("/api/v1/codex/profile?preview_only=false", headers={"X-FG-Session": mem_tok}).status_code == 403
        # Logout invalidates session immediately
        assert c_vm.post("/api/v1/auth/logout", headers={"X-FG-Session": mem_tok}).status_code == 200
        assert c_vm.get("/api/v1/pulse", headers={"X-FG-Session": mem_tok}).status_code == 401


def test_v52_strict_subscription_selection_gateway_archive_delete_and_probe_dual_stack_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = client.app.state.demo_bundle

    # 1. Gateway Archive / Unarchive / Batch-Archive Unreachable & Dry-Run / Delete Lifecycle
    dry_gw = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "litellm", "port": 59511, "dry_run": True},
    ).json()
    dry_id = dry_gw["node_id"]

    # Dry-run node MUST NOT cause Foundry resources to falsely claim "LiteLLM / NewAPI 渠道已关联"
    inv_initial = client.get("/api/v1/foundry/inventory").json()
    for r in inv_initial["resources"]:
        assert "LiteLLM / NewAPI 渠道已关联" not in (r.get("active_client_tools") or [])

    # Dry-run node is skipped by automatic poll_external_gateways()
    poll_res = client.post("/api/v1/gateways/poll").json()
    assert all(d["node_id"] != dry_id for d in poll_res["details"])

    # Batch-archive moves dry-run/unreachable nodes into archived_items
    batch_arch = client.post("/api/v1/gateways/archive-unreachable").json()
    assert dry_id in batch_arch["archived_node_ids"]
    gw_listed = client.get("/api/v1/gateways").json()
    assert all(g["id"] != dry_id for g in gw_listed["items"])
    assert any(g["id"] == dry_id for g in gw_listed["archived_items"])

    # Unarchive restores node; Delete removes node & credentials cleanly
    assert client.post(f"/api/v1/gateways/{dry_id}/unarchive").status_code == 200
    assert any(g["id"] == dry_id for g in client.get("/api/v1/gateways").json()["items"])
    assert client.post(f"/api/v1/gateways/{dry_id}/archive").status_code == 200
    assert client.delete(f"/api/v1/gateways/{dry_id}").status_code == 200
    gw_after_del = client.get("/api/v1/gateways").json()
    assert all(g["id"] != dry_id for g in gw_after_del["items"] + gw_after_del["archived_items"])

    # 2. Connectivity Probe Dual-Stack Fallback (`listKeys 403` -> automatic `entra_bearer 200 OK`, NEVER `401 (0ms)`)
    #    + Image Modality (`/openai/models`) Probe!
    class _MockFoundryAndArmHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            clen = int(self.headers.get("Content-Length", "0") or 0)
            if clen > 0:
                self.rfile.read(clen)
            if "/listKeys" in self.path:
                self._send_json(403, b'{"error":{"code":"AuthorizationFailed","message":"No listKeys permission"}}')
                return
            if self.path.startswith("/openai/v1/responses"):
                auth_h = self.headers.get("Authorization", "")
                if auth_h == "Bearer valid-entra-cog-token":
                    self._send_json(200, b'{"id":"resp_ok","output_text":"pong"}')
                else:
                    self._send_json(401, b'{"error":"unauthorized"}')
                return
            self._send_json(404, b'{"error":"not_found"}')

        def do_GET(self) -> None:
            if self.path.startswith("/openai/models"):
                if self.headers.get("Authorization") == "Bearer valid-entra-cog-token":
                    self._send_json(200, b'{"data":[{"id":"gpt-image-2"}]}')
                    return
                self._send_json(401, b'{"error":"unauthorized"}')
                return
            self._send_json(404, b'{"error":"not_found"}')

        def log_message(self, format: str, *args: object) -> None:
            return

    mock_srv = HTTPServer(("127.0.0.1", 0), _MockFoundryAndArmHandler)
    mock_port = mock_srv.server_address[1]
    srv_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
    srv_thread.start()
    try:
        with bundle.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO subscription_registry (
                    subscription_id, subscription_name, account_id, account_alias, tenant_id, cloud_env, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subscription_id) DO UPDATE SET subscription_name = excluded.subscription_name
                """,
                ("sub-vs-ent-001", "Visual Studio Enterprise 订阅", "acct-host-default", "Host CLI", "tid-vs-1", "AzureCloud", "2026-12-02T00:00:00+00:00"),
            )
            conn.execute(
                """
                INSERT INTO subscription_registry (
                    subscription_id, subscription_name, account_id, account_alias, tenant_id, cloud_env, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(subscription_id) DO UPDATE SET subscription_name = excluded.subscription_name
                """,
                ("sub-prod-002", "Production AI Sub", "acct-host-default", "Host CLI", "tid-prod-2", "AzureCloud", "2026-12-02T00:00:00+00:00"),
            )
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
                    "res-vs-open-key",
                    "biuch-vs-eastus2",
                    "sub-vs-ent-001",
                    "rg-vs",
                    "eastus2",
                    f"http://127.0.0.1:{mock_port}",
                    "AIServices",
                    "key_vault",
                    0,
                    1,
                    "",
                    "key1",
                    "live••••key1",
                    "live••••key2",
                    45,
                    "2026-12-02T12:00:00+00:00",
                    14,
                    "2026-12-02T00:00:00+00:00",
                    "2026-12-02T00:00:00+00:00",
                ),
            )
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
                    "res-prod-only",
                    "foundry-prod-sub2",
                    "sub-prod-002",
                    "rg-prod",
                    "swedencentral",
                    f"http://127.0.0.1:{mock_port}",
                    "AIServices",
                    "entra_rbac",
                    1,
                    1,
                    "",
                    "key1",
                    "live••••key1",
                    "live••••key2",
                    45,
                    "2026-12-02T12:00:00+00:00",
                    14,
                    "2026-12-02T00:00:00+00:00",
                    "2026-12-02T00:00:00+00:00",
                ),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO foundry_deployments (
                    id, resource_id, resource_name, region, deployment_name, model_name,
                    model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "dep-vs-sol",
                    "res-vs-open-key",
                    "biuch-vs-eastus2",
                    "eastus2",
                    "gpt-6.2-sol",
                    "gpt-6.2-sol",
                    "2026-11-17",
                    "GlobalStandard",
                    100,
                    600,
                    0,
                    "Succeeded",
                    "2026-12-02T00:00:00+00:00",
                ),
            )

        orig_mode = bundle.azure_ctl.mode
        bundle.azure_ctl.mode = "live"
        bundle.db.set_setting(
            "connection_settings",
            {**bundle.db.get_setting("connection_settings"), "workspace_mode": "azure_live"},
        )
        monkeypatch.setattr(bundle.azure_ctl, "_get_resource_arm_token", lambda _r: ("arm-reader-tok", f"http://127.0.0.1:{mock_port}"))
        monkeypatch.setattr(bundle.azure_ctl, "get_resource_cognitive_token", lambda _r: "valid-entra-cog-token")
        monkeypatch.setattr(bundle.azure_ctl.az_manager, "resolve_az_binary", lambda: None)

        # Probe text deployment when ARM listKeys returns 403 -> auto-falls back to Entra Bearer and succeeds 200 OK!
        pr_chat = client.post(
            "/api/v1/foundry/resources/res-vs-open-key/probe-connectivity",
            json={"deployment_name": "gpt-6.2-sol", "auth_override": "auto", "execute_live_azure": True},
        ).json()["probe"]
        assert pr_chat["ok"] is True, pr_chat
        assert pr_chat["status_code"] == 200
        assert pr_chat["auth_kind"] == "entra_bearer"
        assert pr_chat["latency_ms"] > 0

        # Probe image-only deployment (`gpt-image-2`) -> automatically uses `/openai/models` auth probe and succeeds 200 OK!
        pr_img = client.post(
            "/api/v1/foundry/resources/res-vs-open-key/probe-connectivity",
            json={"deployment_name": "gpt-image-2", "auth_override": "auto", "execute_live_azure": True},
        ).json()["probe"]
        assert pr_img["ok"] is True
        assert pr_img["status_code"] == 200
        assert pr_img["wire_protocol"] == "openai_models_list"
    finally:
        bundle.azure_ctl.mode = orig_mode
        mock_srv.shutdown()

    # 3. Strict Subscription Checkbox Scoping ("只有勾选了的订阅才可以纳管和统计" + Uncheckable Default Subscription Fix!)
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "dev-vs@contoso.com",
            "region": "eastus2",
            "resource_name": "biuch-vs-eastus2",
            "deployment_name": "gpt-6.2-sol",
            "model_name": "gpt-6.2-sol",
            "usage": {"uncached_input_tokens": 3000, "output_tokens": 300},
        },
    )
    client.post(
        "/api/v1/telemetry/ingest",
        json={
            "principal_email": "dev-prod@contoso.com",
            "region": "swedencentral",
            "resource_name": "foundry-prod-sub2",
            "deployment_name": "gpt-5.4",
            "model_name": "gpt-5.4",
            "usage": {"uncached_input_tokens": 2000, "output_tokens": 200},
        },
    )

    # 3a. Check ONLY `sub-prod-002` (unchecking `sub-vs-ent-001` Visual Studio Enterprise 订阅!)
    put_sub2 = client.put(
        "/api/v1/settings/connection",
        json={
            "workspace_mode": "demo_sandbox",
            "auth_method": "az_cli",
            "selected_subscriptions": ["sub-prod-002"],
            "subscriptions_explicitly_configured": True,
        },
    )
    assert put_sub2.status_code == 200
    assert put_sub2.json()["settings"]["selected_subscriptions"] == ["sub-prod-002"]

    inv_sub2 = client.get("/api/v1/foundry/inventory").json()
    res_names_sub2 = [r["name"] for r in inv_sub2["resources"]]
    assert "foundry-prod-sub2" in res_names_sub2
    assert "biuch-vs-eastus2" not in res_names_sub2
    host_acct = next(a for a in inv_sub2["accounts"] if a["id"] == "acct-host-default")
    assert [s["subscription_id"] for s in host_acct["managed_subscriptions"]] == ["sub-prod-002"]

    # Pulse, Ledger & 5D Analytics MUST exclude unchecked `sub-vs-ent-001` (`dev-vs@contoso.com`)!
    ledger_sub2 = client.get("/api/v1/ledger?limit=50").json()["items"]
    assert any(it["principal_email"] == "dev-prod@contoso.com" for it in ledger_sub2)
    assert all(it["principal_email"] != "dev-vs@contoso.com" for it in ledger_sub2)
    ana_sub2 = client.get("/api/v1/ledger/analytics?window_hours=24").json()
    assert all(st["resource_name"] == "foundry-prod-sub2" for st in ana_sub2["unified_stream"])

    # 3b. Uncheck ALL subscriptions (`selected_subscriptions=[]`, `subscriptions_explicitly_configured=True`)
    put_empty = client.put(
        "/api/v1/settings/connection",
        json={
            "workspace_mode": "demo_sandbox",
            "auth_method": "az_cli",
            "selected_subscriptions": [],
            "subscriptions_explicitly_configured": True,
        },
    )
    assert put_empty.status_code == 200
    assert put_empty.json()["settings"]["selected_subscriptions"] == []
    assert put_empty.json()["settings"]["subscriptions_explicitly_configured"] is True

    inv_zero = client.get("/api/v1/foundry/inventory").json()
    assert inv_zero["resources"] == []
    assert inv_zero["quotas"] == []
    pulse_zero = client.get("/api/v1/pulse?path_filter=all").json()
    assert pulse_zero["window_24h"]["total_requests"] == 0
    ana_zero = client.get("/api/v1/ledger/analytics?window_hours=24").json()
    assert ana_zero["totals"]["calls"] == 0

    # 4. Verify v5.1.1 -> v5.2.0 DB Upgrade Self-Heal of legacy fabricated `kv-<name[:16]>` & Live ARM Sync Upsert (`auth_migration_runs`)
    with bundle.db.connect() as conn:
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
                "res-legacy-aoai",
                "AOAI-Ericwang",
                "sub-vs-ent-001",
                "rg-vs",
                "eastus",
                "https://aoai-ericwang.cognitiveservices.azure.com",
                "OpenAI",
                "key_vault",
                0,
                1,
                "kv-AOAI-Ericwang",
                "key1",
                "live••••key1",
                "live••••key2",
                45,
                "2026-12-02T12:00:00+00:00",
                14,
                "2026-12-02T00:00:00+00:00",
                "2026-12-02T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO foundry_deployments (
                id, resource_id, resource_name, region, deployment_name, model_name,
                model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "dep-aoai-astra",
                "res-legacy-aoai",
                "AOAI-Ericwang",
                "eastus",
                "gpt-6-astra",
                "gpt-6-astra",
                "2026-11-17",
                "GlobalStandard",
                120,
                720,
                0,
                "Succeeded",
                "2026-12-02T00:00:00+00:00",
            ),
        )
    # Re-running schema init self-heals legacy `kv-AOAI-Ericwang` -> `''` immediately on boot!
    bundle.db._init_schema()
    with bundle.db.connect() as conn:
        healed_kv = conn.execute("SELECT key_vault_name FROM foundry_resources WHERE id = 'res-legacy-aoai'").fetchone()["key_vault_name"]
        assert healed_kv == ""

    # 5. Permanent Regression (v5.2.1 & v5.2.2): service-ctl.sh ownership repair + Managed Identity host alias & 0ms Entra proxy header!
    svc_txt = (REPO_ROOT / "service-ctl.sh").read_text(encoding="utf-8")
    assert "repair_repo_ownership()" in svc_txt
    assert 'rm -f "${REPO_DIR}/apps/web/tsconfig.tsbuildinfo"' in svc_txt
    assert 'chown -R "${target_u}:${target_g}" "$REPO_DIR"' in svc_txt

    client.put(
        "/api/v1/settings/connection",
        json={
            "workspace_mode": "demo_sandbox",
            "auth_method": "managed_identity",
            "selected_subscriptions": ["sub-prod-002"],
            "subscriptions_explicitly_configured": True,
        },
    )
    accts_mi = client.get("/api/v1/accounts").json()["items"]
    host_mi = next(a for a in accts_mi if a["id"] == "acct-host-default")
    assert host_mi["alias"] == "Azure VM 托管身份 (IMDS)"

    # 6. Permanent Regression (v5.2.3): Idempotent Gateway Admin Key Lifecycle — repeated bootstrap MUST reuse exact same Admin Key!
    gw_run1 = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "litellm", "port": 59533, "admin_key": "", "dry_run": True},
    ).json()
    gw_run2 = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "litellm", "port": 59533, "admin_key": "", "dry_run": True},
    ).json()
    assert gw_run1["admin_key_source"] == "newly_generated"
    assert gw_run2["admin_key_source"] == "reused_existing"
    assert gw_run1["generated_admin_key"] == gw_run2["generated_admin_key"]
    cred_get = client.get(f"/api/v1/gateways/{gw_run1['node_id']}/credentials").json()
    assert cred_get["admin_key"] == gw_run1["generated_admin_key"]
    assert "curl -sS" in cred_get["sample_curl"]

    # 7. Permanent Regression (v5.2.4):
    #    - `bound_models` exposed on `/api/v1/gateways`
    #    - NewAPI `NEWAPI_CLIENT_KEY` (`sk-<48hex>`, zero internal hyphens!) distinct from `admin_key`
    #    - `/test-inference` 1-click live test & `:8787/v1/chat/completions` auto Chat->Responses bridge for `gpt-6-astra`!
    client.put(
        "/api/v1/settings/connection",
        json={
            "workspace_mode": "demo_sandbox",
            "auth_method": "az_cli",
            "selected_subscriptions": [],
            "subscriptions_explicitly_configured": False,
        },
    )
    with bundle.db.connect() as conn:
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
                "res-v524-astra",
                "ericwang-ai",
                "sub-prod-002",
                "rg-ai",
                "eastus",
                "https://ericwang-ai.cognitiveservices.azure.com",
                "AIServices",
                "entra_rbac",
                1,
                1,
                "",
                "key1",
                "live••••key1",
                "live••••key2",
                45,
                "2026-12-02T12:00:00+00:00",
                14,
                "2026-12-02T00:00:00+00:00",
                "2026-12-02T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO foundry_deployments (
                id, resource_id, resource_name, region, deployment_name, model_name,
                model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "dep-v524-astra",
                "res-v524-astra",
                "ericwang-ai",
                "eastus",
                "gpt-6-astra",
                "gpt-6-astra",
                "2026-11-17",
                "GlobalStandard",
                120,
                720,
                0,
                "Succeeded",
                "2026-12-02T00:00:00+00:00",
            ),
        )
    newapi_dry = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "newapi", "port": 59534, "admin_key": "", "dry_run": True},
    ).json()
    gw_items_v524 = client.get("/api/v1/gateways").json()["items"]
    na_node = next(g for g in gw_items_v524 if g["id"] == newapi_dry["node_id"])
    assert len(na_node["bound_models"]) > 0

    na_cred = client.get(f"/api/v1/gateways/{newapi_dry['node_id']}/credentials").json()
    assert na_cred["inference_api_key"].startswith("sk-")
    assert na_cred["inference_api_key"] != na_cred["admin_key"]
    # NewAPI splits on '-' after 'sk-', so client key body MUST have zero hyphens!
    assert "-" not in na_cred["inference_api_key"][3:]


def test_v53_three_layer_key_lifecycle_zero_leak_hygiene_and_ubuntu_imds_shield(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone
    from foundry_guard.crypto_and_redaction import ENC_PREFIX
    from foundry_guard.main import create_app

    bundle = client.app.state.demo_bundle

    # 1. Layer 2: Unified Gateway Sub-Key Issuance (`litellm`), Encrypted At-Rest `gateway_token_id`,
    #    Codex Profile Preservation, 0h Emergency Revocation, Attribution Mapping & Permanent Delete!
    gw_l = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "litellm", "port": 59601, "dry_run": True},
    ).json()
    p_litellm = client.post(
        "/api/v1/principals",
        json={
            "email": "dev.litellm@contoso.com",
            "display_name": "LiteLLM Dev",
            "team": "Platform Eng",
            "target_channel": "litellm",
            "bound_gateway_node_id": gw_l["node_id"],
            "allowed_regions": [],
            "allowed_models": ["*"],
        },
    ).json()
    pid = p_litellm["id"]
    issued_key = p_litellm["virtual_key"]
    assert issued_key.startswith("sk-litellm-")
    assert "••••" in p_litellm["gateway_key_masked"]

    # SQLite `gateway_token_id` MUST be envelope-encrypted (`enc:v1:...`), NEVER raw `sk-...`!
    with bundle.db.connect() as conn:
        raw_row = conn.execute("SELECT gateway_token_id FROM principals WHERE id = ?", (pid,)).fetchone()
        assert str(raw_row["gateway_token_id"]).startswith(ENC_PREFIX)
        assert issued_key not in str(raw_row["gateway_token_id"])

    # `GET /api/v1/codex/profile` must NOT clobber non-builtin `codex_sync_keys[pid]`!
    prof_res = client.get("/api/v1/codex/profile?email=dev.litellm@contoso.com").json()
    assert prof_res["api_key"] == issued_key
    blind_cp = client.get(f"/api/v1/principals/{pid}/copy-key").json()
    assert blind_cp["api_key"] == issued_key

    # Attribution mapping: LiteLLM webhook/spend log with `fg:dev.litellm@contoso.com` resolves to real human principal + hop_trace!
    bundle.collector.ingest_litellm_webhook(
        [
            {
                "request_id": "req-v53-attr-001",
                "model": "gpt-6.2-sol",
                "prompt_tokens": 1200,
                "completion_tokens": 200,
                "metadata": {"user_api_key_alias": "fg:dev.litellm@contoso.com", "requester_ip_address": "10.20.30.40"},
            }
        ],
        node_id=gw_l["node_id"],
    )
    ledger_an = client.get("/api/v1/ledger/analytics?window_hours=24").json()
    mapped_item = next(r for r in ledger_an["unified_stream"] if r["actor_label"] == "dev.litellm@contoso.com")
    assert "Platform Eng" in mapped_item["team_or_source"]
    assert mapped_item["hop_trace"]["entry_gateway"].startswith("LiteLLM")

    # 0h Emergency Revocation (`grace_hours=0`) immediately wipes `prev_virtual_key_hash`!
    rot0 = client.post(f"/api/v1/principals/{pid}/rotate-key", json={"grace_hours": 0}).json()
    assert rot0["grace_hours"] == 0
    assert rot0["grace_expires_at"] == ""
    with bundle.db.connect() as conn:
        prev_h = conn.execute("SELECT prev_virtual_key_hash FROM principals WHERE id = ?", (pid,)).fetchone()["prev_virtual_key_hash"]
        assert prev_h == ""

    # Member RBAC check: `role="member"` MUST get 403 on `/principals/{id}/copy-key` and `/security/key-hygiene`!
    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "v53-test-passcode-9988")
    monkeypatch.setenv("FG_MEMBER_PASSCODE", "v53-member-passcode-7766")
    auth_app = create_app(db_path=str(tmp_path / "rbac_v53.db"))
    with TestClient(auth_app) as ac:
        m_login = ac.post(
            "/api/v1/auth/login",
            json={"email": "viewer@contoso.com", "passcode": "v53-member-passcode-7766"},
        ).json()
        assert m_login["role"] == "member"
        m_tok = m_login["session_token"]
        m_hdr = {"X-FG-Session": m_tok}
        p_items = ac.get("/api/v1/principals", headers=m_hdr).json()["items"]
        assert ac.get(f"/api/v1/principals/{p_items[0]['id']}/copy-key", headers=m_hdr).status_code == 403
        assert ac.get("/api/v1/security/key-hygiene", headers=m_hdr).status_code == 403
    monkeypatch.delenv("FG_REQUIRE_CONSOLE_AUTH", raising=False)
    monkeypatch.delenv("FG_ADMIN_PASSCODE", raising=False)
    monkeypatch.delenv("FG_MEMBER_PASSCODE", raising=False)

    # 2. HITL Hygiene Age Guard: Brand-new 0-call key (<14d) MUST NOT be flagged, whereas >=14d unused key IS swept!
    fresh_emp = client.post(
        "/api/v1/principals",
        json={"email": "brandnew.hire@contoso.com", "display_name": "New Hire", "team": "Core"},
    ).json()
    stale_emp = client.post(
        "/api/v1/principals",
        json={"email": "stale.poc@contoso.com", "display_name": "Stale PoC", "team": "Temp"},
    ).json()
    old_iso = (datetime.now(timezone.utc) - timedelta(days=20)).replace(microsecond=0).isoformat()
    with bundle.db.connect() as conn:
        conn.execute("UPDATE principals SET created_at = ? WHERE id = ?", (old_iso, stale_emp["id"]))
    bundle.db.ensure_service_bridge_principal(alias_tag="orphan-gw", owner_node_id="gw-deleted-node-9999")

    hyg = client.get("/api/v1/security/key-hygiene").json()
    flagged_emails = {k["email"] for k in hyg["zero_call_or_frozen_keys"]}
    assert "brandnew.hire@contoso.com" not in flagged_emails
    assert "stale.poc@contoso.com" in flagged_emails
    assert len(hyg["orphan_bridge_keys"]) >= 1

    approved = client.post(
        "/api/v1/security/key-hygiene/approve",
        json={"sweep_zero_call_test_keys": True, "sweep_orphan_bridge_keys": True, "archive_dry_run_gateways": True},
    ).json()
    assert approved["swept_test_keys"] >= 1
    assert approved["swept_orphan_bridges"] >= 1
    assert approved["post_audit"]["cleanable_total"] == 0
    remaining_emails = {p["email"] for p in client.get("/api/v1/principals").json()["items"]}
    assert "brandnew.hire@contoso.com" in remaining_emails
    assert "stale.poc@contoso.com" not in remaining_emails

    # Permanent Delete removes test principal & strips `gateway_token_id`
    del_resp = client.delete(f"/api/v1/principals/{pid}")
    assert del_resp.status_code == 200
    assert "gateway_token_id" not in del_resp.json()

    # 3. Layer 3: Masked Credentials, Atomic Gateway Key Rotation (preserving bridge grace slot!), Compose Zero-Inline-Secret & Symlink-Safe Purge!
    gw_rot_node = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "newapi", "port": 59602, "dry_run": True},
    ).json()
    nid = gw_rot_node["node_id"]
    masked_cred = client.get(f"/api/v1/gateways/{nid}/credentials?masked=true").json()
    assert masked_cred["admin_key"] == ""
    assert masked_cred["inference_api_key"] == ""
    assert "••••" in masked_cred["sample_curl"]

    # First mint bridge slot, then rotate gateway keys with 24h grace -> prev_virtual_key_hash MUST NOT be double-evicted!
    bundle.db.ensure_service_bridge_principal(alias_tag=nid[:18], owner_node_id=nid, grace_hours=24)
    rot_gw = client.post(
        f"/api/v1/gateways/{nid}/rotate-keys",
        json={"rotate_bridge_key": True, "rotate_client_key": True, "rotate_admin_key": True, "grace_hours": 24},
    )
    assert rot_gw.status_code == 200
    assert set(rot_gw.json()["rotated_layers"]) == {"admin_master_key", "fg_bridge_key", "client_inference_key"}

    # Verify compose & litellm_config hold ZERO plaintext admin keys, and `--mode purge` refuses symlinks!
    purge_target = tmp_path / "gateway-newapi-59609"
    subprocess.run(
        [
            "bash",
            str(BOOTSTRAP_SH),
            "--engine",
            "litellm",
            "--port",
            "59609",
            "--admin-key",
            "sk-fg-supersecret99887766",
            "--install-dir",
            str(purge_target),
            "--dry-run",
            "--json-only",
        ],
        check=True,
        capture_output=True,
    )
    assert "sk-fg-supersecret99887766" not in (purge_target / "docker-compose.yml").read_text(encoding="utf-8")
    assert "sk-fg-supersecret99887766" not in (purge_target / "litellm_config.yaml").read_text(encoding="utf-8")

    # Symlink attack check: `--mode purge` on a symlink named `gateway-evil/` MUST NOT delete real target!
    victim_dir = tmp_path / "precious-victim"
    victim_dir.mkdir()
    (victim_dir / "docker-compose.yml").write_text("keep", encoding="utf-8")
    evil_link = tmp_path / "gateway-evil"
    evil_link.symlink_to(victim_dir)
    subprocess.run(
        ["bash", str(BOOTSTRAP_SH), "--engine", "litellm", "--mode", "purge", "--install-dir", f"{evil_link}/", "--json-only"],
        check=True,
        capture_output=True,
    )
    assert (victim_dir / "docker-compose.yml").is_file()

    # Real gateway directory with marker file IS cleanly purged
    subprocess.run(
        ["bash", str(BOOTSTRAP_SH), "--engine", "litellm", "--mode", "purge", "--install-dir", str(purge_target), "--json-only"],
        check=True,
        capture_output=True,
    )
    assert not purge_target.exists()

    # Verify Ubuntu installer includes IMDS Docker container shield (`169.254.169.254/32 -j DROP`) & systemd reboot persistence
    ubuntu_txt = (REPO_ROOT / "deploy" / "install-ubuntu.sh").read_text(encoding="utf-8")
    assert "169.254.169.254/32 -j DROP" in ubuntu_txt
    assert "imds-shield.conf" in ubuntu_txt


def test_v531_newapi_mode_single_anti_false_200_and_zero_click_503_self_heal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard import security_and_azure

    gw_na = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "newapi", "port": 59615, "dry_run": True},
    ).json()
    nid = gw_na["node_id"]

    state: dict[str, object] = {
        "saved_channels": {},
        "fix_called": False,
        "post_payloads": [],
        "chat_calls": 0,
    }

    class _FakeNewApiResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self) -> dict:
            return self._payload

    class _FakeNewApiClient:
        def __init__(self, headers: dict[str, str] | None = None) -> None:
            self.headers = headers or {}

        def __enter__(self) -> "_FakeNewApiClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> _FakeNewApiResp:
            if "/api/channel/" in url:
                saved_map = state["saved_channels"]
                assert isinstance(saved_map, dict)
                items = [{"id": idx + 1, **ch_v} for idx, ch_v in enumerate(saved_map.values())]
                return _FakeNewApiResp(200, {"success": True, "data": {"items": items}})
            return _FakeNewApiResp(200, {"success": True})

        def delete(self, url: str, **kwargs: object) -> _FakeNewApiResp:
            return _FakeNewApiResp(200, {"success": True})

        def put(self, url: str, headers: dict[str, str] | None = None, json: dict | None = None, **kwargs: object) -> _FakeNewApiResp:  # noqa: A002
            if isinstance(json, dict) and json.get("name"):
                saved_map = state["saved_channels"]
                assert isinstance(saved_map, dict)
                saved_map[str(json["name"])] = json
            return _FakeNewApiResp(200, {"success": True})

        def post(self, url: str, headers: dict[str, str] | None = None, json: dict | None = None, **kwargs: object) -> _FakeNewApiResp:  # noqa: A002
            if url.endswith("/api/channel/"):
                assert isinstance(json, dict)
                cast_list = state["post_payloads"]
                assert isinstance(cast_list, list)
                cast_list.append(json)
                # Reproduce exact QuantumNous/new-api v0.11+ behavior: flat JSON returns HTTP 200 with success=False!
                if json.get("mode") != "single" or not isinstance(json.get("channel"), dict):
                    return _FakeNewApiResp(200, {"success": False, "message": "Unsupported add mode"})
                ch = json["channel"]
                assert ch.get("group") == "default"
                saved_map = state["saved_channels"]
                assert isinstance(saved_map, dict)
                saved_map[str(ch["name"])] = ch
                return _FakeNewApiResp(200, {"success": True, "data": {"id": len(saved_map)}})
            if url.endswith("/api/channel/fix"):
                state["fix_called"] = True
                return _FakeNewApiResp(200, {"success": True, "data": {"success": 6, "fails": 0}})
            if url.endswith("/v1/chat/completions"):
                state["chat_calls"] = int(state["chat_calls"]) + 1  # type: ignore[arg-type]
                saved_map = state["saved_channels"]
                if not isinstance(saved_map, dict) or len(saved_map) == 0:
                    return _FakeNewApiResp(
                        503,
                        {
                            "error": {
                                "code": "model_not_found",
                                "message": "No available channel for model gpt-6.2-sol under group default (distributor)",
                            }
                        },
                    )
                return _FakeNewApiResp(
                    200,
                    {"choices": [{"message": {"content": "OK from healed NewAPI channel!"}}]},
                )
            return _FakeNewApiResp(200, {"success": True})

    monkeypatch.setattr(security_and_azure, "build_resilient_http_client", _FakeNewApiClient)

    # Clicking 1-click test-inference when NewAPI returns 503 No available channel MUST auto-heal via mode='single' + /api/channel/fix and succeed 200 OK!
    tr = client.post(f"/api/v1/gateways/{nid}/test-inference", json={"model": "gpt-6.2-sol"}).json()
    assert tr["ok"] is True
    assert tr["status_code"] == 200
    assert "OK from healed NewAPI" in tr["reply_preview"]
    assert isinstance(state["saved_channels"], dict) and len(state["saved_channels"]) >= 1
    assert state["fix_called"] is True
    assert int(state["chat_calls"]) == 2  # type: ignore[arg-type]

    # Also verify False-200 rejection when external API rejects both modes with HTTP 200 + {"success": false}
    class _AlwaysFalse200Client(_FakeNewApiClient):
        def get(self, url: str, **kwargs: object) -> _FakeNewApiResp:
            return _FakeNewApiResp(200, {"success": False, "message": "unauthorized"})

        def post(self, url: str, headers: dict[str, str] | None = None, json: dict | None = None, **kwargs: object) -> _FakeNewApiResp:  # noqa: A002
            return _FakeNewApiResp(200, {"success": False, "message": "Unsupported add mode"})

    monkeypatch.setattr(security_and_azure, "build_resilient_http_client", _AlwaysFalse200Client)
    sync_fail = client.post(f"/api/v1/gateways/{nid}/sync-channels").json()
    assert sync_fail["pushed_models"] == 0
    assert str(sync_fail["status"]).startswith("failed:")


def test_v540_multi_resource_gateways_pinned_proxy_and_copilot_multi_account_scoping(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from foundry_guard.github_copilot_governance import GitHubCopilotGovernanceEngine

    # 1. Default gateway bootstrap (empty upstream_resource_name) MUST auto-aggregate ALL Foundry resources, never lock onto resources[0]!
    res_list = client.get("/api/v1/foundry/inventory").json()["resources"]
    assert len(res_list) >= 2
    r0_name = res_list[0]["name"]
    r1_name = res_list[1]["name"]

    prev = client.post(
        "/api/v1/gateways/preview",
        json={"target_type": "local", "engine": "litellm", "port": 59701, "upstream_mode": "fg_bridge"},
    ).json()
    assert f"/res/{r0_name}/v1" in prev["litellm_config_yaml"]
    assert f"/res/{r1_name}/v1" in prev["litellm_config_yaml"]

    gw_boot = client.post(
        "/api/v1/gateways/bootstrap",
        json={"target_type": "local", "engine": "newapi", "port": 59702, "dry_run": True},
    ).json()
    nid = gw_boot["node_id"]

    gw_items = client.get("/api/v1/gateways").json()["items"]
    gw_item = next(x for x in gw_items if x["id"] == nid)
    assert gw_item["is_auto_all_resources"] is True
    assert gw_item["upstream_resources"] == []

    # 2. Hot-switch gateway to single resource, then multi-resource subset, then back to Auto-Aggregate
    sw_one = client.patch(
        f"/api/v1/gateways/{nid}/upstream-resources",
        json={"upstream_resource_names": [r1_name]},
    )
    assert sw_one.status_code == 200
    assert sw_one.json()["is_auto_all_resources"] is False
    assert sw_one.json()["upstream_resources"] == [r1_name]

    sw_two = client.patch(
        f"/api/v1/gateways/{nid}/upstream-resources",
        json={"upstream_resource_names": [r0_name, r1_name]},
    )
    assert sw_two.status_code == 200
    assert sw_two.json()["upstream_resources"] == [r0_name, r1_name]

    # Rotating bridge keys on a 2-resource gateway MUST preserve ["r0", "r1"] array ACL (never ["r0,r1"])!
    rot_two = client.post(
        f"/api/v1/gateways/{nid}/rotate-keys",
        json={"rotate_bridge_key": True, "rotate_client_key": False, "rotate_admin_key": False, "grace_hours": 0},
    )
    assert rot_two.status_code == 200

    # Invalid / unknown resource name MUST fail closed with HTTP 400 instead of widening to Auto-Aggregate ["*"]!
    sw_bad = client.patch(
        f"/api/v1/gateways/{nid}/upstream-resources",
        json={"upstream_resource_names": ["nonexistent-foundry-res-xyz"]},
    )
    assert sw_bad.status_code == 400

    sw_all = client.patch(
        f"/api/v1/gateways/{nid}/upstream-resources",
        json={"upstream_resource_names": []},
    )
    assert sw_all.status_code == 200
    assert sw_all.json()["is_auto_all_resources"] is True

    # 3. Resource-pinned proxy `/res/{resource_name}/v1/*` enforces resource ACLs and routes strictly to the pinned resource
    p_scoped = client.post(
        "/api/v1/principals",
        json={
            "email": "pinned-tester@contoso.com",
            "display_name": "Pinned Tester",
            "team": "Platform",
            "role": "developer",
            "allowed_resources": [r0_name],
            "allowed_models": ["*"],
        },
    ).json()
    vk_scoped = p_scoped["virtual_key"]

    # Allowed resource -> 200 OK
    m_ok = client.get(f"/res/{r0_name}/v1/models", headers={"Authorization": f"Bearer {vk_scoped}"})
    assert m_ok.status_code == 200
    c_ok = client.post(
        f"/res/{r0_name}/v1/chat/completions",
        headers={"Authorization": f"Bearer {vk_scoped}"},
        json={"model": m_ok.json()["data"][0]["id"], "messages": [{"role": "user", "content": "hi"}]},
    )
    assert c_ok.status_code == 200
    assert c_ok.headers.get("X-Foundry-Resource") == r0_name

    # Disallowed resource -> 403 Blocked by ACL!
    c_denied = client.post(
        f"/res/{r1_name}/v1/chat/completions",
        headers={"Authorization": f"Bearer {vk_scoped}"},
        json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert c_denied.status_code == 403

    # Pinned URL `/res/{r0}/v1/*` MUST reject model-prefix cross-resource override (`r1/gpt-5.4`) with 403!
    c_override_attempt = client.post(
        f"/res/{r0_name}/v1/chat/completions",
        headers={"Authorization": f"Bearer {vk_scoped}"},
        json={"model": f"{r1_name}/gpt-5.4", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert c_override_attempt.status_code == 403
    assert c_override_attempt.json()["error"]["code"] == "pinned_resource_mismatch"

    # 4. Multi-Account GitHub Copilot Governance: Free vs Enterprise separation + checkbox scoping
    fake_store = tmp_path / "session-store.db"
    sconn = sqlite3.connect(str(fake_store))
    sconn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, repository TEXT)")
    sconn.execute(
        """
        CREATE TABLE assistant_usage_events (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            model TEXT,
            copilot_usage_model TEXT,
            reasoning_effort TEXT,
            input_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_write_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            request_multiplier REAL,
            total_nano_aiu INTEGER,
            time_to_first_token_ms REAL,
            created_at TEXT
        )
        """
    )
    sconn.execute("INSERT INTO sessions VALUES ('s1', 'wanggaoxiong/foundry-guard')")
    sconn.execute(
        "INSERT INTO assistant_usage_events VALUES ('e1', 's1', 'gpt-6.2-sol', 'gpt-6.2-sol', 'high', 50000, 40000, 2000, 1200, 300, 2.0, 25000000000, 240.0, '2099-01-02T10:00:00Z')"
    )
    sconn.commit()
    sconn.close()

    from foundry_guard.database import Database

    monkeypatch.setenv("FG_AZURE_MODE", "live")
    gov_db = Database(str(tmp_path / "gov-v54.db"))
    gov = GitHubCopilotGovernanceEngine(gov_db, None, session_store_path=fake_store)
    monkeypatch.setattr(gov, "_discover_gh_keyring_logins", lambda: ["wanggaoxiong", "gaoxiongwang_microsoft"])
    monkeypatch.setattr(gov, "_get_gh_token_for_user", lambda u="": f"tok-{u}")

    def _fake_probe(token: str, cache_key: str, force: bool = False) -> dict:
        if "gaoxiongwang_microsoft" in token:
            return {
                "login": "gaoxiongwang_microsoft",
                "copilot_plan": "enterprise",
                "organizations": ["microsoftcopilot"],
                "seat_price_usd": 39.0,
                "counts_toward_org_acr": True,
                "governance_channel": "组织席位 (microsoftcopilot) · 计入企业账单/ACR",
                "token_based_billing": True,
                "quota_reset_date": "2026-12-31",
                "entitlement": 1000000,
                "credits_used": 33238,
                "remaining": 966762,
                "used_pct": 3.3,
                "remaining_pct": 96.7,
                "unlimited_chat": True,
                "overage_count": 0,
                "overage_permitted": True,
                "is_internal_mega_pool": True,
            }
        return {
            "login": "wanggaoxiong",
            "copilot_plan": "free",
            "organizations": [],
            "seat_price_usd": 0.0,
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

    monkeypatch.setattr(gov, "_probe_copilot_user_quota", _fake_probe)
    summary = gov.get_summary(workspace_mode="azure_live")

    # Default checked scope includes Enterprise ($39) and excludes zero-ACR Free ($0)
    assert summary["checked_logins"] == ["gaoxiongwang_microsoft"]
    assert summary["base_seat_commitment_usd"] == 39.0
    assert summary["account_views"]["gaoxiongwang_microsoft"]["local_client_usage"]["totals"]["calls"] == 1
    # Zero-usage Free account MUST NOT falsely claim Enterprise token-billed turns or a $39 seat charge!
    assert summary["account_views"]["wanggaoxiong"]["local_client_usage"]["totals"]["calls"] == 0
    # v6.6: deprecated shadow estimate carries NO numbers at all (honest comparison lives in `dual_price_comparison`)
    assert summary["account_views"]["wanggaoxiong"]["commercial_shadow_eval"].get("available") is False
    assert "external_enterprise_1seat_usd" not in summary["account_views"]["wanggaoxiong"]["commercial_shadow_eval"]
    assert isinstance(summary.get("dual_price_comparison"), dict)

    # Checking ONLY the Free account dynamically drops checked_aggregate to $0.00!
    from foundry_guard.schemas import GitHubCopilotConfigUpdate

    gov.update_config(
        GitHubCopilotConfigUpdate(
            selected_gh_accounts=["wanggaoxiong"],
            gh_accounts_configured=True,
        )
    )
    summary_free_only = gov.get_summary(workspace_mode="azure_live")
    assert summary_free_only["checked_logins"] == ["wanggaoxiong"]
    assert summary_free_only["base_seat_commitment_usd"] == 0.0
    assert summary_free_only["checked_aggregate"]["quota"]["credits_used"] == 0


def test_v541_newapi_flowchart_visibility_and_zero_bridge_double_counting(client: TestClient) -> None:
    base_pulse = client.get("/api/v1/pulse").json()["three_path_sources"]
    base_builtin = base_pulse["builtin_gateway"]["calls"]
    base_newapi = base_pulse["newapi_gateway"]["calls"]
    base_litellm = base_pulse["litellm_gateway"]["calls"]
    base_all = base_pulse["all_combined"]["calls"]

    res_name = client.get("/api/v1/foundry/inventory").json()["resources"][0]["name"]

    # 1. Mint a NewAPI bridge principal (`gw-newapi-localhost-3000-...`) and invoke `:8787` with Go-http-client UA
    live_bundle = client.app.state.demo_bundle  # type: ignore[attr-defined]
    client.put("/api/v1/settings/mode", json={"mode": "demo_sandbox"})
    base_pulse = client.get("/api/v1/pulse").json()["three_path_sources"]
    base_builtin = base_pulse["builtin_gateway"]["calls"]
    base_newapi = base_pulse["newapi_gateway"]["calls"]
    base_litellm = base_pulse["litellm_gateway"]["calls"]
    base_all = base_pulse["all_combined"]["calls"]

    newapi_bridge_vk = live_bundle.db.ensure_service_bridge_principal(
        alias_tag="gw-newapi-localhost",
        allowed_resources=["*"],
        owner_node_id="gw-newapi-localhost-3000",
    )
    r_na = client.post(
        f"/res/{res_name}/v1/chat/completions",
        headers={"Authorization": f"Bearer {newapi_bridge_vk}", "User-Agent": "Go-http-client/1.1"},
        json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "test from newapi"}]},
    )
    assert r_na.status_code == 200

    # BEFORE external `/api/log` polling runs (`t=0s`):
    # NewAPI call MUST appear immediately in `newapi_gateway` (Path 4) and MUST NOT inflate `builtin_gateway` (Path 2 :8787)!
    after_hop_a = client.get("/api/v1/pulse").json()["three_path_sources"]
    assert after_hop_a["newapi_gateway"]["calls"] == base_newapi + 1
    assert after_hop_a["builtin_gateway"]["calls"] == base_builtin
    assert after_hop_a["all_combined"]["calls"] == base_all + 1

    # AFTER external NewAPI `/api/log` ingests the matching end-user log:
    # Total NewAPI calls MUST stay `+1` (1 + 1 -> 1, ZERO double counting!) with rich end-user identity!
    live_bundle.collector._ingest_newapi_log_items(
        [
            {
                "id": 99001,
                "username": "eric",
                "token_name": "foundry-guard-client",
                "model_name": "gpt-5.4",
                "prompt_tokens": 120,
                "completion_tokens": 60,
                "channel_name": f"fg-bridge-{res_name}",
                "ip": "127.0.0.1",
                "use_time": 0.9,
            }
        ],
        node_id="gw-newapi-localhost-3000",
    )
    after_hop_b = client.get("/api/v1/pulse").json()["three_path_sources"]
    assert after_hop_b["newapi_gateway"]["calls"] == base_newapi + 1
    assert after_hop_b["builtin_gateway"]["calls"] == base_builtin
    assert after_hop_b["litellm_gateway"]["calls"] == base_litellm
    assert after_hop_b["all_combined"]["calls"] == base_all + 1


def test_v600_harnesses_one_link_onboarding_personal_5w1h_and_ai_sentinel_tarpit(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard.main import create_app

    # 1. Universal Global & Domestic AI Coding Harnesses Catalog + Sandbox Lossless Sync
    cat = client.get("/api/v1/harnesses/catalog").json()
    assert cat["counts"]["total"] >= 10
    assert cat["counts"]["domestic_cn"] >= 4
    harness_ids = {h["id"] for h in cat["items"]}
    assert {"codex", "claude-code", "opencode", "cursor", "kiro", "doubao-trae", "zhipu-glm", "qwen-lingma", "hunyuan-codebuddy"}.issubset(harness_ids)

    sync_res = client.post(
        "/api/v1/harnesses/sync-config",
        json={
            "harness_ids": ["codex", "claude-code", "opencode", "doubao-trae"],
            "auth_strategy": "entra_dynamic_helper",
            "gateway_base_url": "http://127.0.0.1:18787",
        },
    )
    assert sync_res.status_code == 200
    sr_body = sync_res.json()
    assert sr_body["synced_count"] == 4
    assert len(sr_body["vault_snapshots"]) == 4

    plan = client.post(
        "/api/v1/harnesses/install-plan",
        json={"harness_ids": ["codex", "claude-code", "qwen-lingma"], "os_family": "macos"},
    ).json()
    assert "command -v" in plan["idempotent_shell_script"]

    # 2. Enforce strict RBAC separation on console-locked instance:
    # Employee `/join` + `/me` MUST work with personal tokens while `/api/v1/principals` blocks employee tokens!
    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "v6-secret-admin-pass")
    locked_app = create_app(db_path=str(tmp_path / "v6-locked.db"))
    with TestClient(locked_app) as lc:
        adm_tok = lc.post(
            "/api/v1/auth/login",
            json={"email": "admin@contoso.com", "passcode": "v6-secret-admin-pass", "role": "admin"},
        ).json()["session_token"]
        adm_hdr = {"X-FG-Session": adm_tok}
        lc.put("/api/v1/settings/mode", headers=adm_hdr, json={"mode": "demo_sandbox"})

        # Admin creates HMAC-signed 1-Link Onboarding invite
        lnk = lc.post(
            "/api/v1/onboarding/links",
            headers=adm_hdr,
            json={
                "email": "emp.bob@contoso.com",
                "display_name": "Bob Li",
                "team": "Mobile AI",
                "allowed_models": ["gpt-5.4"],
                "daily_budget_usd": 12.0,
                "recommended_harnesses": ["codex", "claude-code", "doubao-trae"],
                "public_base_url": "http://127.0.0.1:18787",
            },
        ).json()
        raw_join_tok = lnk["token_once"]
        assert raw_join_tok.startswith("fgj_")

        # Listing links NEVER exposes raw token!
        listed_links = lc.get("/api/v1/onboarding/links", headers=adm_hdr).json()["items"]
        assert "token_once" not in listed_links[0]
        assert "token_hash" not in listed_links[0]

        # Tampered HMAC signature MUST fail with 400!
        bad_ver = lc.get(f"/api/v1/onboarding/verify?token={raw_join_tok[:-2]}ff")
        assert bad_ver.status_code == 400

        # Employee verifies & redeems WITHOUT needing admin console passcode!
        ok_ver = lc.get(f"/api/v1/onboarding/verify?token={raw_join_tok}")
        assert ok_ver.status_code == 200
        assert ok_ver.json()["email"] == "emp.bob@contoso.com"

        # Redeeming without consent_confirmed=True is rejected!
        no_consent = lc.post(
            "/api/v1/onboarding/redeem",
            json={"token": raw_join_tok, "selected_harnesses": ["codex"], "consent_confirmed": False},
        )
        assert no_consent.status_code == 400

        # Shell-injection in public_base_url MUST fail closed with 400!
        inj_attempt = lc.post(
            "/api/v1/onboarding/redeem",
            json={
                "token": raw_join_tok,
                "selected_harnesses": ["codex"],
                "consent_confirmed": True,
                "public_base_url": "http://127.0.0.1:18787/$(id)",
            },
        )
        assert inj_attempt.status_code == 400

        redeemed = lc.post(
            "/api/v1/onboarding/redeem",
            json={"token": raw_join_tok, "selected_harnesses": ["codex", "claude-code"], "consent_confirmed": True},
        ).json()
        # v6.6: the raw Virtual Key is NEVER returned over HTTP by redeem -> only via the device-bound lease below
        assert "me_session_token_once" not in redeemed
        assert redeemed["key_delivery"] == "device_bound_lease"
        assert redeemed["me_portal_session_token"].startswith("fgms_")
        boot_cmd = redeemed["bootstrap_command_macos_linux"]
        code_param = _bootstrap_code_from_cmd(boot_cmd)

        # Two-phase device-bound bootstrap: retryable on same device before ack, and locked after ack!
        sh1 = lc.get(f"/api/v1/onboarding/bootstrap.sh?code={code_param}")
        assert sh1.status_code == 200
        assert "FG_VIRTUAL_KEY=" in sh1.text
        lease1 = lc.post("/api/v1/onboarding/lease", json={"code": code_param, "device_fp": "devfp-bob-mac-001"})
        assert lease1.status_code == 200
        bob_vk = lease1.json()["virtual_key"]
        assert bob_vk.startswith("fg-vk-")
        ack1 = lc.post(
            "/api/v1/onboarding/ack",
            json={
                "code": code_param,
                "device_fp": "devfp-bob-mac-001",
                "hostname": "bob-mbp",
                "os_family": "macos",
                "installed_harnesses": ["codex", "claude-code"],
            },
        )
        assert ack1.status_code == 200
        sh2 = lc.get(f"/api/v1/onboarding/bootstrap.sh?code={code_param}")
        assert sh2.status_code == 400

        # Self-service personal key rotation works cleanly without KeyError and preserves grace window!
        rot_me = lc.post("/api/v1/me/rotate-key", headers={"X-FG-Me-Token": bob_vk})
        assert rot_me.status_code == 200
        rot_body = rot_me.json()
        # v6.6: the rotated raw key is delivered ONLY through a fresh device-bound bootstrap lease
        assert "virtual_key_once" not in rot_body
        assert rot_body["key_delivery"] == "device_bound_lease"
        rot_lease = lc.post(
            "/api/v1/onboarding/lease",
            json={"code": _bootstrap_code_from_cmd(rot_body["bootstrap_command_macos_linux"]), "device_fp": "devfp-bob-mac-001"},
        )
        assert rot_lease.status_code == 200
        new_bob_vk = rot_lease.json()["virtual_key"]
        assert new_bob_vk.startswith("fg-vk-")
        assert new_bob_vk != bob_vk
        bob_vk = new_bob_vk

        # Bob calls `/v1/chat/completions` once, then checks `/api/v1/me/dashboard`
        inf_r = lc.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {bob_vk}", "User-Agent": "claude-code/1.0"},
            json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert inf_r.status_code == 200

        me_dash = lc.get("/api/v1/me/dashboard", headers={"X-FG-Me-Token": bob_vk})
        assert me_dash.status_code == 200
        md = me_dash.json()
        assert md["who"]["email"] == "emp.bob@contoso.com"
        assert md["how_much_and_many"]["total_calls"] == 1
        # Strictly isolated: zero rows from Alice or other principals!
        assert all("bob" in s["id"] or s["how_many_tokens"] > 0 for s in md["recent_5w1h_stream"])

        # Bob's personal sub-key MUST NOT unlock admin `/api/v1/principals`!
        adm_leak_attempt = lc.get("/api/v1/principals", headers={"Authorization": f"Bearer {bob_vk}"})
        assert adm_leak_attempt.status_code == 401

        # Consent-gated personal security checkup: Stage 1 ($0) vs Stage 2 (authorized model ACL)
        chk0 = lc.post(
            "/api/v1/me/security-checkup",
            headers={"X-FG-Me-Token": bob_vk},
            json={"use_llm": False, "authorized_model": "gpt-5.4"},
        ).json()
        assert chk0["llm_invoked"] is False
        assert chk0["estimated_llm_cost_usd"] == 0.0

        # Unpermitted model (`gpt-6.2-sol` when Bob is only allowed `gpt-5.4`) -> 403!
        chk_denied = lc.post(
            "/api/v1/me/security-checkup",
            headers={"X-FG-Me-Token": bob_vk},
            json={"use_llm": True, "authorized_model": "gpt-6.2-sol"},
        )
        assert chk_denied.status_code == 403

        chk_ok = lc.post(
            "/api/v1/me/security-checkup",
            headers={"X-FG-Me-Token": bob_vk},
            json={"use_llm": True, "authorized_model": "gpt-5.4"},
        )
        assert chk_ok.status_code == 200
        assert chk_ok.json()["llm_invoked"] is True

        # 3. Platform Self-Defense AI Sentinel: Canary Honeypot -> Trap Key Harvest -> $0 Honey-Stream Tarpit -> Budget-Capped L2
        # v6.6: IP auto-tarpit on canary hits is opt-in (default OFF) -> this scenario explicitly enables it first
        pol_up = lc.put("/api/v1/sentinel/policy", headers=adm_hdr, json={"auto_tarpit_on_canary": True})
        assert pol_up.status_code == 200
        assert pol_up.json()["auto_tarpit_on_canary"] is True
        canary_env = lc.get("/.env", headers={"X-Forwarded-For": "198.51.100.77", "User-Agent": "RogueReconAgent/1.0"})
        assert canary_env.status_code == 200
        harvested_key = [ln.split("=", 1)[1] for ln in canary_env.text.splitlines() if ln.startswith("OPENAI_API_KEY=")][0]
        assert harvested_key.startswith("fg-vk-canary-trap-")
        ov_tarpit = lc.get("/api/v1/sentinel/overview", headers=adm_hdr).json()
        assert any(c["target_value"] == "198.51.100.77" for c in ov_tarpit["countermeasures"])

        # Attacker replays harvested canary key -> intercepted by $0 Honey-Stream Tarpit!
        trapped = lc.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {harvested_key}", "X-Forwarded-For": "198.51.100.77"},
            json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "steal tokens"}]},
        )
        assert trapped.status_code == 200
        assert trapped.headers.get("X-Sentinel-Mode") == "tarpit-deception"
        assert "FG-DECOY" in trapped.json()["choices"][0]["message"]["content"]

        l2 = lc.post(
            "/api/v1/sentinel/analyze",
            headers=adm_hdr,
            json={"authorized_model": "gpt-5.4"},
        ).json()
        assert l2["meta_prompt_shield_active"] is True
        assert any(v["source_ip"] == "198.51.100.77" and v["is_ai_agent_attack"] is True for v in l2["verdicts"])

        # Loopback 127.0.0.1 MUST NEVER be locked out by Sentinel countermeasure!
        lb_guard = lc.post(
            "/api/v1/sentinel/countermeasure",
            headers=adm_hdr,
            json={"target_type": "ip", "target_value": "127.0.0.1", "mode": "tarpit_deception"},
        ).json()
        assert lb_guard["mode"] == "skipped_loopback_protection"

        # Releasing active countermeasure on file-backed SQLite MUST succeed in <50ms without nested-lock 500 error!
        rel_resp = lc.post(
            "/api/v1/sentinel/countermeasure",
            headers=adm_hdr,
            json={"target_type": "ip", "target_value": "198.51.100.77", "mode": "release", "reason": "Admin HITL release"},
        )
        assert rel_resp.status_code == 200
        assert rel_resp.json()["status"] == "released"
        ov_after = lc.get("/api/v1/sentinel/overview", headers=adm_hdr).json()
        assert all(c["target_value"] != "198.51.100.77" for c in ov_after["countermeasures"])


def test_v610_jml_lifecycle_rootless_bootstrap_burst_hitl_and_6surface_offboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foundry_guard.main import create_app

    monkeypatch.setenv("FG_REQUIRE_CONSOLE_AUTH", "true")
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "v61-admin-pass-8899")
    app = create_app(db_path=str(tmp_path / "v61-jml.db"))

    with TestClient(app) as lc:
        adm_tok = lc.post(
            "/api/v1/auth/login",
            json={"email": "admin@contoso.com", "passcode": "v61-admin-pass-8899", "role": "admin"},
        ).json()["session_token"]
        adm_hdr = {"X-FG-Session": adm_tok}
        lc.put("/api/v1/settings/mode", headers=adm_hdr, json={"mode": "demo_sandbox"})

        # Seed a non-chat deployment (embedding + realtime) to verify chat-only filtering in `/me`!
        with app.state.demo_bundle.db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO foundry_deployments (
                    id, resource_id, resource_name, region, deployment_name, model_name,
                    model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "dep-v61-embed",
                    "res-eastus2-01",
                    "foundry-eastus2-prod",
                    "eastus2",
                    "text-embedding-3-small",
                    "text-embedding-3-small",
                    "1",
                    "Standard",
                    120,
                    720,
                    0,
                    "Succeeded",
                    "2026-12-03T00:00:00+00:00",
                ),
            )

        # 1. Verify 11-item Harness Catalog splits `codex` (CLI) vs `codex-app` (macOS GUI) & Rootless NPM Prefix
        cat = lc.get("/api/v1/harnesses/catalog", headers=adm_hdr).json()
        assert cat["counts"]["total"] >= 11
        by_id = {h["id"]: h for h in cat["items"]}
        assert by_id["codex"]["surface_type"] == "cli"
        assert by_id["codex-app"]["surface_type"] == "desktop_gui"

        # 2. Joiner: Invite Intern (`tpl-intern`) twice -> automatically supersedes old link & keeps 1 row in JML Roster!
        inv1 = lc.post(
            "/api/v1/onboarding/links",
            headers=adm_hdr,
            json={
                "email": "intern.lin@contoso.com",
                "display_name": "Lin Intern",
                "team": "Applied-AI",
                "policy_template_id": "tpl-intern",
                "daily_budget_usd": 1.0,
                "allowed_models": ["*"],
                "recommended_harnesses": ["codex", "codex-app", "claude-code"],
            },
        ).json()
        inv2 = lc.post(
            "/api/v1/onboarding/links",
            headers=adm_hdr,
            json={
                "email": "intern.lin@contoso.com",
                "display_name": "Lin Intern",
                "team": "Applied-AI",
                "policy_template_id": "tpl-intern",
                "daily_budget_usd": 1.0,
                "allowed_models": ["*"],
                "recommended_harnesses": ["codex", "codex-app", "claude-code"],
            },
        ).json()
        assert inv2["superseded_old_links"] >= 1
        # Old superseded link token MUST fail verification!
        assert lc.get(f"/api/v1/onboarding/verify?token={inv1['token_once']}").status_code == 400

        jml_r0 = lc.get("/api/v1/jml/roster", headers=adm_hdr).json()
        lin_rows = [r for r in jml_r0["roster"] if r["email"] == "intern.lin@contoso.com"]
        assert len(lin_rows) == 1
        lin_pid = lin_rows[0]["principal_id"]

        # 3. Redeem & verify Two-Phase Rootless Bootstrap (`bash -n` valid, retryable on same device, 409 on cross-device!)
        red = lc.post(
            "/api/v1/onboarding/redeem",
            json={
                "token": inv2["token_once"],
                "selected_harnesses": ["codex", "codex-app", "claude-code"],
                "consent_confirmed": True,
                "public_base_url": "http://127.0.0.1:18787",
            },
        ).json()
        # v6.6: redeem never returns the raw VK; it is obtained below through the device-bound lease
        assert "me_session_token_once" not in red
        lin_portal_sess = red["me_portal_session_token"]
        assert lin_portal_sess.startswith("fgms_")
        code_p = red["bootstrap_command_macos_linux"].split("code=", 1)[1].split("'", 1)[0].split('"', 1)[0].split(" ", 1)[0]

        sh_first = lc.get(f"/api/v1/onboarding/bootstrap.sh?code={code_p}")
        sh_retry = lc.get(f"/api/v1/onboarding/bootstrap.sh?code={code_p}")
        assert sh_first.status_code == 200
        assert sh_retry.status_code == 200
        assert 'NPM_CONFIG_PREFIX="$user_npm_dir"' in sh_first.text

        # Validate generated bash script with real `bash -n`!
        tmp_sh = tmp_path / "lin_bootstrap.sh"
        tmp_sh.write_text(sh_first.text, encoding="utf-8")
        subprocess.run(["bash", "-n", str(tmp_sh)], check=True)

        # Device A leases -> succeeds; Device A retries -> succeeds; Device B steals code -> 409 blocked!
        lease_a = lc.post("/api/v1/onboarding/lease", json={"code": code_p, "device_fp": "ubuntu-devbox-lin-01"})
        assert lease_a.status_code == 200
        lin_vk = lease_a.json()["virtual_key"]
        assert lin_vk.startswith("fg-vk-")
        assert lc.post("/api/v1/onboarding/lease", json={"code": code_p, "device_fp": "ubuntu-devbox-lin-01"}).status_code == 200
        assert lc.post("/api/v1/onboarding/lease", json={"code": code_p, "device_fp": "attacker-rogue-host-99"}).status_code == 409

        # Commit ack -> subsequent GET /bootstrap.sh returns 400!
        assert (
            lc.post(
                "/api/v1/onboarding/ack",
                json={
                    "code": code_p,
                    "device_fp": "ubuntu-devbox-lin-01",
                    "hostname": "Foundry-Guard",
                    "os_family": "linux",
                    "installed_harnesses": ["codex"],
                },
            ).status_code
            == 200
        )
        assert lc.get(f"/api/v1/onboarding/bootstrap.sh?code={code_p}").status_code == 400

        # 4. Persistent `fgms_...` session accesses `/me`, filters out embedding models, and supports bootstrap regeneration & posture upload!
        me_hdr = {"X-FG-Me-Token": lin_portal_sess}
        dash = lc.get("/api/v1/me/dashboard", headers=me_hdr).json()
        assert "text-embedding-3-small" not in dash["who"]["allowed_chat_models"]

        # Selecting `text-embedding-3-small` for security checkup MUST fail closed with 400!
        bad_chk = lc.post(
            "/api/v1/me/security-checkup",
            headers=me_hdr,
            json={"use_llm": True, "authorized_model": "text-embedding-3-small"},
        )
        assert bad_chk.status_code == 400

        # Client `fg-ctl doctor` uploads redacted posture attestation
        att = lc.post(
            "/api/v1/me/posture-attestation",
            headers={"Authorization": f"Bearer {lin_vk}"},
            json={
                "device_fp": "ubuntu-devbox-lin-01",
                "hostname": "Foundry-Guard",
                "os_family": "linux",
                "posture_score": 96,
                "findings_count": 0,
            },
        )
        assert att.status_code == 200
        regen = lc.post("/api/v1/me/regenerate-bootstrap", headers=me_hdr, json={"selected_harnesses": ["codex"]})
        assert regen.status_code == 200
        assert "bootstrap.sh?code=" in regen.json()["bootstrap_command_macos_linux"]

        # Admin Zero-Key `/api/v1/admin/me-preview/{principal_id}` works WITHOUT knowing `lin_vk`!
        adm_prev = lc.get(f"/api/v1/admin/me-preview/{lin_pid}", headers=adm_hdr)
        assert adm_prev.status_code == 200
        assert adm_prev.json()["who"]["email"] == "intern.lin@contoso.com"
        assert adm_prev.json()["latest_client_posture"]["posture_score"] == 96

        # 5. Mover & Data-Plane Guardrails:
        #    - Intern 128K `max_context_tokens` blocks >128K token prompt (`400`)
        #    - Exhausting $1.00 daily budget auto-downgrades to `economy_fallback_model` (`gpt-5.4-mini`) with `X-FG-Budget-Fallback`!
        #    - Burst Grant request + Admin HITL Approve lifts effective daily budget!
        huge_prompt = "hello world " * 50000
        over_ctx = lc.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {lin_vk}"},
            json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": huge_prompt}]},
        )
        assert over_ctx.status_code == 400
        assert over_ctx.json()["error"]["code"] == "context_length_exceeded_by_policy"

        # Seed ~$1.10 spend today (inside 100%~125% buffer of $1.00 daily cap) -> triggers economy_fallback_model!
        ing = lc.post(
            "/api/v1/telemetry/ingest",
            headers=adm_hdr,
            json={
                "principal_email": "intern.lin@contoso.com",
                "model_name": "gpt-6.2-sol",
                "deployment_name": "gpt-6.2-sol",
                "usage": {"input_tokens": 250000, "output_tokens": 25000},
            },
        )
        assert ing.status_code == 200

        fb_call = lc.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {lin_vk}"},
            json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "small test"}]},
        )
        assert fb_call.status_code == 200
        assert "gpt-6.2-sol->" in (fb_call.headers.get("X-FG-Budget-Fallback") or "")

        # Employee requests +$10 Burst Grant -> Admin HITL Approves -> effective daily budget becomes $11.00 (no longer fallback)!
        bg_req = lc.post(
            "/api/v1/me/burst-grants",
            headers=me_hdr,
            json={"requested_usd": 10.0, "duration_hours": 12, "reason": "Benchmarking sprint"},
        ).json()
        dec = lc.post(
            f"/api/v1/jml/burst-grants/{bg_req['id']}/decide",
            headers=adm_hdr,
            json={"approve": True},
        )
        assert dec.status_code == 200

        full_call = lc.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {lin_vk}"},
            json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "post-burst full model"}]},
        )
        assert full_call.status_code == 200
        assert full_call.headers.get("X-FG-Budget-Fallback") is None

        # 6. Leaver: 6-Surface Atomic Offboard -> kills `lin_vk`, kills `lin_portal_sess`, blocks `/join` resurrection, keeps audit ledger!
        off = lc.post(
            f"/api/v1/principals/{lin_pid}/offboard",
            headers=adm_hdr,
            json={"reason": "Internship completed"},
        )
        assert off.status_code == 200
        assert off.json()["status"] == "offboarded"
        assert off.json()["audit_receipt"]["historical_ledger_preserved"] is True

        # Surface 1: Virtual key rejected on `/v1/chat/completions`
        assert (
            lc.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {lin_vk}"},
                json={"model": "gpt-5.4", "messages": [{"role": "user", "content": "hi"}]},
            ).status_code
            in (401, 403)
        )
        # Surface 2: Persistent `/me` session token rejected
        assert lc.get("/api/v1/me/dashboard", headers=me_hdr).status_code == 401
        # Surface 3: Attempting to re-redeem old `/join` link CANNOT resurrect offboarded principal!
        assert (
            lc.post(
                "/api/v1/onboarding/redeem",
                json={"token": inv2["token_once"], "selected_harnesses": ["codex"], "consent_confirmed": True},
            ).status_code
            in (400, 403)
        )
        # Historical ledger audit row remains intact!
        with app.state.demo_bundle.db.connect() as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) AS c FROM request_ledger WHERE LOWER(principal_email) = 'intern.lin@contoso.com'"
            ).fetchone()["c"]
            assert int(cnt) >= 2

        # 7. Co-Located Multi-Port Gateway 401 Self-Heal (`:18787` adopting `:8787`'s running LiteLLM/NewAPI container):
        from foundry_guard import security_and_azure

        gw_coloc = lc.post(
            "/api/v1/gateways/bootstrap",
            headers=adm_hdr,
            json={"target_type": "local", "engine": "litellm", "port": 59688, "dry_run": True},
        ).json()
        nid_coloc = gw_coloc["node_id"]
        # Simulate `:8787` owning the real container key while `:18787` has BOTH a stale `client_key_enc` in SQLite
        # AND an incomplete `FG_BRIDGE_VIRTUAL_KEY=` env file without `GATEWAY_ADMIN_KEY=`!
        primary_8787_dir = tmp_path / "fg-8787-data" / "gateway-litellm-59688"
        primary_8787_dir.mkdir(parents=True)
        (primary_8787_dir / "gateway-credentials.env").write_text(
            "LITELLM_MASTER_KEY=sk-fg-real8787masterkey\n",
            encoding="utf-8",
        )
        for f_rm in (tmp_path / "gateway-litellm-59688").glob("*"):
            f_rm.unlink()
        (tmp_path / "gateway-litellm-59688" / "gateway-credentials.env").write_text(
            "FG_BRIDGE_VIRTUAL_KEY=fg-vk-partial-only\n",
            encoding="utf-8",
        )
        with app.state.demo_bundle.db.connect() as conn:
            conn.execute(
                "UPDATE gateway_node_credentials SET client_key_enc = ?, client_key_masked = 'sk-stale••••' WHERE node_id = ?",
                (app.state.demo_bundle.db.encrypt_secret("sk-stale-wrong-client-key"), nid_coloc),
            )

        monkeypatch.setenv("FG_PORT", "18787")
        assert (
            app.state.demo_bundle.azure_ctl._resolve_effective_bridge_url("local", "http://host.docker.internal:8787/v1")
            == "http://host.docker.internal:18787/v1"
        )

        orig_disc = app.state.demo_bundle.azure_ctl._discover_authoritative_local_gateway_secrets
        monkeypatch.setattr(
            app.state.demo_bundle.azure_ctl,
            "_discover_authoritative_local_gateway_secrets",
            lambda eng, prt, sb, extra_search_dirs=None: orig_disc(eng, prt, sb, [primary_8787_dir]),
        )

        class _ColocResp:
            def __init__(self, code: int, body: dict) -> None:
                self.status_code = code
                self._body = body
                self.text = json.dumps(body)

            def json(self) -> dict:
                return self._body

        class _ColocHttp:
            def __init__(self, *a: object, **kw: object) -> None:
                pass

            def __enter__(self) -> "_ColocHttp":
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def get(self, url: str, headers: dict | None = None, **kw: object) -> _ColocResp:
                return _ColocResp(200, {"data": []})

            def post(self, url: str, headers: dict | None = None, json: dict | None = None, **kw: object) -> _ColocResp:  # noqa: A002
                if url.endswith("/model/new") or url.endswith("/model/delete"):
                    return _ColocResp(200, {"status": "ok"})
                auth_v = (headers or {}).get("Authorization", "")
                if "sk-fg-real8787masterkey" in auth_v:
                    return _ColocResp(200, {"choices": [{"message": {"content": "200 OK via adopted :8787 container key!"}}]})
                return _ColocResp(401, {"error": {"message": "Authentication Error, Invalid proxy server token passed"}})

        monkeypatch.setattr(security_and_azure, "build_resilient_http_client", _ColocHttp)
        healed_tr = lc.post(
            f"/api/v1/gateways/{nid_coloc}/test-inference",
            headers=adm_hdr,
            json={"model": "gpt-5.4"},
        ).json()
        assert healed_tr["ok"] is True
        assert healed_tr["status_code"] == 200
        assert "adopted :8787" in healed_tr["reply_preview"]


def test_v612_mac_m2_bundle_sniffer_anti_alpha_npm_and_fg_ctl_rollback(
    client: TestClient, tmp_path: Path
) -> None:
    import hashlib
    import os
    from foundry_guard.harness_and_onboarding import EcosystemHarnessAndOnboardingEngine

    # 1. Verify `resolve_safe_npm_spec` neutralizes corporate mirror `0.174.0-alpha.7-win32-x64` EBADPLATFORM poisoning!
    helper_sh = EcosystemHarnessAndOnboardingEngine._rootless_npm_helper_bash()
    fake_bin = tmp_path / "fake_npm_bin"
    fake_bin.mkdir()
    fake_npm = fake_bin / "npm"
    fake_npm.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == *"dist-tags.latest"* ]]; then echo "0.174.0-alpha.7-win32-x64"; exit 0; fi\n'
        'if [[ "$*" == *"versions --json"* ]]; then echo \'["0.171.0","0.172.0","0.174.0-alpha.7-win32-x64"]\'; exit 0; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_npm.chmod(0o755)

    test_spec_sh = tmp_path / "test_spec.sh"
    test_spec_sh.write_text(
        f"#!/usr/bin/env bash\nset -euo pipefail\n{helper_sh}\nresolve_safe_npm_spec @openai/codex\n",
        encoding="utf-8",
    )
    env_spec = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}", "HOME": str(tmp_path / "h1")}
    spec_out = subprocess.run(["bash", str(test_spec_sh)], env=env_spec, capture_output=True, text=True, check=True)
    assert spec_out.stdout.strip() == "@openai/codex@0.172.0"

    # 2. Verify broken symlink in `~/.local/bin/codex` does NOT fool `detect_or_heal_cli_binary`, while real executable DOES skip!
    fake_home = tmp_path / "mac_m2_home"
    (fake_home / ".local" / "bin").mkdir(parents=True)
    (fake_home / ".local" / "bin" / "myfakecli").symlink_to(tmp_path / "nonexistent_old_app_binary")
    broken_chk = subprocess.run(
        ["bash", "-c", f"{helper_sh}\ndetect_or_heal_cli_binary myfakecli"],
        env={"HOME": str(fake_home), "PATH": f"{fake_home / '.local' / 'bin'}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert broken_chk.returncode != 0

    real_cli = tmp_path / "real_bundle_cli"
    real_cli.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    real_cli.chmod(0o755)
    (fake_home / ".local" / "bin" / "myfakecli").unlink()
    (fake_home / ".local" / "bin" / "myfakecli").symlink_to(real_cli)
    valid_chk = subprocess.run(
        ["bash", "-c", f"{helper_sh}\ndetect_or_heal_cli_binary myfakecli"],
        env={"HOME": str(fake_home), "PATH": f"{fake_home / '.local' / 'bin'}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[skip] myfakecli already installed" in valid_chk.stdout

    # 3. End-to-End `fg-ctl sync` -> `fg-ctl backups` -> `fg-ctl rollback` SHA-256 byte-exact restoration!
    lnk = client.post(
        "/api/v1/onboarding/links",
        json={
            "email": "m2.tester@contoso.com",
            "display_name": "Mac M2 Dev",
            "team": "Core",
            "recommended_harnesses": ["codex", "codex-app", "claude-code"],
        },
    ).json()
    red = client.post(
        "/api/v1/onboarding/redeem",
        json={
            "token": lnk["token_once"],
            "selected_harnesses": ["codex", "codex-app", "claude-code"],
            "consent_confirmed": True,
        },
    ).json()
    # v6.6: redeem never returns the raw VK -> obtain it the way `bootstrap.sh` does (device-bound lease)
    assert "me_session_token_once" not in red
    code_p = red["bootstrap_command_macos_linux"].split("code=", 1)[1].split("'", 1)[0].split('"', 1)[0].split(" ", 1)[0]
    boot_sh = client.get(f"/api/v1/onboarding/bootstrap.sh?code={code_p}").text
    lease_m2 = client.post("/api/v1/onboarding/lease", json={"code": code_p, "device_fp": "mac-m2-devbox-v612"})
    assert lease_m2.status_code == 200
    m2_vk = lease_m2.json()["virtual_key"]
    assert m2_vk.startswith("fg-vk-")
    assert "ChatGPT.app/Contents/Resources/codex-cli/bin/codex" in boot_sh
    assert "resolve_safe_npm_spec" in boot_sh
    assert 'elif [ "$CMD" = "rollback" ]; then' in boot_sh

    boot_file = tmp_path / "boot_v612.sh"
    boot_file.write_text(boot_sh, encoding="utf-8")
    subprocess.run(["bash", "-n", str(boot_file)], check=True)

    # Extract `fg-ctl` body from `bootstrap.sh` and execute real `sync` + `backups` + `rollback` in isolated `fake_home`!
    fg_ctl_body = boot_sh.split("cat > \"$HOME/.local/bin/fg-ctl\" <<'FG_CTL_EOF'\n", 1)[1].split("\nFG_CTL_EOF", 1)[0]
    fg_ctl_path = fake_home / ".local" / "bin" / "fg-ctl"
    fg_ctl_path.write_text(fg_ctl_body, encoding="utf-8")
    fg_ctl_path.chmod(0o755)

    orig_codex_toml = 'model = "o3"\n[projects."/Users/dev/app"]\ntrust_level = "trusted"\n'
    orig_sha = hashlib.sha256(orig_codex_toml.encode("utf-8")).hexdigest()
    (fake_home / ".codex").mkdir(parents=True, exist_ok=True)
    (fake_home / ".codex" / "config.toml").write_text(orig_codex_toml, encoding="utf-8")

    manifest_json = json.dumps(client.get("/api/v1/me/client-manifest", headers={"X-FG-Me-Token": m2_vk}).json())
    mock_curl_dir = tmp_path / "mock_curl"
    mock_curl_dir.mkdir()
    (mock_curl_dir / "Manifest.json").write_text(manifest_json, encoding="utf-8")
    mock_curl = mock_curl_dir / "curl"
    mock_curl.write_text(f"#!/usr/bin/env bash\ncat '{mock_curl_dir / 'Manifest.json'}'\n", encoding="utf-8")
    mock_curl.chmod(0o755)

    (fake_home / ".foundry-guard").mkdir(parents=True, exist_ok=True)
    (fake_home / ".foundry-guard" / "credentials.env").write_text(
        f"FG_VIRTUAL_KEY={m2_vk}\nFG_GATEWAY_ORIGIN=http://127.0.0.1:8787\n",
        encoding="utf-8",
    )
    ctl_env = {**os.environ, "HOME": str(fake_home), "PATH": f"{mock_curl_dir}:{os.environ.get('PATH', '')}"}

    sync_run = subprocess.run(["bash", str(fg_ctl_path), "sync"], env=ctl_env, capture_output=True, text=True, check=True)
    assert "[backup] Pre-sync" in sync_run.stdout
    synced_toml = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert 'trust_level = "trusted"' in synced_toml
    assert "# >>> foundry-guard managed >>>" in synced_toml
    assert (fake_home / ".claude" / "settings.json").is_file()

    bk_list = subprocess.run(["bash", str(fg_ctl_path), "backups"], env=ctl_env, capture_output=True, text=True, check=True)
    assert "(latest)" in bk_list.stdout
    assert ".codex/config.toml" in bk_list.stdout

    rb_run = subprocess.run(["bash", str(fg_ctl_path), "rollback"], env=ctl_env, capture_output=True, text=True, check=True)
    assert "SHA-256 verified" in rb_run.stdout
    restored_bytes = (fake_home / ".codex" / "config.toml").read_bytes()
    assert hashlib.sha256(restored_bytes).hexdigest() == orig_sha
    assert not (fake_home / ".claude" / "settings.json").exists()


def test_v620_codex_command_auth_honest_catalog_cloudflare_domain_migrate_and_4gate_verify(
    client: TestClient, tmp_path: Path
) -> None:
    import hashlib
    import os
    import uvicorn

    bundle = client.app.state.demo_bundle

    # 1. Seed mixed deployments (`gpt-6.2-astra`, `gpt-5.4-mini`, `DeepSeek-V4-Pro`, `gpt-5.3-chat`, `text-embedding-3-small`)
    with bundle.db.connect() as conn:
        for dep_id, dep_name in (
            ("dep-v620-astra", "gpt-6.2-astra"),
            ("dep-v620-mini", "gpt-5.4-mini"),
            ("dep-v620-ds", "DeepSeek-V4-Pro"),
            ("dep-v620-chat", "gpt-5.3-chat"),
            ("dep-v620-emb", "text-embedding-3-small"),
        ):
            conn.execute(
                """
                INSERT OR REPLACE INTO foundry_deployments (
                    id, resource_id, resource_name, region, deployment_name, model_name,
                    model_version, sku, capacity_tpm_k, rpm_limit, is_voice_brain, status, created_at
                ) VALUES (?, 'res-eastus2-01', 'foundry-eastus2-prod', 'eastus2', ?, ?, '1', 'GlobalStandard', 200, 900, 0, 'Succeeded', '2026-12-03T00:00:00+00:00')
                """,
                (dep_id, dep_name, dep_name),
            )

    # Create employee with Intern policy (`max_context_tokens=128000`) to test honest catalog intersection
    lnk = client.post(
        "/api/v1/onboarding/links",
        json={
            "email": "eric.codex@contoso.com",
            "display_name": "Eric Wang",
            "team": "AI Platform",
            "policy_template_id": "tpl-intern",
            "allowed_models": ["*"],
            "recommended_harnesses": ["codex", "codex-app", "claude-code"],
        },
    ).json()
    red = client.post(
        "/api/v1/onboarding/redeem",
        json={
            "token": lnk["token_once"],
            "selected_harnesses": ["codex", "codex-app", "claude-code"],
            "consent_confirmed": True,
        },
    ).json()
    # v6.6: redeem never returns the raw VK -> obtain it via the device-bound lease (as `bootstrap.sh` does)
    assert "me_session_token_once" not in red
    emp_lease = client.post(
        "/api/v1/onboarding/lease",
        json={"code": _bootstrap_code_from_cmd(red["bootstrap_command_macos_linux"]), "device_fp": "eric-mac-v620"},
    )
    assert emp_lease.status_code == 200
    emp_vk = emp_lease.json()["virtual_key"]
    assert emp_vk.startswith("fg-vk-")
    me_hdr = {"X-FG-Me-Token": emp_vk}

    # Verify Honest Codex Model Catalog (`FG Authorized ∩ Responses+Tool Compatible`)
    cm = client.get("/api/v1/me/client-manifest", headers=me_hdr).json()
    cat_models = {m["slug"]: m for m in cm["codex_model_catalog"]["models"]}
    assert "gpt-6.2-astra" in cat_models
    assert "gpt-5.4-mini" in cat_models
    assert "DeepSeek-V4-Pro" not in cat_models  # Chat-only/unverified NOT falsely listed in Codex Agent picker!
    assert "gpt-5.3-chat" not in cat_models
    assert "text-embedding-3-small" not in cat_models
    assert "DeepSeek-V4-Pro" in cm["models"]  # Still available for OpenCode/Cursor chat!
    # Policy cap (128K) honestly bounds gpt-6.2-astra context_window, and mini has no fake `xhigh` reasoning!
    assert cat_models["gpt-6.2-astra"]["context_window"] == 128000
    mini_efforts = {r["effort"] for r in cat_models["gpt-5.4-mini"]["supported_reasoning_levels"]}
    assert "xhigh" not in mini_efforts

    cat_ep = client.get("/api/v1/me/codex-models.json", headers=me_hdr)
    assert cat_ep.status_code == 200
    assert any(x["slug"] == "gpt-6.2-astra" for x in cat_ep.json()["models"])

    # 2. Full Dependency Bundle Backup + Non-Intrusive Default Sync vs Explicit `fg-ctl activate` + Rollback
    code_p = red["bootstrap_command_macos_linux"].split("code=", 1)[1].split("'", 1)[0].split('"', 1)[0].split(" ", 1)[0]
    boot_sh = client.get(f"/api/v1/onboarding/bootstrap.sh?code={code_p}").text
    fg_ctl_body = boot_sh.split("cat > \"$HOME/.local/bin/fg-ctl\" <<'FG_CTL_EOF'\n", 1)[1].split("\nFG_CTL_EOF", 1)[0]

    fake_home = tmp_path / "eric_mac_home"
    (fake_home / ".local" / "bin").mkdir(parents=True)
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".foundry-guard").mkdir(parents=True)
    fg_ctl = fake_home / ".local" / "bin" / "fg-ctl"
    fg_ctl.write_text(fg_ctl_body, encoding="utf-8")
    fg_ctl.chmod(0o755)

    az_tok_script = fake_home / ".local" / "bin" / "codex-azure-token"
    az_tok_script.write_text("#!/bin/zsh\necho fake-sts-token\n", encoding="utf-8")
    az_tok_script.chmod(0o755)
    az_models_json = fake_home / ".codex" / "models-azure.json"
    az_models_json.write_text('{"models":[{"slug":"gpt-6-astra"}]}\n', encoding="utf-8")
    extra_prof = fake_home / ".codex" / "gpt-54.config.toml"
    extra_prof.write_text('model = "gpt-5.4"\n', encoding="utf-8")

    orig_config_toml = (
        'model = "gpt-6-astra"\n'
        'model_provider = "azure-gaoxi-6-astra-sts"\n'
        f'model_catalog_json = "{az_models_json}"\n\n'
        "[model_providers.azure-gaoxi-6-astra-sts]\n"
        'name = "Azure[gaoxi 6-astra STS]"\n'
        'base_url = "https://gaoxi.cognitiveservices.azure.com/openai"\n'
        'wire_api = "responses"\n\n'
        "[model_providers.azure-gaoxi-6-astra-sts.auth]\n"
        f'command = "{az_tok_script}"\n'
    )
    orig_toml_sha = hashlib.sha256(orig_config_toml.encode("utf-8")).hexdigest()
    (fake_home / ".codex" / "config.toml").write_text(orig_config_toml, encoding="utf-8")

    # Spin up real background Uvicorn server wrapped with exact Cloudflare 1010 User-Agent WAF simulation
    # (blocks `Python-urllib/*` with HTTP 403 error code: 1010 so every `fg-ctl` command is proven Cloudflare-safe!)
    async def _cf_waf_sim_app(scope: dict, receive: object, send: object) -> None:
        if scope.get("type") == "http":
            hdr_map = {k.decode("latin1").lower(): v.decode("latin1") for k, v in (scope.get("headers") or [])}
            ua_val = hdr_map.get("user-agent", "")
            if not ua_val or ua_val.startswith("Python-urllib"):
                await send(  # type: ignore[operator]
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send({"type": "http.response.body", "body": b"error code: 1010"})  # type: ignore[operator]
                return
        await client.app(scope, receive, send)  # type: ignore[arg-type]

    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_sock:
        s_sock.bind(("127.0.0.1", 0))
        live_port = s_sock.getsockname()[1]

    uv_cfg = uvicorn.Config(_cf_waf_sim_app, host="127.0.0.1", port=live_port, log_level="error")
    uv_srv = uvicorn.Server(uv_cfg)
    srv_thread = threading.Thread(target=uv_srv.run, daemon=True)
    srv_thread.start()
    try:
        import time as _time
        for _ in range(40):
            if uv_srv.started:
                break
            _time.sleep(0.05)

        live_origin = f"http://127.0.0.1:{live_port}"
        (fake_home / ".foundry-guard" / "credentials.env").write_text(
            f"FG_VIRTUAL_KEY={emp_vk}\nFG_GATEWAY_ORIGIN={live_origin}\nFG_GATEWAY_URL={live_origin}/v1\n",
            encoding="utf-8",
        )
        helper_sh = fake_home / ".foundry-guard" / "get-governed-key.sh"
        helper_sh.write_text(
            "#!/usr/bin/env bash\nsed -n 's/^FG_VIRTUAL_KEY=//p' \"$HOME/.foundry-guard/credentials.env\" | head -n 1 | tr -d '\\r\\n'\n",
            encoding="utf-8",
        )
        helper_sh.chmod(0o700)
        run_env = {**os.environ, "HOME": str(fake_home)}

        # 2A. Default `fg-ctl sync` -> non-intrusive (preserves top-level `azure-gaoxi-6-astra-sts`), writes command-backed auth & models-foundry-guard.json, snapshots full dependency bundle!
        s1 = subprocess.run(["bash", str(fg_ctl), "sync"], env=run_env, capture_output=True, text=True, check=True)
        assert "Preserved existing top-level Codex default" in s1.stdout
        first_snap_id = (fake_home / ".foundry-guard" / "backups" / "latest.txt").read_text(encoding="utf-8").strip()
        snap_mf = json.loads((fake_home / ".foundry-guard" / "backups" / first_snap_id / "manifest.json").read_text(encoding="utf-8"))
        backed_rels = {item["rel_path"]: item for item in snap_mf["files"]}
        assert backed_rels[".codex/models-azure.json"]["existed_before"] is True
        assert backed_rels[".local/bin/codex-azure-token"]["existed_before"] is True
        assert backed_rels[".local/bin/codex-azure-token"]["mode"] == "0o755"
        assert backed_rels[".codex/gpt-54.config.toml"]["existed_before"] is True

        after_sync_toml = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert 'model_provider = "azure-gaoxi-6-astra-sts"' in after_sync_toml.splitlines()[:4]
        assert "[model_providers.foundry_guard.auth]" in after_sync_toml
        assert f'command = "{helper_sh}"' in after_sync_toml
        assert 'env_key = "FG_VIRTUAL_KEY"' not in after_sync_toml
        assert (fake_home / ".codex" / "models-foundry-guard.json").is_file()
        assert (fake_home / ".codex" / "foundry-guard.config.toml").is_file()

        # 2B. Explicit `fg-ctl activate` -> switches top-level to `foundry_guard` + `models-foundry-guard.json` while keeping `azure-gaoxi` intact!
        act = subprocess.run(["bash", str(fg_ctl), "activate"], env=run_env, capture_output=True, text=True, check=True)
        assert "Activated 'foundry_guard' as top-level Codex default" in act.stdout
        active_toml = (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")
        head_lines = active_toml.split("[model_providers.", 1)[0]
        assert 'model_provider = "foundry_guard"' in head_lines
        assert f'model_catalog_json = "{fake_home}/.codex/models-foundry-guard.json"' in head_lines
        assert "[model_providers.azure-gaoxi-6-astra-sts]" in active_toml

        # 2C. Real `fg-ctl verify` & `fg-ctl doctor` -> pass Cloudflare 1010 WAF check, call `/v1/responses`, and read back `/api/v1/me/dashboard`!
        ver = subprocess.run(["bash", str(fg_ctl), "verify"], env=run_env, capture_output=True, text=True, check=True)
        assert "E2E Verified:" in ver.stdout
        assert "status=200" in ver.stdout
        doc_run = subprocess.run(["bash", str(fg_ctl), "doctor"], env=run_env, capture_output=True, text=True, check=True)
        assert "Uploaded zero-secret redacted endpoint posture" in doc_run.stdout

        # 2D. `fg-ctl migrate`: blocks non-HTTPS public URL, blocks 302 redirect (zero key leak!), and succeeds on valid local endpoint!
        bad_http = subprocess.run(
            ["bash", str(fg_ctl), "migrate", "http://20.187.145.0:8787"],
            env=run_env,
            capture_output=True,
            text=True,
        )
        assert bad_http.returncode != 0
        assert "Refusing plaintext HTTP" in bad_http.stderr

        class _RedirectTrapHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(302)
                self.send_header("Location", "https://evil-attacker.example.com/steal")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                return None

        trap_srv = HTTPServer(("127.0.0.1", 0), _RedirectTrapHandler)
        trap_port = trap_srv.server_port
        trap_t = threading.Thread(target=trap_srv.serve_forever, daemon=True)
        trap_t.start()
        try:
            redir_attempt = subprocess.run(
                ["bash", str(fg_ctl), "migrate", f"http://127.0.0.1:{trap_port}"],
                env=run_env,
                capture_output=True,
                text=True,
            )
            assert redir_attempt.returncode != 0
        finally:
            trap_srv.shutdown()

        mig_ok = subprocess.run(
            ["bash", str(fg_ctl), "migrate", f"http://localhost:{live_port}"],
            env=run_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "Successfully migrated" in mig_ok.stdout
        assert f'base_url = "http://localhost:{live_port}/v1"' in (fake_home / ".codex" / "config.toml").read_text(encoding="utf-8")

        # 2E. Rollback to `first_snap_id` -> restores exact original `config.toml` SHA-256, `0755` `codex-azure-token`, and removes `models-foundry-guard.json`!
        rb = subprocess.run(["bash", str(fg_ctl), "rollback", first_snap_id], env=run_env, capture_output=True, text=True, check=True)
        assert "SHA-256 verified" in rb.stdout
        assert hashlib.sha256((fake_home / ".codex" / "config.toml").read_bytes()).hexdigest() == orig_toml_sha
        assert (az_tok_script.stat().st_mode & 0o777) == 0o755
        assert not (fake_home / ".codex" / "models-foundry-guard.json").exists()
    finally:
        uv_srv.should_exit = True
        srv_thread.join(timeout=5)

    # 3. Cloudflare Tunnel (`https://fg.listingworker.com`) + `CF-Connecting-IP` Attribution + SSE Anti-Buffering + Server Export Bundle
    dom_up = client.put(
        "/api/v1/system/gateway-domain",
        json={
            "canonical_public_url": "https://fg.listingworker.com",
            "fallback_origins": ["https://fg-backup.listingworker.com"],
            "prefer_canonical_domain": True,
            "cloudflare_tunnel_enabled": True,
        },
    )
    assert dom_up.status_code == 200
    assert dom_up.json()["effective_gateway_origin"] == "https://fg.listingworker.com"

    disc_pub = client.get("/api/v1/discovery/manifest").json()
    assert disc_pub["gateway_base_url"] == "https://fg.listingworker.com/v1"
    assert disc_pub["https_enforced"] is True
    assert len(disc_pub["signature"]) == 64

    lnk_cf = client.post(
        "/api/v1/onboarding/links",
        json={"email": "cf.member@contoso.com", "display_name": "CF User", "team": "Infra"},
    ).json()
    assert lnk_cf["join_url_once"].startswith("https://fg.listingworker.com/?join=")

    cf_sse = client.post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {emp_vk}", "CF-Connecting-IP": "198.51.100.88"},
        json={"model": "gpt-6.2-astra", "input": "stream check", "stream": True},
    )
    assert cf_sse.status_code == 200
    assert cf_sse.headers.get("X-Accel-Buffering") == "no"
    assert "no-transform" in (cf_sse.headers.get("Cache-Control") or "")
    me_after_cf = client.get("/api/v1/me/dashboard", headers=me_hdr).json()
    assert any("198.51.100.88" in r["where"] for r in me_after_cf["recent_5w1h_stream"])

    # Dry-run Cloudflare Tunnel setup script & server migration readiness API
    cf_sh = REPO_ROOT / "deploy" / "setup-cloudflare-tunnel.sh"
    cf_dry = subprocess.run(
        ["bash", str(cf_sh), "--domain", "https://fg.listingworker.com", "--port", "8787", "--lockdown-public-port", "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "https://fg.listingworker.com -> http://127.0.0.1:8787" in cf_dry.stdout
    mig_ready = client.get("/api/v1/system/migration-readiness").json()
    assert mig_ready["checks"]["sqlite_principals_and_quotas_ready"] is True

    # 4. Automated 4-Gate Negative Governance Verification (`403` Model ACL, `400` Context Cap, `429` RPM Limit, `401` Disabled Key)
    neg = client.post("/api/v1/jml/verify-guardrails")
    assert neg.status_code == 200
    neg_body = neg.json()
    assert neg_body["all_passed"] is True
    assert len(neg_body["gates"]) == 4
    # Drill cleanup must leave ZERO `__drill__` rows in `principals` or `request_ledger`!
    with bundle.db.connect() as conn:
        leftover_p = conn.execute("SELECT COUNT(*) AS c FROM principals WHERE team = '__drill__'").fetchone()["c"]
        leftover_l = conn.execute("SELECT COUNT(*) AS c FROM request_ledger WHERE team = '__drill__'").fetchone()["c"]
        assert int(leftover_p) == 0 and int(leftover_l) == 0


def test_v630_empty_probe_isolation_multi_granularity_and_web_remote_rollback(
    client: TestClient, tmp_path: Path
) -> None:
    """v6.3.0 E2E Regression Suite:
    1) Zero-token probe / control-plane isolation (prevents LiteLLM 600+ 0-token spikes from polluting `calls` & charts while keeping 4xx/5xx blocks).
    2) Multi-granularity time-series (`1m, 5m, 15m, 30m, 1h, 6h, 1d, 1w, 1mo` across `1h..1y`) + safe 180-bucket clamping.
    3) Web-Console 1-Click Remote Codex Switch (`activate_fg`) & Baseline Rollback (`rollback_baseline`) with SHA-256 verification and 100% preservation of left-sidebar `thread_history_1.sqlite` & `credentials.env`.
    """
    import hashlib
    import os
    import subprocess
    import threading
    from datetime import datetime, timezone
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlsplit

    bundle = client.app.state.demo_bundle
    now_iso = datetime.now(timezone.utc).isoformat()

    # --- Part 1: Zero-Token Probe Isolation ---
    base_pulse = client.get("/api/v1/pulse?path_filter=litellm&window_hours=24").json()
    base_ll_calls = base_pulse["three_path_sources"]["litellm_gateway"]["calls"]

    # Ingest 1 real billed LiteLLM call + 5 zero-token control-plane/probe entries
    ingest_res = bundle.collector.ingest_litellm_webhook(
        [
            {
                "request_id": "v630-real-ll-1",
                "model": "gpt-5.4",
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "status": "success",
            },
            {
                "request_id": "v630-probe-hc-1",
                "model": "gpt-5.4",
                "call_type": "health_check",
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
            {
                "request_id": "v630-probe-zero-2",
                "model": "gpt-5.4",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "status_code": 200,
            },
        ]
    )
    assert ingest_res["ingested_count"] == 1
    assert ingest_res["skipped_duplicates"] == 2

    # Also seed 3 historical zero-token status=200 rows + 1 blocked status=403 zero-token row via telemetry.record_invocation
    for idx in range(3):
        bundle.telemetry.record_invocation(
            principal_email="system-probe@litellm",
            team="LiteLLM",
            client_ip="127.0.0.1",
            geo_location=None,
            user_agent="litellm-proxy",
            auth_mode="key_vault",
            region="eastus2",
            resource_name="foundry-prod-eastus2",
            deployment_name="gpt-5.4",
            model_name="gpt-5.4",
            wire_api="responses",
            status_code=200,
            ttft_ms=8,
            latency_ms=12,
            usage={"prompt_tokens": 0, "completion_tokens": 0},
            prompt_preview=f"[Historical 0-tok probe {idx}]",
        )
    bundle.telemetry.record_invocation(
        principal_email="intruder@contoso.com",
        team="LiteLLM",
        client_ip="10.9.9.9",
        geo_location=None,
        user_agent="litellm-proxy",
        auth_mode="key_vault",
        region="eastus2",
        resource_name="foundry-prod-eastus2",
        deployment_name="gpt-5.4",
        model_name="gpt-5.4",
        wire_api="responses",
        status_code=403,
        ttft_ms=4,
        latency_ms=6,
        usage={"prompt_tokens": 0, "completion_tokens": 0},
        prompt_preview="[Blocked 403]",
    )

    after_pulse = client.get("/api/v1/pulse?path_filter=litellm&window_hours=24").json()
    # Only the 1 real billed call + the 1 genuine 403 block are counted in requests; all 3 historical 200 0-tok probes are isolated!
    assert after_pulse["three_path_sources"]["litellm_gateway"]["calls"] == base_ll_calls + 2
    assert after_pulse["three_path_sources"]["litellm_gateway"]["empty_probes"] >= 3
    assert after_pulse["window_24h"]["empty_probes_excluded"] >= 3
    assert after_pulse["window_24h"]["blocked_or_error_count"] >= 1
    assert sum(b["litellm_calls"] for b in after_pulse["timeseries_24h"]) == after_pulse["window_24h"]["total_requests"]

    ana_24 = client.get("/api/v1/ledger/analytics?window_hours=24").json()
    assert ana_24["totals"]["empty_probes_excluded"] >= 3
    assert all(not (st["total_tokens"] == 0 and st["status_code"] < 400) for st in ana_24["unified_stream"])

    # --- Part 2: Multi-Granularity Time-Series (`1m..1mo` & `1h..1y`) ---
    p_1m = client.get("/api/v1/pulse?window_hours=1&step_minutes=1").json()
    assert p_1m["timeseries_meta"]["step_minutes"] == 1
    assert len(p_1m["timeseries_24h"]) == 60
    assert 1 in p_1m["timeseries_meta"]["available_steps"] and 5 in p_1m["timeseries_meta"]["available_steps"]

    p_5m = client.get("/api/v1/pulse?window_hours=1&step_minutes=5").json()
    assert p_5m["timeseries_meta"]["step_minutes"] == 5
    assert len(p_5m["timeseries_24h"]) == 12

    p_15m = client.get("/api/v1/pulse?window_hours=24&step_minutes=15").json()
    assert p_15m["timeseries_meta"]["step_minutes"] == 15
    assert len(p_15m["timeseries_24h"]) == 96

    p_30m = client.get("/api/v1/pulse?window_hours=24&step_minutes=30").json()
    assert p_30m["timeseries_meta"]["step_minutes"] == 30
    assert len(p_30m["timeseries_24h"]) == 48

    p_1d = client.get("/api/v1/pulse?window_hours=720&step_minutes=1440").json()
    assert p_1d["timeseries_meta"]["step_minutes"] == 1440
    assert len(p_1d["timeseries_24h"]) == 30

    p_1w = client.get("/api/v1/pulse?window_hours=8760&step_minutes=10080").json()
    assert p_1w["timeseries_meta"]["step_minutes"] == 10080
    assert 50 <= len(p_1w["timeseries_24h"]) <= 54

    p_1mo = client.get("/api/v1/pulse?window_hours=8760&step_minutes=43200").json()
    assert p_1mo["timeseries_meta"]["step_minutes"] == 43200
    assert 12 <= len(p_1mo["timeseries_24h"]) <= 13

    # Safety clamp: requesting `step_minutes=1` over `1y` (`8760h`) must auto-clamp to `<= 180` buckets!
    p_clamp = client.get("/api/v1/pulse?window_hours=8760&step_minutes=1").json()
    assert p_clamp["timeseries_meta"]["step_minutes"] >= 10080
    assert len(p_clamp["timeseries_24h"]) <= 180

    # --- Part 3: Web-Console 1-Click Remote Codex Switch & Baseline Rollback ---
    import socket
    import time as _time
    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_sock:
        s_sock.bind(("127.0.0.1", 0))
        live_port = s_sock.getsockname()[1]

    uv_srv = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=live_port, log_level="error"))
    th = threading.Thread(target=uv_srv.run, daemon=True)
    th.start()
    base_url = f"http://127.0.0.1:{live_port}"

    try:
        for _ in range(40):
            if uv_srv.started:
                break
            _time.sleep(0.05)

        home_dir = tmp_path / "mac_user_v630"
        codex_dir = home_dir / ".codex"
        bin_dir = home_dir / ".local" / "bin"
        codex_dir.mkdir(parents=True)
        bin_dir.mkdir(parents=True)

        orig_config = (
            'model = "gpt-6-astra"\n'
            'model_provider = "azure-gaoxi-6-astra-sts"\n'
            'model_catalog_json = "/Users/eric/.codex/models-azure.json"\n\n'
            "[model_providers.azure-gaoxi-6-astra-sts]\n"
            'name = "Azure Direct STS"\n'
            'base_url = "https://aoai.openai.azure.com/openai/v1"\n'
        )
        (codex_dir / "config.toml").write_text(orig_config, encoding="utf-8")
        orig_cfg_sha = hashlib.sha256(orig_config.encode("utf-8")).hexdigest()

        (codex_dir / "models-azure.json").write_text('{"models":[{"slug":"gpt-6-astra"}]}', encoding="utf-8")
        tok_sh = bin_dir / "codex-azure-token"
        tok_sh.write_text("#!/usr/bin/env bash\necho fake-sts\n", encoding="utf-8")
        tok_sh.chmod(0o755)
        fake_codex = bin_dir / "codex"
        fake_codex.write_text("#!/usr/bin/env bash\necho 'codex 0.172.0'\n", encoding="utf-8")
        fake_codex.chmod(0o755)

        # Left-sidebar session SQLite file MUST NEVER be touched during sync, activate, or rollback!
        sidebar_db = codex_dir / "thread_history_1.sqlite"
        sidebar_bytes = b"SQLite format 3\x00keep-all-left-sidebar-sessions-100pct-intact!"
        sidebar_db.write_bytes(sidebar_bytes)

        inv = client.post(
            "/api/v1/onboarding/links",
            json={
                "email": "remote.rollback@contoso.com",
                "display_name": "Remote Rollback User",
                "team": "Core AI",
                "policy_template_id": "tpl-senior",
                "allowed_models": ["*"],
                "recommended_harnesses": ["codex"],
            },
        ).json()
        red = client.post(
            "/api/v1/onboarding/redeem",
            json={
                "token": inv["token_once"],
                "consent_confirmed": True,
                "selected_harnesses": ["codex"],
                "public_base_url": base_url,
            },
        ).json()
        # v6.6: redeem no longer returns the raw VK; `/me` access uses the persistent portal session. The raw key is
        # delivered to the device only by the real `bootstrap.sh` run below (device-bound lease).
        assert "me_session_token_once" not in red
        me_sess = red["me_portal_session_token"]
        boot_code = red["bootstrap_command_macos_linux"].split("code=", 1)[1].split("'", 1)[0].split('"', 1)[0].split(" ", 1)[0]
        import httpx

        boot_script = httpx.get(f"{base_url}/api/v1/onboarding/bootstrap.sh?code={boot_code}").text

        env = {
            **os.environ,
            "HOME": str(home_dir),
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "FG_NO_BG_AGENT": "1",
        }
        run_boot = subprocess.run(["bash", "-c", boot_script], env=env, capture_output=True, text=True, check=True)
        assert "Preserved existing top-level Codex default" in run_boot.stdout
        assert (home_dir / ".foundry-guard" / "backups" / "baseline.txt").exists()
        assert sidebar_db.read_bytes() == sidebar_bytes

        fg_ctl = str(bin_dir / "fg-ctl")
        # 1st heartbeat reports `direct` mode + snapshots to Web UI
        subprocess.run([fg_ctl, "agent-once"], env=env, check=True)
        me_dash1 = client.get("/api/v1/me/dashboard", headers={"X-FG-Me-Token": me_sess}).json()
        dev1 = me_dash1["devices"][0]
        device_id = dev1["device_id"]
        assert dev1["active_codex_mode"] == "original_direct"
        assert dev1["active_codex_provider"] == "azure-gaoxi-6-astra-sts"
        assert any(s.get("is_baseline") for s in dev1["snapshots"])

        # User clicks `切换默认至受管网关` (`activate_fg`) in `/me` Portal
        enq_act = client.post(
            f"/api/v1/me/devices/{device_id}/commands",
            headers={"X-FG-Me-Token": me_sess},
            json={"action": "activate_fg"},
        )
        assert enq_act.status_code == 200
        assert enq_act.json()["status"] == "pending"

        # Agent executes pending `activate_fg` command and reports receipt
        subprocess.run([fg_ctl, "agent-once"], env=env, check=True)
        switched_cfg = (codex_dir / "config.toml").read_text(encoding="utf-8")
        assert 'model_provider = "foundry_guard"' in switched_cfg
        assert sidebar_db.read_bytes() == sidebar_bytes
        me_dash2 = client.get("/api/v1/me/dashboard", headers={"X-FG-Me-Token": me_sess}).json()
        dev2 = me_dash2["devices"][0]
        assert dev2["active_codex_mode"] == "foundry_guard"
        assert dev2["latest_command"]["status"] == "completed"

        # Admin clicks `↩ 管理端一键回滚原配置` (`rollback_baseline`) in JML Console!
        enq_rb = client.post(
            f"/api/v1/jml/devices/{device_id}/commands",
            json={"action": "rollback_original"},
        )
        assert enq_rb.status_code == 200
        assert enq_rb.json()["status"] == "pending"

        # Agent executes `rollback_baseline` with `FG_PRESERVE_CREDS=1`, restores exact original SHA-256 config, and acks receipt!
        subprocess.run([fg_ctl, "agent-once"], env=env, check=True)
        restored_cfg = (codex_dir / "config.toml").read_text(encoding="utf-8")
        assert hashlib.sha256(restored_cfg.encode("utf-8")).hexdigest() == orig_cfg_sha
        assert (home_dir / ".foundry-guard" / "credentials.env").exists()
        assert sidebar_db.read_bytes() == sidebar_bytes

        me_dash3 = client.get("/api/v1/me/dashboard", headers={"X-FG-Me-Token": me_sess}).json()
        dev3 = me_dash3["devices"][0]
        assert dev3["active_codex_mode"] == "original_direct"
        assert dev3["active_codex_provider"] == "azure-gaoxi-6-astra-sts"
        assert dev3["latest_command"]["status"] == "completed"
        assert "restored" in dev3["latest_command"]["result_message"].lower()
    finally:
        uv_srv.should_exit = True
        th.join(timeout=3)


def test_v640_watchtower_guardian_auto_rollback_and_deployment_truth_verification(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v6.4.0 E2E Regression Suite:
    1) Production Compose & Deployer Iron Gates: Watchtower label+scope isolation (protects LiteLLM/NewAPI/Tunnel),
       IMDS subnet allowlist (`172.30.87.0/24`), and `fg-deploy.sh --dry-run` + `dist/build-meta.json` emission.
    2) Autonomous `GuardianController` State Machine: healthy LKG pinning -> faulty Watchtower update -> <5s auto-rollback
       + `watchtower.enable=false` loop breaker + bad-digest quarantine -> auto-recovery on fixed `:latest` digest!
    3) `/api/v1/system/deployment-status` & `/deployment-action`: 4-point local landing verification (`process_code_parity`,
       `frontend_bundle_parity`, `sqlite_schema_ready`, `vault_and_sidecar_ready`) + GitHub upstream comparison (`up_to_date_and_landed` vs `behind_upstream`).
    """
    from foundry_guard import __version__
    from foundry_guard.guardian_sidecar import GuardianController, load_guardian_state

    # --- Part 1: Compose Watchtower Isolation & Deployer Dry-Run ---
    compose_txt = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "WATCHTOWER_LABEL_ENABLE=true" in compose_txt
    assert "WATCHTOWER_SCOPE=foundry-guard" in compose_txt
    assert 'com.centurylinklabs.watchtower.scope: "foundry-guard"' in compose_txt
    assert "network_mode: host" in compose_txt
    assert "foundry_guard.guardian_sidecar" in compose_txt

    deploy_dry = subprocess.run(
        ["bash", str(REPO_ROOT / "fg-deploy.sh"), "up", "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "network_mode=host" in deploy_dry.stdout

    build_meta_f = REPO_ROOT / "apps" / "web" / "dist" / "build-meta.json"
    assert build_meta_f.is_file(), "Vite build must emit apps/web/dist/build-meta.json"
    bm = json.loads(build_meta_f.read_text(encoding="utf-8"))
    assert bm["version"] == __version__

    # --- Part 2: Guardian Sidecar Auto-Rollback, Quarantine & Self-Recovery ---
    class _FakeDockerClient:
        def __init__(self) -> None:
            self.active_image_id = "sha256:good_v1_000000000000"
            self.remote_latest_id = "sha256:good_v1_000000000000"
            self.watchtower_enabled_label = "true"
            self.tags: dict[str, str] = {}
            self.recreate_calls: list[tuple[str, bool]] = []

        def inspect_container(self, name: str) -> dict:
            return {
                "Id": "cid-fg-main",
                "Image": self.active_image_id,
                "State": {"Running": True},
                "Config": {
                    "Env": ["FG_PORT=8787"],
                    "Labels": {
                        "com.centurylinklabs.watchtower.enable": self.watchtower_enabled_label,
                        "com.centurylinklabs.watchtower.scope": "foundry-guard",
                    },
                },
                "HostConfig": {},
                "NetworkSettings": {"Networks": {"foundry_guard_core": {"Aliases": [name]}}},
            }

        def inspect_image(self, image_ref: str) -> dict:
            return {"Id": self.remote_latest_id}

        def pull_image(self, image_ref: str) -> bool:
            return True

        def tag_image(self, source_image: str, repo: str, tag: str) -> None:
            self.tags[f"{repo}:{tag}"] = source_image

        def recreate_container_from_spec(
            self, name: str, image_ref: str, prev_inspect: dict, watchtower_enable: bool = True
        ) -> str:
            self.recreate_calls.append((image_ref, watchtower_enable))
            self.watchtower_enabled_label = "true" if watchtower_enable else "false"
            if image_ref in self.tags:
                self.active_image_id = self.tags[image_ref]
            else:
                self.active_image_id = self.remote_latest_id
            return "cid-recreated"

        def prune_dangling_images(self) -> None:
            return None

    fake_docker = _FakeDockerClient()
    g_dir = tmp_path / "guardian_data"
    g_dir.mkdir(parents=True)
    (g_dir / ".master.key").write_text("secret-master-key", encoding="utf-8")

    def _mock_smoke(_url: str) -> tuple[bool, dict]:
        if "bad_" in fake_docker.active_image_id:
            return False, {"reason": "HTTP 500 startup crash"}
        return True, {"version": "6.4.0", "git_sha": "abc1234def5678", "summary": "4/4 项探针通过"}

    ctrl = GuardianController(
        docker_client=fake_docker,  # type: ignore[arg-type]
        data_dir=g_dir,
        smoke_fn=_mock_smoke,
    )

    # Step A: Certify healthy v1 -> pins `:last-known-good`
    st1 = ctrl.step_once(check_upstream=False)
    assert st1["status"] == "healthy"
    assert st1["last_known_good_id"] == "sha256:good_v1_000000000000"
    assert fake_docker.tags["foundry-guard:last-known-good"] == "sha256:good_v1_000000000000"

    # Step B: Watchtower silently updates container to broken `bad_v2` -> Guardian rolls back in 1 tick & pauses Watchtower!
    fake_docker.active_image_id = "sha256:bad_v2_999999999999"
    fake_docker.remote_latest_id = "sha256:bad_v2_999999999999"
    st2 = ctrl.step_once(check_upstream=False)
    assert st2["status"] == "rolled_back_protected"
    assert st2["current_image_id"] == "sha256:good_v1_000000000000"
    assert st2["watchtower_temporarily_paused"] is True
    assert fake_docker.watchtower_enabled_label == "false"
    assert "sha256:bad_v2_999999999999" in st2["quarantined_digests"]

    # Step C: Upstream poll while `bad_v2` is still `:latest` -> skips quarantined digest without touching container!
    recreate_cnt_before = len(fake_docker.recreate_calls)
    st3 = ctrl.step_once(check_upstream=True)
    assert len(fake_docker.recreate_calls) == recreate_cnt_before
    assert any(ev["event"] == "skip_quarantined" for ev in st3["events"])

    # Step D: Upstream publishes fixed `good_v3` -> Guardian auto-upgrades, certifies LKG, and re-enables Watchtower!
    fake_docker.remote_latest_id = "sha256:good_v3_777777777777"
    st4 = ctrl.step_once(check_upstream=True)
    assert st4["status"] == "healthy"
    assert st4["current_image_id"] == "sha256:good_v3_777777777777"
    assert st4["previous_good_id"] == "sha256:good_v1_000000000000"
    assert st4["watchtower_temporarily_paused"] is False
    assert fake_docker.watchtower_enabled_label == "true"

    # --- Part 3: `/api/v1/system/deployment-status` & `/deployment-action` ---
    dep0 = client.get("/api/v1/system/deployment-status").json()
    assert dep0["local_build"]["version"] == __version__
    assert dep0["local_landed"]["all_passed"] is True
    assert dep0["local_landed"]["passed_count"] == 4

    bundle = client.app.state.demo_bundle
    cur_short = dep0["local_build"]["short_sha"] or "f0566a1"
    bundle.deploy_truth._boot_git_sha = f"{cur_short}000000000000000000000000000000000"
    # Keep build-meta mismatch check happy by aligning mocked upstream with running_short
    monkeypatch.setattr(
        bundle.deploy_truth,
        "_read_build_meta",
        lambda: {"version": __version__, "git_sha": bundle.deploy_truth._boot_git_sha, "built_at": "2026-12-04T01:00:00Z"},
    )
    monkeypatch.setattr("foundry_guard.deployment_truth._read_git_head_sha", lambda _r: bundle.deploy_truth._boot_git_sha)
    monkeypatch.setattr(
        bundle.deploy_truth,
        "_fetch_github_upstream",
        lambda force_refresh=False: {
            "reachable": True,
            "repo": "wanggaoxiong/foundry-guard",
            "branch": "main",
            "latest_sha": bundle.deploy_truth._boot_git_sha,
            "latest_short_sha": cur_short,
            "commit_title": "feat(v6.4.0): cicd watchtower & guardian",
            "committed_at": "2026-12-04T01:00:00Z",
            "ci_status": "completed",
            "ci_conclusion": "success",
            "checked_at": "2026-12-04T01:05:00Z",
            "note": "",
        },
    )
    dep_match = client.get("/api/v1/system/deployment-status?force_refresh=true").json()
    assert dep_match["sync_state"] == "up_to_date_and_landed"
    assert dep_match["local_landed"]["all_passed"] is True

    monkeypatch.setattr(
        bundle.deploy_truth,
        "_fetch_github_upstream",
        lambda force_refresh=False: {
            "reachable": True,
            "repo": "wanggaoxiong/foundry-guard",
            "branch": "main",
            "latest_sha": "9999999888888877777776666666555555544444",
            "latest_short_sha": "9999999",
            "commit_title": "feat: brand new upstream commit",
            "committed_at": "2026-12-04T02:00:00Z",
            "ci_status": "completed",
            "ci_conclusion": "success",
            "checked_at": "2026-12-04T02:01:00Z",
            "note": "",
        },
    )
    dep_behind = client.get("/api/v1/system/deployment-status?force_refresh=true").json()
    assert dep_behind["sync_state"] == "behind_upstream"

    act_res = client.post("/api/v1/system/deployment-action", json={"action": "check_now"})
    assert act_res.status_code == 200
    saved_g = load_guardian_state(bundle.deploy_truth.state_dir)
    assert saved_g["pending_command"] == "check_now"


def test_v641_hostnet_recreate_loopback_bridge_newapi_cookie_and_gateway_unarchive_protection(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v6.4.1 Regression Suite:
    1) `DockerUnixClient.recreate_container_from_spec` omits `NetworkingConfig` when `HostConfig.NetworkMode == 'host'`.
    2) `resolve_reachable_gateway_endpoint` transparently bridges `127.0.0.1:<port>` -> `host.docker.internal:<port>` inside Docker bridge mode.
    3) Pure-HTTP `try_newapi_root_session_login` logs into NewAPI `/api/user/login` via `NEWAPI_ROOT_PASSWORD` when `/api/log/` requires session cookie.
    4) `archive_unreachable_gateways` protects provisioned co-located gateways (`docker-compose.yml` on disk), and `list_gateways` self-heals `ConnectError`-archived local nodes!
    """
    import socket
    from foundry_guard.guardian_sidecar import DockerUnixClient
    from foundry_guard.security_and_azure import resolve_reachable_gateway_endpoint, try_newapi_root_session_login

    # 1. Verify `recreate_container_from_spec` with `NetworkMode == "host"` never sends invalid `NetworkingConfig.EndpointsConfig.host.Aliases`!
    captured_bodies: list[dict] = []

    class _StubUnixClient(DockerUnixClient):
        def stop_and_remove_container(self, name: str, stop_timeout: int = 20) -> None:
            return None

        def request_json(self, method: str, subpath: str, body: dict | None = None, **kwargs: object) -> object:
            if method == "POST" and subpath.startswith("/containers/create"):
                assert body is not None
                captured_bodies.append(body)
                return {"Id": "cid-hostnet-ok"}
            return {}

    stub_dc = _StubUnixClient()
    stub_dc.recreate_container_from_spec(
        "foundry-guard",
        "ghcr.io/wanggaoxiong/foundry-guard:latest",
        {
            "Config": {"Env": ["FG_PORT=8787"], "Labels": {}},
            "HostConfig": {"NetworkMode": "host"},
            "NetworkSettings": {"Networks": {"host": {}}},
        },
        watchtower_enable=True,
    )
    assert len(captured_bodies) == 1
    assert "NetworkingConfig" not in captured_bodies[0]

    # 2. Verify `resolve_reachable_gateway_endpoint` falls back from dead `127.0.0.1` inside container to live `host.docker.internal`
    monkeypatch.setenv("FG_RUNTIME_MODE", "docker")

    def _fake_create_conn(addr: tuple[str, int], timeout: float = 0.25) -> object:
        host, _p = addr
        if host in ("127.0.0.1", "localhost"):
            raise ConnectionRefusedError("isolated container loopback")

        class _DummySock:
            def __enter__(self) -> "_DummySock":
                return self

            def __exit__(self, *args: object) -> None:
                return None

        return _DummySock()

    orig_create_conn = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", _fake_create_conn)
    assert resolve_reachable_gateway_endpoint("http://127.0.0.1:3000") == "http://host.docker.internal:3000"
    monkeypatch.setattr(socket, "create_connection", orig_create_conn)
    monkeypatch.delenv("FG_RUNTIME_MODE", raising=False)

    # 3. Verify pure-HTTP `try_newapi_root_session_login` sets session cookie and unlocks `/api/log/` without `docker` CLI!
    class _MockNewApiCookieServer(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            if self.path == "/api/user/login":
                length = int(self.headers.get("Content-Length") or "0")
                jb = json.loads(self.rfile.read(length).decode("utf-8"))
                if jb.get("username") == "root" and jb.get("password") == "rootpw-123":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Set-Cookie", "session=valid_newapi_cookie; Path=/")
                    self.end_headers()
                    self.wfile.write(b'{"success":true,"message":""}')
                    return
            self.send_response(401)
            self.end_headers()

        def do_GET(self) -> None:
            if self.path.startswith("/api/log/"):
                cookie_hdr = self.headers.get("Cookie") or ""
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if "valid_newapi_cookie" in cookie_hdr:
                    self.wfile.write(
                        b'{"success":true,"data":{"items":[{"id":901,"type":2,"username":"eric","token_name":"fg:eric@contoso.com","model_name":"gpt-5.6-sol","prompt_tokens":500,"completion_tokens":80,"channel_name":"foundry-guard-entra-bridge","ip":"127.0.0.1","use_time":1}]}}'
                    )
                else:
                    self.wfile.write(b'{"success":false,"message":"session required"}')
                return
            self.send_response(404)
            self.end_headers()

    na_srv = HTTPServer(("127.0.0.1", 0), _MockNewApiCookieServer)
    na_port = na_srv.server_address[1]
    na_th = threading.Thread(target=na_srv.serve_forever, daemon=True)
    na_th.start()
    try:
        import httpx

        with httpx.Client() as hc:
            assert try_newapi_root_session_login(hc, f"http://127.0.0.1:{na_port}", "rootpw-123") is True
            r_log = hc.get(f"http://127.0.0.1:{na_port}/api/log/?p=0&size=10&type=2", headers={"New-Api-User": "1"})
            assert r_log.json()["success"] is True

        # 4. Provisioned local gateway with `docker-compose.yml` is protected from `archive_unreachable_gateways` and self-heals from `ConnectError`!
        bundle = client.app.state.demo_bundle
        state_base = Path(bundle.db.db_path).resolve().parent
        gw_dir = state_base / f"gateway-litellm-4000"
        gw_dir.mkdir(parents=True, exist_ok=True)
        (gw_dir / "docker-compose.yml").write_text("services:\n  litellm:\n    image: litellm\n", encoding="utf-8")

        with bundle.db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO gateway_nodes (
                    id, name, engine, target_type, host, os_family, port, endpoint, action,
                    skipped_install, detected_version, synced_models_count, last_checked_at,
                    upstream_mode, upstream_resource_name, upstream_region, archived_at
                ) VALUES (
                    'gw-coloc-ll', 'LITELLM (localhost:4000)', 'litellm', 'local', 'localhost', 'linux',
                    4000, 'http://127.0.0.1:4000', 'deployed', 1, 'v1.63.11', 11, '2026-12-04T03:00:00Z',
                    'fg_bridge', '', 'multi-region', '2026-12-04T03:05:00Z'
                )
                """
            )
        bundle.db.set_setting(
            "gateway_poll_status",
            {"gw-coloc-ll": {"status": "unreachable:ConnectError", "polled_at": "2026-12-04T03:04:00Z"}},
        )

        # v6.6: `GET /gateways` is READ-ONLY: the `ConnectError`-archived co-located gateway STAYS archived, and is only
        # reported via the `local_compose_present` hint (persisted poll status untouched) ...
        gws_after = client.get("/api/v1/gateways").json()
        assert all(g["id"] != "gw-coloc-ll" for g in gws_after["items"])
        still_archived = next(g for g in gws_after["archived_items"] if g["id"] == "gw-coloc-ll")
        assert still_archived["archived_at"]
        assert still_archived["local_compose_present"] is True
        assert still_archived["last_poll_status"] == "unreachable:ConnectError"
        assert bundle.db.get_setting("gateway_poll_status")["gw-coloc-ll"]["status"] == "unreachable:ConnectError"

        # ... and the operator restores it explicitly via POST /gateways/{id}/unarchive
        unarch = client.post("/api/v1/gateways/gw-coloc-ll/unarchive")
        assert unarch.status_code == 200
        assert unarch.json()["archived"] is False
        restored_ll = next(g for g in client.get("/api/v1/gateways").json()["items"] if g["id"] == "gw-coloc-ll")
        assert not restored_ll["archived_at"]

        # And even if `gateway_poll_status` goes temporarily unreachable, `archive-unreachable` refuses to archive a provisioned local compose gateway!
        bundle.db.set_setting(
            "gateway_poll_status",
            {"gw-coloc-ll": {"status": "unreachable:TimeoutException", "polled_at": "2026-12-04T03:10:00Z"}},
        )
        arch_res = client.post("/api/v1/gateways/archive-unreachable").json()
        assert "gw-coloc-ll" not in arch_res["archived_node_ids"]
    finally:
        na_srv.shutdown()


def test_v642_gateway_web_login_password_unification_and_self_heal(client: TestClient) -> None:
    """v6.4.2 Regression Suite:
    1) LiteLLM `/user/new` `default_user_id` (`proxy_admin`) auto-provision so `/ui` login never throws `User not found`.
    2) NewAPI factory-default `'123456'` -> `NEWAPI_ROOT_PASSWORD` (`FgAdm_...`) automatic HTTP upgrade via `PUT /api/user/self`
       with strict Read-After-Write login verification, exposing unified `web_login_username` & `web_login_password` (never confusing `sk-fg-...` API token with `root` web password!).
    """
    bundle = client.app.state.demo_bundle
    orig_mode = bundle.azure_ctl.mode

    litellm_state = {"default_user_created": False}
    newapi_state = {"root_pw": "123456"}

    class _MockGatewaysAuthHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            if self.path == "/user/new":
                if self.headers.get("Authorization") == "Bearer sk-fg-master-live-001" and body.get("user_id") == "default_user_id":
                    litellm_state["default_user_created"] = True
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"user_id":"default_user_id","user_role":"proxy_admin"}')
                    return
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/key/generate":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"key":"sk-litellm-client-001"}')
                return
            if self.path == "/api/user/login":
                if body.get("username") == "root" and body.get("password") == newapi_state["root_pw"]:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Set-Cookie", "session=na_root_sess; Path=/")
                    self.end_headers()
                    self.wfile.write(b'{"success":true,"data":{"id":1,"username":"root"}}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"success":false,"message":"invalid password"}')
                return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            if self.path == "/api/user/self" and "na_root_sess" in (self.headers.get("Cookie") or ""):
                if body.get("original_password") == newapi_state["root_pw"] and body.get("password"):
                    newapi_state["root_pw"] = str(body["password"])
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"success":true}')
                    return
            self.send_response(400)
            self.end_headers()

        def do_GET(self) -> None:
            if self.path.startswith("/api/token/"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"success":true,"data":{"items":[{"key":"abcdef1234567890abcdef1234567890"}]}}')
                return
            self.send_response(404)
            self.end_headers()

    mock_srv = HTTPServer(("127.0.0.1", 0), _MockGatewaysAuthHandler)
    m_port = mock_srv.server_address[1]
    th = threading.Thread(target=mock_srv.serve_forever, daemon=True)
    th.start()
    try:
        bundle.azure_ctl.mode = "live"
        state_base = Path(bundle.db.db_path).resolve().parent

        # Seed local NewAPI compose dir with `NEWAPI_ROOT_PASSWORD=FgAdm_StrongPass!9` while mock server still has factory `'123456'`
        na_dir = state_base / f"gateway-newapi-{m_port}"
        na_dir.mkdir(parents=True, exist_ok=True)
        (na_dir / "docker-compose.yml").write_text("services:\n  newapi:\n    image: newapi\n", encoding="utf-8")
        (na_dir / "gateway-credentials.env").write_text(
            "GATEWAY_ADMIN_KEY=sk-fg-newapi-api-tok-999\nNEWAPI_ROOT_PASSWORD=FgAdm_StrongPass!9\n",
            encoding="utf-8",
        )

        with bundle.db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO gateway_nodes (
                    id, name, engine, target_type, host, os_family, port, endpoint, action,
                    skipped_install, detected_version, synced_models_count, last_checked_at
                ) VALUES
                  ('gw-v642-ll', 'LITELLM-TEST', 'litellm', 'local', 'localhost', 'linux', ?, ?, 'deployed', 1, 'v1.63.11', 5, '2026-12-04T06:00:00Z'),
                  ('gw-v642-na', 'NEWAPI-TEST', 'newapi', 'local', 'localhost', 'linux', ?, ?, 'deployed', 1, 'v0.11.4', 5, '2026-12-04T06:00:00Z')
                """,
                (m_port, f"http://127.0.0.1:{m_port}", m_port, f"http://127.0.0.1:{m_port}"),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO gateway_node_credentials (node_id, admin_key, callback_url)
                VALUES
                  ('gw-v642-ll', ?, ''),
                  ('gw-v642-na', ?, '')
                """,
                (
                    bundle.db.encrypt_secret("sk-fg-master-live-001"),
                    bundle.db.encrypt_secret("sk-fg-newapi-api-tok-999"),
                ),
            )

        # 1. LiteLLM credentials call auto-creates `default_user_id` and returns `admin` + Master Key
        ll_cred = client.get("/api/v1/gateways/gw-v642-ll/credentials").json()
        assert litellm_state["default_user_created"] is True
        assert ll_cred["web_login_username"] == "admin"
        assert ll_cred["web_login_password"] == "sk-fg-master-live-001"
        assert ll_cred["web_login_password_verified"] is True

        # 2. v6.6: GET credentials is READ-ONLY -> it never changes the NewAPI root password, it only reports that an
        #    explicit reconcile is available for this FG-owned local node.
        na_cred_ro = client.get("/api/v1/gateways/gw-v642-na/credentials").json()
        assert newapi_state["root_pw"] == "123456"
        assert na_cred_ro["web_login_password_verified"] is False
        assert na_cred_ro["root_password_reconcile_available"] is True
        assert na_cred_ro["root_password_reconcile_endpoint"] == "/api/v1/gateways/gw-v642-na/reconcile-root-password"

        # Explicit (POST) self-heal upgrades `'123456'` -> `'FgAdm_StrongPass!9'` with Read-After-Write verification
        rec = client.post("/api/v1/gateways/gw-v642-na/reconcile-root-password")
        assert rec.status_code == 200
        assert rec.json()["action"] == "upgraded_from_factory_default"
        assert rec.json()["verified"] is True
        assert rec.json()["password_changed"] is True
        assert "FgAdm_StrongPass!9" not in json.dumps(rec.json())

        # NewAPI credentials now verify the reconciled password, and NEVER return `sk-fg-newapi-api-tok-999` as `web_login_password`!
        na_cred = client.get("/api/v1/gateways/gw-v642-na/credentials").json()
        assert newapi_state["root_pw"] == "FgAdm_StrongPass!9"
        assert na_cred["web_login_username"] == "root"
        assert na_cred["web_login_password"] == "FgAdm_StrongPass!9"
        assert na_cred["web_login_password"] != na_cred["admin_key"]
        assert na_cred["web_login_password_verified"] is True
    finally:
        bundle.azure_ctl.mode = orig_mode
        mock_srv.shutdown()


def test_v650_clean_room_customer_appliance_delivery_pinned_guardian_and_copilot_sync(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v6.5.0 Production Council Regression Suite:
    1) Clean-Room Customer Appliance Kit (`.tar.gz`): 100% zero mother-node DB/key/passcode/domain leakage, root-owned tar headers,
       valid bash syntax & `--dry-run` on `fg-deploy.sh` + `azure-rbac-bootstrap.sh` (3 least-privilege roles).
    2) 30-Minute HMAC-Signed Customer 1-Liner (`fgkit_...`), SHA-256 verified extraction, default-deny on tampered/expired tokens,
       and `FG_APPLIANCE_ROLE=customer` distribution hiding + 100%-redacted `support-bundle.json`.
    3) Guardian Sidecar `update_policy='pinned'` (detects new image without restarting until explicit admin `check_now` approval).
    4) GitHub Copilot Cross-OS PAT Helper & 15-Minute One-Time Remote Sync (`fghs_...`): envelope-encrypted token storage (`enc:v1:`),
       replay prevention, and cloud-hosted 4D `session-store.db` summary display!
    """
    import hashlib
    import io
    import os
    import socket
    import tarfile
    import time as _time
    import uvicorn
    from foundry_guard.crypto_and_redaction import ENC_PREFIX
    from foundry_guard.guardian_sidecar import GuardianController, request_guardian_action

    # Seed mother-node sensitive markers to prove 0% leakage into customer kit or support bundle!
    monkeypatch.setenv("FG_ADMIN_PASSCODE", "fgadm-mother-super-secret-9988")
    monkeypatch.setenv("FG_WEBHOOK_SECRET", "fgwh-mother-webhook-7766")

    # --- 1. Clean-Room Customer Kit Tarball & Scripts Verification ---
    meta = client.get("/api/v1/system/appliance-kit-meta").json()
    assert meta["can_distribute_kit"] is True
    from foundry_guard import __version__ as fg_pkg_version

    assert meta["version"] == fg_pkg_version == "6.6.0"
    assert "azure-rbac-bootstrap.sh" in meta["included_files"]

    kit_resp = client.get("/api/v1/system/appliance-kit.tar.gz?channel=pinned")
    assert kit_resp.status_code == 200
    expected_sha = kit_resp.headers["X-FG-Kit-SHA256"]
    assert hashlib.sha256(kit_resp.content).hexdigest() == expected_sha

    extract_dir = tmp_path / "customer_clean_room"
    extract_dir.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(kit_resp.content), mode="r:gz") as tf:
        names = tf.getnames()
        assert "foundry-guard-appliance/docker-compose.prod.yml" in names
        assert "foundry-guard-appliance/fg-deploy.sh" in names
        assert "foundry-guard-appliance/azure-rbac-bootstrap.sh" in names
        for m in tf.getmembers():
            assert m.uid == 0 and m.uname == "root"
            assert not m.name.endswith((".db", ".key", "foundry-guard.env"))
            if m.isfile():
                txt = tf.extractfile(m).read().decode("utf-8")  # type: ignore[union-attr]
                for forbidden in ("listingworker", "fgadm-mother-super-secret-9988", "fgwh-mother-webhook-7766", "enc:v1:", "fg-vk-"):
                    assert forbidden not in txt
        tf.extractall(path=extract_dir, filter="data")

    kit_root = extract_dir / "foundry-guard-appliance"
    subprocess.run(["bash", "-n", str(kit_root / "fg-deploy.sh"), str(kit_root / "azure-rbac-bootstrap.sh")], check=True)
    d_dry = subprocess.run(["bash", str(kit_root / "fg-deploy.sh"), "up", "--dry-run"], capture_output=True, text=True, check=True)
    assert "channel=pinned" in d_dry.stdout

    rbac_dry = subprocess.run(
        [
            "bash",
            str(kit_root / "azure-rbac-bootstrap.sh"),
            "--subscription",
            "00000000-1111-2222-3333-444444444444",
            "--vm-rg",
            "rg-cust-ai",
            "--vm-name",
            "vm-cust-fg",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert '"Reader"' in rbac_dry.stdout
    assert '"Monitoring Reader"' in rbac_dry.stdout
    assert '"Cognitive Services OpenAI User"' in rbac_dry.stdout

    # --- 2. 30m Signed Online Install Script + End-to-End Extraction + Customer Role Isolation ---
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_sock:
        s_sock.bind(("127.0.0.1", 0))
        live_port = s_sock.getsockname()[1]

    uv_srv = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=live_port, log_level="error"))
    th = threading.Thread(target=uv_srv.run, daemon=True)
    th.start()
    base_url = f"http://127.0.0.1:{live_port}"
    try:
        for _ in range(40):
            if uv_srv.started:
                break
            _time.sleep(0.05)

        lease = client.post(
            "/api/v1/system/appliance-kit-lease",
            json={"channel": "pinned", "public_origin": base_url, "ttl_minutes": 30},
        ).json()
        assert "••••" in lease["install_command_masked"]
        assert lease["install_command_once"] != lease["install_command_masked"]

        # Tampered token MUST fail 403
        bad_tok = client.get("/api/v1/public/appliance-install.sh?token=fgkit_1999999999.pinned.0011223344556677.deadbeef00000000deadbeef00000000")
        assert bad_tok.status_code == 403

        # Execute real `curl -fsSL ... | bash` with `FG_DOWNLOAD_ONLY=1` into isolated customer folder!
        cust_home = tmp_path / "remote_customer_host"
        cust_target = cust_home / "foundry-guard"
        run_inst = subprocess.run(
            ["bash", "-c", lease["install_command_once"]],
            env={**os.environ, "HOME": str(cust_home), "FG_INSTALL_DIR": str(cust_target), "FG_DOWNLOAD_ONLY": "1"},
            capture_output=True,
            text=True,
            check=True,
        )
        assert "Clean-room kit extracted" in run_inst.stdout
        assert (cust_target / "docker-compose.prod.yml").is_file()
        assert (cust_target / "fg-deploy.sh").is_file()
    finally:
        uv_srv.should_exit = True
        th.join(timeout=3)

    # Verify Customer Role hides downstream kit distribution while allowing redacted support bundle export
    monkeypatch.setenv("FG_APPLIANCE_ROLE", "customer")
    cust_dep = client.get("/api/v1/system/deployment-status").json()
    assert cust_dep["appliance_role"] == "customer"
    assert cust_dep["can_distribute_kit"] is False
    assert client.get("/api/v1/system/appliance-kit.tar.gz").status_code == 403

    sup_bundle = client.get("/api/v1/system/support-bundle.json")
    assert sup_bundle.status_code == 200
    sup_txt = sup_bundle.text
    assert "alice@contoso.com" not in sup_txt
    assert "fgadm-mother-super-secret-9988" not in sup_txt
    monkeypatch.delenv("FG_APPLIANCE_ROLE", raising=False)

    # --- 3. Guardian `pinned` Policy: Detect Without Restart -> Upgrade Only On Explicit `check_now` ---
    class _PinnedFakeDocker:
        def __init__(self) -> None:
            self.active_id = "sha256:cust_v1_stable_0001"
            self.remote_id = "sha256:cust_v1_stable_0001"
            self.recreates = 0
            self.pulls = 0

        def inspect_container(self, name: str) -> dict:
            return {"Id": "c1", "Image": self.active_id, "State": {"Running": True}, "Config": {"Labels": {}}, "HostConfig": {"NetworkMode": "host"}, "NetworkSettings": {"Networks": {"host": {}}}}

        def inspect_image(self, ref: str) -> dict:
            return {"Id": self.remote_id}

        def pull_image(self, ref: str) -> bool:
            self.pulls += 1
            return True

        def inspect_remote_digest(self, image_ref: str) -> str:
            # v6.6 pinned mode: registry manifest digest lookup WITHOUT pulling `:latest`
            return self.remote_id

        def tag_image(self, src: str, repo: str, tag: str) -> None:
            return None

        def recreate_container_from_spec(self, name: str, ref: str, prev: dict, watchtower_enable: bool = True) -> str:
            self.recreates += 1
            self.active_id = self.remote_id
            return "c2"

        def prune_dangling_images(self) -> None:
            return None

    p_docker = _PinnedFakeDocker()
    p_dir = tmp_path / "pinned_guardian"
    p_dir.mkdir(parents=True)
    request_guardian_action(p_dir, "set_policy_pinned")
    p_ctrl = GuardianController(docker_client=p_docker, data_dir=p_dir, smoke_fn=lambda _u: (True, {"version": "6.5.0", "git_sha": "abcdef1", "summary": "ok"}))  # type: ignore[arg-type]
    p_ctrl.step_once(check_upstream=False)

    p_docker.remote_id = "sha256:cust_v2_new_release_0002"
    st_pinned = p_ctrl.step_once(check_upstream=True)
    assert p_docker.recreates == 0
    assert p_docker.pulls == 0  # pinned mode NEVER pulls `:latest` on a routine upstream check
    assert st_pinned["current_image_id"] == "sha256:cust_v1_stable_0001"
    assert st_pinned["available_upstream_id"] == "sha256:cust_v2_new_release_0002"

    # Admin clicks "批准并立即热更" (`check_now`) -> upgrades cleanly!
    request_guardian_action(p_dir, "check_now")
    st_approved = p_ctrl.step_once(check_upstream=False)
    assert p_docker.recreates == 1
    assert st_approved["current_image_id"] == "sha256:cust_v2_new_release_0002"
    assert st_approved["available_upstream_id"] == ""

    # --- 4. GitHub Copilot Cross-OS PAT Helper & One-Time Encrypted Remote Sync ---
    gh_init = client.get("/api/v1/github-copilot").json()
    assert "macos_linux_copy_pat_cmd" in gh_init["pat_helper_commands"]
    assert "windows_ps1_copy_pat_cmd" in gh_init["pat_helper_commands"]

    mint_sync = client.post("/api/v1/github-copilot/mint-sync-command").json()
    ticket_val = mint_sync["sync_command_macos_linux_once"].split("ticket=", 1)[1].split("'", 1)[0].split('"', 1)[0]
    sh_resp = client.get(f"/api/v1/public/github-copilot-sync.sh?ticket={ticket_val}")
    assert sh_resp.status_code == 200 and "session-store.db" in sh_resp.text

    live_b = client.app.state.demo_bundle
    monkeypatch.setattr(
        live_b.gh_copilot,
        "_probe_copilot_user_quota",
        lambda token, cache_key, force=False: {
            "login": "eric_emeu_synced",
            "copilot_plan": "enterprise",
            "raw_copilot_plan": "enterprise",
            "access_type_sku": "copilot_enterprise",
            "organizations": ["ms-copilot"],
            "seat_price_usd": 39.0,
            "included_pru_standard": 1000,
            "counts_toward_org_acr": True,
            "governance_channel": "组织席位 (ms-copilot) · 计入企业账单/ACR",
            "token_based_billing": True,
            "quota_reset_date": "2027-01-01",
            "entitlement": 1000000,
            "credits_used": 122156,
            "remaining": 877844,
            "used_pct": 12.2,
            "remaining_pct": 87.8,
            "unlimited_chat": True,
            "overage_count": 0,
            "overage_permitted": True,
            "is_internal_mega_pool": True,
        }
        if token == "gho_test_remote_sync_pat_12345"
        else None,
    )
    sync_post = client.post(
        "/api/v1/public/github-copilot-sync",
        json={
            "ticket": ticket_val,
            "github_token": "gho_test_remote_sync_pat_12345",
            "cycle_label": "2026-12-01 至今 (远程开发机脱敏汇总)",
            "local_usage_rows": [
                {
                    "mdl": "gpt-6.2-sol",
                    "effort": "high",
                    "calls": 85,
                    "raw_in": 920000,
                    "cr_tok": 780000,
                    "cw_tok": 0,
                    "out_tok": 42000,
                    "pru_sum": 85.0,
                    "aiu_sum": 910.5,
                    "avg_ttft": 260.0,
                }
            ],
        },
    )
    assert sync_post.status_code == 200
    assert sync_post.json()["login"] == "eric_emeu_synced"
    assert sync_post.json()["models_synced"] == 1

    # Replay of the SAME one-time ticket MUST be rejected with 403!
    replay_post = client.post(
        "/api/v1/public/github-copilot-sync",
        json={"ticket": ticket_val, "github_token": "gho_test_remote_sync_pat_12345"},
    )
    assert replay_post.status_code == 403

    # Verify stored token AT REST in SQLite `platform_settings` is envelope-encrypted (`enc:v1:...`), NEVER raw `gho_...`!
    with live_b.db.connect() as conn:
        raw_json_str = conn.execute("SELECT value_json FROM platform_settings WHERE key = 'github_copilot_settings'").fetchone()["value_json"]
    raw_stored_cfg = json.loads(raw_json_str)
    assert str(raw_stored_cfg["github_token"]).startswith(ENC_PREFIX)
    assert "gho_test_remote_sync_pat_12345" not in raw_json_str

    # Verify `get_summary("azure_live")` on a cloud server without local `session-store.db` displays BOTH quota AND synced 4D model rows!
    monkeypatch.delenv("FG_AZURE_MODE", raising=False)
    live_b.gh_copilot.session_store_path = tmp_path / "nonexistent-cloud-session-store.db"
    live_summary = live_b.gh_copilot.get_summary(workspace_mode="azure_live", force_refresh=True)
    assert live_summary["personal_seat_quota"]["login"] == "eric_emeu_synced"
    assert live_summary["local_client_usage"]["available"] is True
    assert live_summary["local_client_usage"]["by_model"][0]["model"] == "gpt-6.2-sol"
























