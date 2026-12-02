from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .az_cli_manager import AzCliManager
from .database import Database
from .local_radar_and_vault import LocalRadarAndConfigVault
from .pricing_and_telemetry import TelemetryEngine
from .alerts_and_guardrails import AlertAndGuardrailEngine
from .security_and_azure import AzureFoundryControlEngine
from .voice_copilot import FoundryVoiceCopilot


def _default_state_dir() -> Path:
    return Path.cwd() / ".foundry-guard-data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fg-cli",
        description="Foundry Guard Dual-Mode Terminal CLI (Scan, Harden, Time-Machine Vault Rollback & Azure Status)",
    )
    parser.add_argument("--state-dir", default=str(_default_state_dir()), help="State & Vault directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Inspect OS, optional Azure CLI status, subscriptions & local running AI models")

    p_scan = sub.add_parser("scan", help="Run read-only 5D security posture & local Foundry model scan")
    p_scan.add_argument("--scope", choices=["sandbox", "user_home", "custom"], default="sandbox")
    p_scan.add_argument("--path", help="Custom directory when --scope=custom")

    p_harden = sub.add_parser("harden", help="Preview unified diff or apply versioned local config hardening")
    p_harden.add_argument("--scope", choices=["sandbox", "user_home", "custom"], default="sandbox")
    p_harden.add_argument("--path", help="Custom directory when --scope=custom")
    p_harden.add_argument("--apply", action="store_true", help="Commit Vault snapshot & apply fixes (default is preview-only)")
    p_harden.add_argument("--label", default="CLI Security Hardening", help="Vault version commit label")

    p_vault = sub.add_parser("vault", help="Manage Git-like Local Config Vault versions & instant rollback")
    vault_sub = p_vault.add_subparsers(dest="vault_cmd", required=True)
    vault_sub.add_parser("list", help="List all immutable Config Vault versions")
    p_rb = vault_sub.add_parser("rollback", help="Rollback to a specific version (e.g. v1) even when offline")
    p_rb.add_argument("version", help="Version tag or ID (e.g. v1)")
    p_rb.add_argument("--file", help="Optional single file path to restore")

    p_dis = sub.add_parser("disambiguate", help="Test Catalog-Grounded AI voice/text disambiguation from CLI")
    p_dis.add_argument("transcript", help="Spoken or typed command (e.g. '帮我在美东地区创建gpt 6.242的模型')")

    p_svc = sub.add_parser("service", help="Manage long-running Foundry Guard daemon (macOS launchd / Linux systemd / PID)")
    p_svc.add_argument("action", choices=["start", "stop", "restart", "status", "logs", "install", "uninstall"])
    p_svc.add_argument("--host", default="127.0.0.1")
    p_svc.add_argument("--port", default="8787")

    args = parser.parse_args(argv)
    if args.cmd == "service":
        svc_script = Path(__file__).resolve().parents[3] / "service-ctl.sh"
        rc = subprocess.call(["bash", str(svc_script), args.action, "--host", args.host, "--port", str(args.port)])
        return rc
    state_dir = Path(args.state_dir).expanduser().resolve()
    vault = LocalRadarAndConfigVault(state_dir / "config-vault")
    az_mgr = AzCliManager(state_dir)

    def _resolve_cli_db_path() -> str:
        env_db = os.environ.get("FG_DB_PATH", "").strip()
        if env_db:
            return env_db
        live_p = state_dir / "foundry_guard_live.db"
        legacy_p = state_dir / "foundry_guard.db"
        if legacy_p.exists() and not live_p.exists():
            return str(legacy_p)
        return str(live_p)

    if args.cmd == "status":
        db = Database(db_path=_resolve_cli_db_path())
        az_ctl = AzureFoundryControlEngine(db, az_manager=az_mgr)
        out = {
            "az_cli_probe": az_mgr.probe_environment(),
            "azure_session": az_ctl.detect_az_cli_status(),
            "local_ai": vault.discover_local_models(),
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "scan":
        report = vault.run_security_scan(scope=args.scope, custom_path=args.path)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "harden":
        res = vault.harden_with_vault(
            scope=args.scope,
            custom_path=args.path,
            preview_only=not args.apply,
            commit_label=args.label,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "vault":
        if args.vault_cmd == "list":
            print(json.dumps({"versions": vault.list_versions()}, indent=2, ensure_ascii=False))
            return 0
        if args.vault_cmd == "rollback":
            restored = vault.rollback_version(args.version, file_path=args.file)
            print(json.dumps(restored, indent=2, ensure_ascii=False))
            return 0

    if args.cmd == "disambiguate":
        db = Database(db_path=_resolve_cli_db_path())
        az_ctl = AzureFoundryControlEngine(db, az_manager=az_mgr)
        tel = TelemetryEngine(db)
        al = AlertAndGuardrailEngine(db, az_ctl)
        vc = FoundryVoiceCopilot(db, az_ctl, tel, al)
        print(json.dumps(vc.disambiguate_model_and_region(args.transcript), indent=2, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
