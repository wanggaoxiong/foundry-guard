#!/usr/bin/env python3
"""
Foundry Guard — Cross-Platform Codex Configuration Synchronizer (macOS / Linux / Windows).
Upgrades the codex-deploy workflow by pulling managed parameters (model, reasoning_effort,
base_url, wire_api="responses", virtual key / rotated key) from Foundry Guard Control Plane
and atomically updating ~/.codex/config.toml + OS environment variables.
Pure Python 3 stdlib — zero external package dependencies required on developer machines.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any


MANAGED_BEGIN = "# >>> foundry-guard codex managed >>>"
MANAGED_END = "# <<< foundry-guard codex managed <<<"


def render_codex_toml(profile: dict[str, Any]) -> str:
    provider_id = profile.get("provider_id", "foundry-guard")
    provider_name = profile.get("provider_name", "Azure Foundry (Managed by Foundry Guard)")
    model = profile.get("model", "gpt-5.4")
    reasoning_effort = profile.get("reasoning_effort", "medium")
    base_url = profile.get("base_url", "http://127.0.0.1:8787/v1")
    env_key = profile.get("env_key", "AZURE_API_KEY")
    wire_api = profile.get("wire_api", "responses")
    multi_agent = bool(profile.get("multi_agent", True))
    revision = profile.get("revision", 1)

    return (
        f"# Managed by Foundry Guard (revision {revision})\n"
        f'model = "{model}"\n'
        f'model_provider = "{provider_id}"\n'
        f'model_reasoning_effort = "{reasoning_effort}"\n\n'
        f"[model_providers.{provider_id}]\n"
        f'name = "{provider_name}"\n'
        f'base_url = "{base_url}"\n'
        f'env_key = "{env_key}"\n'
        f'wire_api = "{wire_api}"\n\n'
        f"[profiles.default]\n"
        f'model = "{model}"\n'
        f'model_provider = "{provider_id}"\n'
        f'model_reasoning_effort = "{reasoning_effort}"\n\n'
        f"[features]\n"
        f"multi_agent = {'true' if multi_agent else 'false'}\n"
    )


def update_shell_rc(rc_path: Path, env_key: str, api_key: str) -> None:
    existing_lines: list[str] = []
    if rc_path.exists():
        raw = rc_path.read_text(encoding="utf-8").splitlines()
        skip = False
        for line in raw:
            if line.strip() == MANAGED_BEGIN:
                skip = True
                continue
            if line.strip() == MANAGED_END:
                skip = False
                continue
            if not skip:
                existing_lines.append(line)

    block = [
        MANAGED_BEGIN,
        f"export {env_key}={shlex.quote(api_key)}",
        MANAGED_END,
    ]
    content = "\n".join(existing_lines).rstrip()
    merged = (content + "\n\n" + "\n".join(block) + "\n") if content else ("\n".join(block) + "\n")
    rc_path.parent.mkdir(parents=True, exist_ok=True)
    rc_path.write_text(merged, encoding="utf-8")


def write_atomic_config(config_file: Path, content: str) -> Path | None:
    config_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(config_file.parent, 0o700)
    except OSError:
        pass

    backup_path: Path | None = None
    if config_file.exists():
        backup_path = config_file.with_suffix(".toml.bak")
        shutil.copy2(config_file, backup_path)

    fd, tmp_name = tempfile.mkstemp(dir=str(config_file.parent), prefix=".config.", suffix=".toml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        try:
            os.chmod(tmp_name, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        os.replace(tmp_name, config_file)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return backup_path


def fetch_remote_profile(server_url: str, token: str, principal_email: str | None) -> dict[str, Any]:
    url = f"{server_url.rstrip('/')}/api/v1/codex/profile"
    if principal_email:
        url += f"?email={urllib.request.quote(principal_email)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_codex_profile(
    profile: dict[str, Any],
    home_dir: Path | None = None,
    apply_os_env: bool = True,
) -> dict[str, Any]:
    target_home = home_dir or Path.home()
    config_file = target_home / ".codex" / "config.toml"
    rendered = render_codex_toml(profile)
    backup_path = write_atomic_config(config_file, rendered)

    env_key = profile.get("env_key", "AZURE_API_KEY")
    api_key = profile.get("api_key")
    updated_shells: list[str] = []

    if api_key:
        system = platform.system()
        if system in ("Darwin", "Linux"):
            for rc_name in (".zprofile", ".bash_profile", ".bashrc"):
                rc_file = target_home / rc_name
                if rc_file.exists() or rc_name == ".zprofile":
                    update_shell_rc(rc_file, env_key, api_key)
                    updated_shells.append(str(rc_file))
            if system == "Darwin" and apply_os_env and shutil.which("launchctl"):
                subprocess.run(["launchctl", "setenv", env_key, api_key], check=False)
        elif system == "Windows" and apply_os_env:
            subprocess.run(["setx", env_key, api_key], check=False, stdout=subprocess.DEVNULL)

    return {
        "status": "synced",
        "config_file": str(config_file),
        "backup_file": str(backup_path) if backup_path else None,
        "provider_id": profile.get("provider_id", "foundry-guard"),
        "model": profile.get("model", "gpt-5.4"),
        "reasoning_effort": profile.get("reasoning_effort", "medium"),
        "wire_api": profile.get("wire_api", "responses"),
        "revision": profile.get("revision", 1),
        "updated_shells": updated_shells,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync Codex CLI/App config from Foundry Guard")
    parser.add_argument("--server", help="Foundry Guard control plane URL (e.g. http://127.0.0.1:8787)")
    parser.add_argument("--token", default=os.environ.get("FG_SYNC_TOKEN", ""), help="Auth or virtual key token")
    parser.add_argument("--email", help="Optional user email to fetch scoped Codex profile")
    parser.add_argument("--home-dir", help="Override target HOME directory (useful for testing/sandboxes)")
    parser.add_argument("--base-url", help="Direct mode: override base_url without server")
    parser.add_argument("--model", default="gpt-5.4", help="Direct mode: target model deployment")
    parser.add_argument("--reasoning-effort", default="medium", choices=["low", "medium", "high"])
    parser.add_argument("--api-key", help="Direct mode: API key or Virtual Key to persist")
    parser.add_argument("--provider-id", default="foundry-guard")
    parser.add_argument("--no-os-env", action="store_true", help="Skip launchctl/setx OS calls")
    args = parser.parse_args(argv)

    if args.server:
        profile = fetch_remote_profile(args.server, args.token, args.email)
    elif args.base_url:
        profile = {
            "provider_id": args.provider_id,
            "provider_name": "Azure Foundry (Managed by Foundry Guard)",
            "model": args.model,
            "reasoning_effort": args.reasoning_effort,
            "base_url": args.base_url,
            "env_key": "AZURE_API_KEY",
            "wire_api": "responses",
            "multi_agent": True,
            "api_key": args.api_key,
            "revision": 1,
        }
    else:
        parser.error("Provide either --server <url> or --base-url <url>")
        return 2

    result = apply_codex_profile(
        profile,
        home_dir=Path(args.home_dir) if args.home_dir else None,
        apply_os_env=not args.no_os_env,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
