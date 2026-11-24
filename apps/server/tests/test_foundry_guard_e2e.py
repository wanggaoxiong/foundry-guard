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


def test_local_5d_security_scan_diff_vault_and_fg_cli_rollback(client: TestClient, tmp_path: Path) -> None:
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

    # 5. Also verify standalone `fg-cli disambiguate` CLI entrypoint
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
            "INSERT INTO cloud_direct_metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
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


def test_v36_strict_path_scope_4d_unit_rates_calibration_and_direct_ledger(client: TestClient) -> None:
    from foundry_guard.database import utc_now_iso

    # 1. Trigger a gateway theft alert so builtin has alerts > 0, then insert a direct Azure Monitor bucket
    client.post("/api/v1/ledger/simulate?scenario=theft")
    now_iso = utc_now_iso()
    db = client.app.state.demo_bundle.db
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_direct_metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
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





