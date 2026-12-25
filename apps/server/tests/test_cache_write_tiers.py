"""Two-tier cache-write regression suite.

SHORT tier = Anthropic 5-minute / Azure OpenAI 30-minute (default TTL)  -> `cache_write_tokens`
LONG  tier = Anthropic 1-hour   / Azure OpenAI 12-hour                 -> `cache_write_long_tokens`
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from foundry_guard.database import SCHEMA_VERSION, Database
from foundry_guard.pricing_and_telemetry import TelemetryEngine, extract_4d_tokens


@pytest.fixture()
def engine(tmp_path: Path) -> TelemetryEngine:
    return TelemetryEngine(Database(db_path=str(tmp_path / "tiers.db"), seed_demo=False))


def test_anthropic_cache_creation_split_is_priced_at_5m_and_1h_rates(engine: TelemetryEngine) -> None:
    usage = {
        "input_tokens": 1_000,
        "cache_read_input_tokens": 2_000,
        "cache_creation_input_tokens": 3_000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000, "ephemeral_1h_input_tokens": 2_000},
        "output_tokens": 500,
    }
    t4d = extract_4d_tokens(usage)
    assert t4d["uncached_input_tokens"] == 1_000
    assert t4d["cache_read_tokens"] == 2_000
    assert t4d["cache_write_tokens"] == 1_000
    assert t4d["cache_write_long_tokens"] == 2_000
    assert t4d["total_tokens"] == 1_000 + 2_000 + 1_000 + 2_000 + 500

    cost = engine.calculate_cost("claude-opus-5-5", t4d)
    assert cost["cache_write_rate_per_1m"] == pytest.approx(5.00)
    assert cost["cache_write_long_rate_per_1m"] == pytest.approx(8.00)
    assert cost["cache_write_cost_usd"] == pytest.approx(1_000 * 5.00 / 1e6)
    assert cost["cache_write_long_cost_usd"] == pytest.approx(2_000 * 8.00 / 1e6)
    expected = (1_000 * 4.00 + 2_000 * 0.20 + 1_000 * 5.00 + 2_000 * 8.00 + 500 * 20.00) / 1e6
    assert cost["cost_usd"] == pytest.approx(expected)

    # Dotted alias resolves to the same catalog row
    assert engine.calculate_cost("claude-opus-5.5", t4d)["cost_usd"] == pytest.approx(expected)


def test_anthropic_flat_cache_creation_only_is_all_short_tier() -> None:
    t4d = extract_4d_tokens({"input_tokens": 10, "cache_creation_input_tokens": 700, "output_tokens": 5})
    assert t4d["cache_write_tokens"] == 700
    assert t4d["cache_write_long_tokens"] == 0
    assert t4d["total_tokens"] == 715


def test_gpt_63_astra_long_context_uses_input_x2_and_output_x1_5(engine: TelemetryEngine) -> None:
    t4d = {
        "uncached_input_tokens": 300_000,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_write_long_tokens": 0,
        "output_tokens": 1_000,
    }
    cost = engine.calculate_cost("gpt-6.3-astra", t4d)
    assert cost["is_long_context"] is True
    assert cost["input_rate_per_1m"] == pytest.approx(8.00 * 2.0)
    assert cost["output_rate_per_1m"] == pytest.approx(40.00 * 1.5)
    assert cost["cost_usd"] == pytest.approx((300_000 * 16.00 + 1_000 * 60.00) / 1e6)

    # Below the 272K cliff -> standard rates; the 12h write tier is billed at its own rate
    short = engine.calculate_cost(
        "gpt-6.3-astra",
        {"uncached_input_tokens": 1_000, "cache_read_tokens": 0, "cache_write_tokens": 100, "cache_write_long_tokens": 200, "output_tokens": 10},
    )
    assert short["is_long_context"] is False
    assert short["cache_write_rate_per_1m"] == pytest.approx(10.00)
    assert short["cache_write_long_rate_per_1m"] == pytest.approx(20.00)


def test_long_rate_zero_falls_back_to_short_rate(engine: TelemetryEngine) -> None:
    info = engine.get_model_rates_info("claude-sonnet-4.5")
    assert info["cache_write_long_per_1m"] == 0.0
    cost = engine.calculate_cost(
        "claude-sonnet-4.5",
        {"uncached_input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "cache_write_long_tokens": 100_000, "output_tokens": 0},
    )
    assert cost["is_long_context"] is False
    assert cost["cache_write_long_rate_per_1m"] == pytest.approx(info["cache_write_per_1m"])
    assert cost["cache_write_long_rate_note"] == "fallback_short_write_rate"
    assert cost["cost_usd"] == pytest.approx(100_000 * info["cache_write_per_1m"] / 1e6)


def test_gpt56_plus_rows_default_long_rate_is_2_5x_input(engine: TelemetryEngine) -> None:
    info = engine.get_model_rates_info("gpt-5.6-sol")
    assert info["cache_write_long_per_1m"] == pytest.approx(info["input_per_1m"] * 2.5)
    # Other families stay 0 (fallback to short)
    assert engine.get_model_rates_info("gpt-5.4")["cache_write_long_per_1m"] == 0.0


def test_record_invocation_persists_long_tier(engine: TelemetryEngine) -> None:
    rec = engine.record_invocation(
        principal_email="dev@example.com",
        team="eng",
        client_ip="10.0.0.1",
        geo_location=None,
        user_agent="claude-code",
        auth_mode="entra_rbac",
        region="eastus2",
        resource_name="res",
        deployment_name="claude-opus-5-5",
        model_name="claude-opus-5-5",
        wire_api="messages",
        status_code=200,
        ttft_ms=10,
        latency_ms=20,
        usage={
            "input_tokens": 10,
            "cache_creation_input_tokens": 300,
            "cache_creation": {"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 200},
            "output_tokens": 5,
        },
        prompt_preview="x",
    )
    assert rec["cache_write_tokens"] == 100
    assert rec["cache_write_long_tokens"] == 200
    with engine.db.connect() as conn:
        row = conn.execute("SELECT cache_write_tokens, cache_write_long_tokens FROM request_ledger WHERE id = ?", (rec["id"],)).fetchone()
    assert (int(row[0]), int(row[1])) == (100, 200)

    # Explicit kwarg overrides the parsed value (old callers that omit it are unaffected)
    rec2 = engine.record_invocation(
        principal_email="dev@example.com",
        team="eng",
        client_ip="10.0.0.1",
        geo_location=None,
        user_agent="claude-code",
        auth_mode="entra_rbac",
        region="eastus2",
        resource_name="res",
        deployment_name="claude-opus-5-5",
        model_name="claude-opus-5-5",
        wire_api="messages",
        status_code=200,
        ttft_ms=10,
        latency_ms=20,
        usage={"uncached_input_tokens": 10, "cache_write_tokens": 50, "output_tokens": 5},
        prompt_preview="x",
        cache_write_long_tokens=40,
    )
    assert rec2["cache_write_long_tokens"] == 40
    assert rec2["total_tokens"] == 10 + 50 + 40 + 5


def test_select_foundry_model_series_splits_5m_and_1h() -> None:
    from foundry_guard.omni_collectors import AOAI_CACHE_WRITE_METRICS, select_foundry_model_series

    assert set(AOAI_CACHE_WRITE_METRICS) == {"AzureOpenAIContextTokensCachedWrite", "AzureOpenAIContextTokensCachedWrite12h"}
    use_fm, fm = select_foundry_model_series(
        {"reqs": 0, "prompt": 0, "output": 0, "fm_reqs": 3, "fm_in": 100, "fm_out": 50, "fm_cache_write_short": 70, "fm_cache_write_long": 30}
    )
    assert use_fm is True
    assert fm["cache_write_short"] == 70
    assert fm["cache_write_long"] == 30
    assert "cache_write" not in fm


def test_seed_never_overwrites_custom_priced_row(tmp_path: Path) -> None:
    db_path = tmp_path / "custom.db"
    db = Database(db_path=str(db_path), seed_demo=False)
    db.set_setting("custom_priced_models", {"models": ["claude-opus-5-5", "gpt-5.6-sol"]})
    with db.connect() as conn:
        conn.execute(
            "UPDATE model_pricing SET input_per_1m = 3.0, cache_write_long_per_1m = 0, long_context_output_multiplier = 0 "
            "WHERE model_name IN ('claude-opus-5-5', 'gpt-5.6-sol')"
        )
    reopened = Database(db_path=str(db_path), seed_demo=False)
    with reopened.connect() as conn:
        rows = {
            r["model_name"]: dict(r)
            for r in conn.execute(
                "SELECT model_name, input_per_1m, cache_write_long_per_1m FROM model_pricing "
                "WHERE model_name IN ('claude-opus-5-5', 'gpt-5.6-sol', 'claude-opus-5-6')"
            ).fetchall()
        }
    assert rows["claude-opus-5-5"]["input_per_1m"] == pytest.approx(3.0)
    assert rows["claude-opus-5-5"]["cache_write_long_per_1m"] == 0.0
    assert rows["gpt-5.6-sol"]["cache_write_long_per_1m"] == 0.0
    # Non-custom rows are still filled
    assert rows["claude-opus-5-6"]["cache_write_long_per_1m"] == pytest.approx(8.00)


def test_legacy_db_is_migrated_additively(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    c = sqlite3.connect(str(db_path))
    c.executescript(
        """
        CREATE TABLE model_pricing (
            model_name TEXT PRIMARY KEY, input_per_1m REAL NOT NULL, cache_read_per_1m REAL NOT NULL,
            cache_write_per_1m REAL NOT NULL, output_per_1m REAL NOT NULL,
            context_cliff_tokens INTEGER NOT NULL DEFAULT 0, long_context_multiplier REAL NOT NULL DEFAULT 1.0
        );
        CREATE TABLE cloud_direct_metrics (
            bucket_id TEXT PRIMARY KEY, bucket_timestamp TEXT NOT NULL, region TEXT NOT NULL, resource_name TEXT NOT NULL,
            deployment_name TEXT NOT NULL, model_name TEXT NOT NULL, requests_count INTEGER NOT NULL,
            prompt_tokens INTEGER NOT NULL, cache_read_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
            total_tokens INTEGER NOT NULL, estimated_cost_usd REAL NOT NULL, synced_at TEXT NOT NULL
        );
        INSERT INTO model_pricing (model_name, input_per_1m, cache_read_per_1m, cache_write_per_1m, output_per_1m)
        VALUES ('gpt-6-astra', 2.5, 0.25, 2.5, 10.0);
        PRAGMA user_version = 1;
        """
    )
    c.commit()
    c.close()
    db = Database(db_path=str(db_path), seed_demo=False)
    with db.connect() as conn:
        mp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(model_pricing)").fetchall()}
        cdm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(cloud_direct_metrics)").fetchall()}
        rl_cols = {r["name"] for r in conn.execute("PRAGMA table_info(request_ledger)").fetchall()}
        astra = conn.execute("SELECT cache_write_long_per_1m FROM model_pricing WHERE model_name = 'gpt-6-astra'").fetchone()
    assert {"cache_write_long_per_1m", "long_context_output_multiplier"} <= mp_cols
    assert {"cache_write_tokens", "cache_write_long_tokens"} <= cdm_cols
    assert "cache_write_long_tokens" in rl_cols
    assert float(astra[0]) == pytest.approx(2.5 * 2.5)
    assert db.get_schema_status()["db_version"] == SCHEMA_VERSION == 2
    assert json.loads(json.dumps(db.get_schema_status()))["newer_than_code"] is False
