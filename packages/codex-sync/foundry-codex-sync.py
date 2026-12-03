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
import base64
from datetime import datetime, timezone
import json
import os
import platform
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


MANAGED_BEGIN = "# >>> foundry-guard codex managed >>>"
MANAGED_END = "# <<< foundry-guard codex managed <<<"
SHELL_CANDIDATES = (".zprofile", ".bash_profile", ".bashrc")


def _backup_root(target_home: Path) -> Path:
    return target_home / ".codex" / ".foundry-guard-backups"


def _read_launchctl_env(var_name: str) -> str | None:
    if platform.system() != "Darwin" or not shutil.which("launchctl"):
        return None
    proc = subprocess.run(["launchctl", "getenv", var_name], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    val = proc.stdout.rstrip("\r\n")
    return val if val != "" else None


def create_snapshot(target_home: Path, env_key: str, capture_os_env: bool) -> dict[str, Any]:
    """Captures a complete byte-for-byte snapshot of ~/.codex/config.toml, shell profiles, and macOS launchctl env."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-{os.getpid()}"
    snap_dir = _backup_root(target_home) / ts
    snap_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(_backup_root(target_home), 0o700)
        os.chmod(snap_dir, 0o700)
    except OSError:
        pass

    tracked_paths = [target_home / ".codex" / "config.toml", *[target_home / rc for rc in SHELL_CANDIDATES]]
    files_manifest: list[dict[str, Any]] = []
    for p in tracked_paths:
        rel = str(p.relative_to(target_home))
        if p.exists():
            raw = p.read_bytes()
            files_manifest.append(
                {
                    "rel_path": rel,
                    "existed": True,
                    "content_b64": base64.b64encode(raw).decode("ascii"),
                    "mode": stat.S_IMODE(p.stat().st_mode),
                }
            )
        else:
            files_manifest.append({"rel_path": rel, "existed": False, "content_b64": None, "mode": None})

    prev_launchctl = _read_launchctl_env(env_key) if capture_os_env else None
    manifest = {
        "snapshot_id": ts,
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "target_home": str(target_home),
        "env_key": env_key,
        "captured_os_env": capture_os_env,
        "previous_launchctl_value": prev_launchctl,
        "files": files_manifest,
    }
    mf_file = snap_dir / "manifest.json"
    mf_file.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(mf_file, 0o600)
    except OSError:
        pass
    return manifest


def list_snapshots(target_home: Path) -> list[dict[str, Any]]:
    root = _backup_root(target_home)
    if not root.exists():
        return []
    items: list[dict[str, Any]] = []
    for mf in sorted(root.glob("*/manifest.json"), reverse=True):
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            items.append(
                {
                    "snapshot_id": data["snapshot_id"],
                    "created_at": data["created_at"],
                    "target_home": data["target_home"],
                    "had_original_config": any(
                        f["rel_path"] == ".codex/config.toml" and f["existed"] for f in data.get("files", [])
                    ),
                }
            )
        except Exception:
            continue
    return items


def rollback_snapshot(
    target_home: Path,
    snapshot_id: str | None = None,
    apply_os_env: bool = True,
) -> dict[str, Any]:
    """Restores ~/.codex/config.toml, shell profiles, and macOS launchctl env from a snapshot."""
    root = _backup_root(target_home)
    if snapshot_id:
        mf_path = root / snapshot_id / "manifest.json"
    else:
        candidates = sorted(root.glob("*/manifest.json"), reverse=True)
        if not candidates:
            raise FileNotFoundError(f"No backup snapshots found under {root}")
        mf_path = candidates[0]

    if not mf_path.exists():
        raise FileNotFoundError(f"Snapshot manifest not found: {mf_path}")

    manifest = json.loads(mf_path.read_text(encoding="utf-8"))
    restored_files: list[str] = []
    removed_files: list[str] = []

    for entry in manifest.get("files", []):
        target_path = target_home / entry["rel_path"]
        if entry["existed"]:
            raw = base64.b64decode(entry["content_b64"])
            target_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), prefix=".restore.")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                if entry.get("mode") is not None:
                    try:
                        os.chmod(tmp_name, int(entry["mode"]))
                    except OSError:
                        pass
                os.replace(tmp_name, target_path)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            restored_files.append(str(target_path))
        elif target_path.exists():
            target_path.unlink()
            removed_files.append(str(target_path))

    if apply_os_env and manifest.get("captured_os_env") and platform.system() == "Darwin" and shutil.which("launchctl"):
        env_key = manifest.get("env_key", "AZURE_API_KEY")
        prev_val = manifest.get("previous_launchctl_value")
        if prev_val is not None:
            subprocess.run(["launchctl", "setenv", env_key, prev_val], check=False)
        else:
            subprocess.run(["launchctl", "unsetenv", env_key], check=False)

    return {
        "status": "rolled_back",
        "snapshot_id": manifest["snapshot_id"],
        "target_home": str(target_home),
        "restored_files": restored_files,
        "removed_files": removed_files,
    }


def render_codex_toml(profile: dict[str, Any], existing_toml: str = "") -> str:
    """
    Losslessly merges Foundry Guard's managed provider & default profile into an existing config.toml,
    100% preserving user-authored sections such as [mcp_servers.*], [projects.*], and custom profiles!
    """
    provider_id = profile.get("provider_id", "foundry-guard")
    provider_name = profile.get("provider_name", "Azure Foundry (Managed by Foundry Guard)")
    model = profile.get("model", "gpt-5.4")
    reasoning_effort = profile.get("reasoning_effort", "medium")
    base_url = profile.get("base_url", "http://127.0.0.1:8787/v1")
    env_key = profile.get("env_key", "AZURE_API_KEY")
    wire_api = profile.get("wire_api", "responses")
    multi_agent = bool(profile.get("multi_agent", True))
    revision = profile.get("revision", 1)

    managed_sections = {f"model_providers.{provider_id}", "profiles.default"}
    managed_root_keys = {"model", "model_provider", "model_reasoning_effort"}

    preserved_root_lines: list[str] = []
    preserved_blocks: list[tuple[str, list[str]]] = []
    existing_features_lines: list[str] = []

    if existing_toml.strip():
        cur_header: str | None = None
        cur_lines: list[str] = []

        def _flush() -> None:
            if cur_header is None:
                return
            if cur_header in managed_sections:
                return
            if cur_header == "features":
                for fl in cur_lines:
                    if not fl.strip().startswith("multi_agent"):
                        existing_features_lines.append(fl)
                return
            preserved_blocks.append((cur_header, list(cur_lines)))

        for raw_line in existing_toml.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("[") and stripped.endswith("]") and not stripped.startswith("[["):
                _flush()
                cur_header = stripped[1:-1].strip()
                cur_lines = []
                continue
            if cur_header is None:
                if stripped.startswith("# Managed by Foundry Guard"):
                    continue
                key_part = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
                if key_part in managed_root_keys:
                    continue
                if stripped or preserved_root_lines:
                    preserved_root_lines.append(raw_line)
            else:
                cur_lines.append(raw_line)
        _flush()

    out_parts = [
        f"# Managed by Foundry Guard (revision {revision})\n"
        f'model = "{model}"\n'
        f'model_provider = "{provider_id}"\n'
        f'model_reasoning_effort = "{reasoning_effort}"\n'
    ]
    if preserved_root_lines:
        clean_root = "\n".join(preserved_root_lines).strip()
        if clean_root:
            out_parts.append(clean_root + "\n")

    out_parts.append(
        f"\n[model_providers.{provider_id}]\n"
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
    if existing_features_lines:
        extra_feat = "\n".join(existing_features_lines).strip()
        if extra_feat:
            out_parts[-1] += extra_feat + "\n"

    for hdr, blk_lines in preserved_blocks:
        body_txt = "\n".join(blk_lines).rstrip()
        out_parts.append(f"\n[{hdr}]\n{body_txt}\n" if body_txt else f"\n[{hdr}]\n")

    return "".join(out_parts)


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
        try:
            os.chmod(backup_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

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
        url += f"?email={urllib.parse.quote(principal_email)}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "FoundryGuard-CLI/6.2.1 (Codex-Governance)",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_codex_profile(
    profile: dict[str, Any],
    home_dir: Path | None = None,
    apply_os_env: bool = True,
) -> dict[str, Any]:
    target_home = home_dir or Path.home()
    env_key = profile.get("env_key", "AZURE_API_KEY")

    # Always capture a full pre-change snapshot before modifying any file or OS env
    snapshot = create_snapshot(target_home, env_key, capture_os_env=apply_os_env)

    config_file = target_home / ".codex" / "config.toml"
    existing_toml = config_file.read_text(encoding="utf-8", errors="ignore") if config_file.exists() else ""
    rendered = render_codex_toml(profile, existing_toml=existing_toml)
    backup_path = write_atomic_config(config_file, rendered)

    api_key = profile.get("api_key")
    updated_shells: list[str] = []

    if api_key:
        system = platform.system()
        if system in ("Darwin", "Linux"):
            for rc_name in SHELL_CANDIDATES:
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
        "snapshot_id": snapshot["snapshot_id"],
        "target_home": str(target_home),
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
    parser = argparse.ArgumentParser(description="Sync or Rollback Codex CLI/App config managed by Foundry Guard")
    parser.add_argument("--server", help="Foundry Guard control plane URL (e.g. http://127.0.0.1:8787)")
    parser.add_argument("--token", default=os.environ.get("FG_SYNC_TOKEN", ""), help="Auth or virtual key token")
    parser.add_argument("--email", help="Optional user email to fetch scoped Codex profile")
    parser.add_argument("--home-dir", help="Override target HOME directory (useful for testing/sandboxes)")
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Safe test mode: write into ./.foundry-guard-data/codex-sandbox and NEVER touch real ~/.codex or launchctl",
    )
    parser.add_argument("--list-backups", action="store_true", help="List available rollback snapshots")
    parser.add_argument("--rollback", action="store_true", help="Rollback Codex config & shell/launchctl env to snapshot")
    parser.add_argument("--snapshot-id", help="Specific snapshot ID to restore when using --rollback (defaults to latest)")
    parser.add_argument("--base-url", help="Direct mode: override base_url without server")
    parser.add_argument("--model", default="gpt-5.4", help="Direct mode: target model deployment")
    parser.add_argument("--reasoning-effort", default="medium", choices=["low", "medium", "high"])
    parser.add_argument("--api-key", help="Direct mode: API key or Virtual Key to persist")
    parser.add_argument("--provider-id", default="foundry-guard")
    parser.add_argument("--no-os-env", action="store_true", help="Skip launchctl/setx OS calls")
    args = parser.parse_args(argv)

    if args.sandbox:
        resolved_home = Path.cwd() / ".foundry-guard-data" / "codex-sandbox"
        apply_os_env = False
    elif args.home_dir:
        resolved_home = Path(args.home_dir)
        apply_os_env = not args.no_os_env
    else:
        resolved_home = Path.home()
        apply_os_env = not args.no_os_env

    if args.list_backups:
        print(json.dumps({"target_home": str(resolved_home), "snapshots": list_snapshots(resolved_home)}, indent=2, ensure_ascii=False))
        return 0

    if args.rollback:
        restored = rollback_snapshot(resolved_home, snapshot_id=args.snapshot_id, apply_os_env=apply_os_env)
        print(json.dumps(restored, indent=2, ensure_ascii=False))
        return 0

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
        parser.error("Provide --server <url>, --base-url <url>, --list-backups, or --rollback")
        return 2

    result = apply_codex_profile(
        profile,
        home_dir=resolved_home,
        apply_os_env=apply_os_env,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
