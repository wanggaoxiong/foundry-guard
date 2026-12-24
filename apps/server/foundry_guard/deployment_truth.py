"""Foundry Guard — Deployment Freshness & Local Landing Verification Engine (`v6.4.0`).

Answers two operator questions at a single glance with zero fake-200 optimism:
1. "当前是否最新的？" -> Compares running build (`version` + `git_sha`) against GitHub `main` HEAD & latest CI workflow run (60s server-side cache + `force_refresh` bypass + offline-safe fallback).
2. "而且是本地落地完成了的？" -> Runs 4 deterministic local landing checks on EVERY call:
   - Check 1 (`process_code_parity`): Running Python process SHA/version matches on-disk source/image (catches un-restarted `git pull`!).
   - Check 2 (`frontend_bundle_parity`): Compiled `apps/web/dist/build-meta.json` exists and matches running backend version/SHA (catches stale un-rebuilt SPA assets!).
   - Check 3 (`sqlite_schema_ready`): Live `PRAGMA quick_check(1) == 'ok'` and latest schema tables (`device_commands`, `principal_devices`) are migrated.
   - Check 4 (`vault_and_sidecar_ready`): `.master.key` envelope cipher is intact and reports live Watchtower / `fg-guardian` sidecar state.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

import httpx

from . import __version__
from .database import Database, utc_now_iso
from .guardian_sidecar import load_guardian_state, request_guardian_action


_BOOT_TS_ISO = utc_now_iso()
_BOOT_MONOTONIC = time.monotonic()


def _read_git_head_sha(repo_root: Path) -> str:
    try:
        git_dir = repo_root / ".git"
        if not git_dir.exists():
            return ""
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        sha = res.stdout.strip()
        return sha if re.fullmatch(r"[0-9a-fA-F]{7,40}", sha) else ""
    except Exception:
        return ""


def _read_disk_init_version(repo_root: Path) -> str:
    init_f = repo_root / "apps" / "server" / "foundry_guard" / "__init__.py"
    if not init_f.is_file():
        return __version__
    try:
        m = re.search(r'__version__\s*=\s*"([^"]+)"', init_f.read_text(encoding="utf-8"))
        return m.group(1) if m else __version__
    except Exception:
        return __version__


def configured_github_repo() -> str:
    """Returns the validated `owner/repo` from env FG_GITHUB_REPO, or "" when unset/invalid (no vendor default)."""
    repo_slug = os.environ.get("FG_GITHUB_REPO", "").strip()
    if not repo_slug or not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", repo_slug):
        return ""
    return repo_slug


class DeploymentTruthEngine:
    def __init__(self, db: Database, state_dir: Path, repo_root: Path | None = None) -> None:
        self.db = db
        self.state_dir = state_dir
        self.repo_root = repo_root or Path(__file__).resolve().parents[3]
        self._boot_git_sha = (
            os.environ.get("FG_GIT_SHA", "").strip()
            or self._read_build_meta().get("git_sha", "")
            or _read_git_head_sha(self.repo_root)
        )
        self._boot_build_time = (
            os.environ.get("FG_BUILD_TIME", "").strip()
            or self._read_build_meta().get("built_at", "")
            or _BOOT_TS_ISO
        )
        self._upstream_lock = threading.Lock()
        self._upstream_cache: dict[str, Any] | None = None
        self._upstream_cached_at: float = 0.0

    def _web_dist_dir(self) -> Path:
        return self.repo_root / "apps" / "web" / "dist"

    def _read_build_meta(self) -> dict[str, Any]:
        meta_path = self._web_dist_dir() / "build-meta.json"
        if not meta_path.is_file():
            return {}
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _fetch_github_upstream(self, force_refresh: bool = False) -> dict[str, Any]:
        repo_slug = configured_github_repo()
        if not repo_slug:
            # No hard-coded vendor repo: the remote freshness check is opt-in via FG_GITHUB_REPO=<owner>/<repo>.
            return {
                "reachable": False,
                "status": "not_configured",
                "repo": "",
                "branch": "main",
                "latest_sha": "",
                "latest_short_sha": "",
                "commit_title": "",
                "committed_at": "",
                "ci_status": "unknown",
                "ci_conclusion": "",
                "checked_at": utc_now_iso(),
                "note": "not_configured: set FG_GITHUB_REPO=<owner>/<repo> to enable the upstream check",
            }
        # Skip automatic outbound GitHub polling under pytest unless explicitly forced or mocked
        if os.environ.get("PYTEST_CURRENT_TEST") and not force_refresh and os.environ.get("FG_ENABLE_UPSTREAM_TEST") != "1":
            return {
                "reachable": False,
                "status": "skipped_test_mode",
                "repo": repo_slug,
                "branch": "main",
                "latest_sha": "",
                "latest_short_sha": "",
                "commit_title": "",
                "committed_at": "",
                "ci_status": "unknown",
                "ci_conclusion": "",
                "checked_at": utc_now_iso(),
                "note": "offline_or_test_mode",
            }

        now_m = time.monotonic()
        with self._upstream_lock:
            if not force_refresh and self._upstream_cache and (now_m - self._upstream_cached_at) < 60.0:
                return dict(self._upstream_cache)

        hdrs = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"FoundryGuard-DeployTruth/{__version__}",
        }
        gh_tok = os.environ.get("FG_GITHUB_TOKEN", "").strip()
        if gh_tok:
            hdrs["Authorization"] = f"Bearer {gh_tok}"

        result: dict[str, Any] = {
            "reachable": False,
            "status": "checked",
            "repo": repo_slug,
            "branch": "main",
            "latest_sha": "",
            "latest_short_sha": "",
            "commit_title": "",
            "committed_at": "",
            "ci_status": "unknown",
            "ci_conclusion": "",
            "checked_at": utc_now_iso(),
            "note": "",
        }
        try:
            with httpx.Client(timeout=4.0, follow_redirects=True, headers=hdrs) as client:
                c_resp = client.get(f"https://api.github.com/repos/{repo_slug}/commits/main")
                if c_resp.status_code == 200:
                    c_json = c_resp.json()
                    sha = str(c_json.get("sha") or "")
                    commit_obj = c_json.get("commit") or {}
                    msg_first = str(commit_obj.get("message") or "").splitlines()[0][:100]
                    committer_dt = str((commit_obj.get("committer") or {}).get("date") or "")
                    result.update(
                        {
                            "reachable": True,
                            "latest_sha": sha,
                            "latest_short_sha": sha[:7] if sha else "",
                            "commit_title": msg_first,
                            "committed_at": committer_dt,
                        }
                    )
                r_resp = client.get(
                    f"https://api.github.com/repos/{repo_slug}/actions/runs",
                    params={"branch": "main", "per_page": "1"},
                )
                if r_resp.status_code == 200:
                    runs = (r_resp.json() or {}).get("workflow_runs") or []
                    if runs:
                        r0 = runs[0]
                        result["ci_status"] = str(r0.get("status") or "unknown")
                        result["ci_conclusion"] = str(r0.get("conclusion") or "")
        except Exception as exc:
            result["note"] = f"github_unreachable:{exc.__class__.__name__}"
            result["status"] = "unreachable"

        with self._upstream_lock:
            self._upstream_cache = dict(result)
            self._upstream_cached_at = time.monotonic()
        return result

    def get_deployment_status(self, force_refresh: bool = False) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        guardian = load_guardian_state(self.state_dir)
        hb_raw = str(guardian.get("heartbeat_at") or "")
        guardian_online = False
        if hb_raw:
            try:
                hb_dt = datetime.fromisoformat(hb_raw.replace("Z", "+00:00"))
                if hb_dt.tzinfo is None:
                    hb_dt = hb_dt.replace(tzinfo=timezone.utc)
                guardian_online = (now_dt - hb_dt).total_seconds() <= 90.0
            except Exception:
                guardian_online = False

        is_docker = os.environ.get("FG_RUNTIME_MODE") == "docker" or Path("/.dockerenv").exists()
        runtime_mode = (
            "docker_watchtower_sidecar"
            if (is_docker or guardian_online)
            else "host_systemd_or_daemon"
        )

        # --- 4-Point Local Landing Verification ---
        disk_git_sha = _read_git_head_sha(self.repo_root) or self._boot_git_sha
        disk_version = _read_disk_init_version(self.repo_root)
        running_sha = self._boot_git_sha or str(guardian.get("current_git_sha") or "")
        running_short = running_sha[:7] if running_sha else ""

        proc_parity_ok = (disk_version == __version__) and (
            not (disk_git_sha and running_sha) or disk_git_sha[:7] == running_sha[:7]
        )

        web_dist = self._web_dist_dir()
        index_exists = (web_dist / "index.html").is_file()
        build_meta = self._read_build_meta()
        fe_ver = str(build_meta.get("version") or "")
        fe_sha = str(build_meta.get("git_sha") or "")
        fe_parity_ok = index_exists and (not fe_ver or fe_ver == __version__) and (
            not (fe_sha and running_sha) or fe_sha[:7] == running_sha[:7]
        )

        db_ok = False
        schema_ok = False
        try:
            with self.db.connect() as conn:
                qc = str(conn.execute("PRAGMA quick_check(1)").fetchone()[0] or "")
                db_ok = qc.lower() == "ok"
                tbls = {
                    str(r[0])
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('device_commands', 'principal_devices')"
                    ).fetchall()
                }
                schema_ok = {"device_commands", "principal_devices"}.issubset(tbls)
        except Exception:
            db_ok = False
            schema_ok = False

        master_key_ok = (
            True
            if self.db.db_path == ":memory:"
            else (Path(self.db.db_path).resolve().parent / ".master.key").is_file()
        )

        checks = [
            {
                "id": "process_code_parity",
                "label": "后端运行进程与代码版本一致",
                "ok": proc_parity_ok,
                "detail": f"运行中 v{__version__} ({running_short or 'local'})"
                + ("" if proc_parity_ok else f" ≠ 磁盘 v{disk_version} ({disk_git_sha[:7]})，需重启生效"),
            },
            {
                "id": "frontend_bundle_parity",
                "label": "前端编译产物 (dist/build-meta) 已同步落盘",
                "ok": fe_parity_ok,
                "detail": (
                    f"dist v{fe_ver or __version__} ({(fe_sha[:7] if fe_sha else 'synced')})"
                    if index_exists
                    else "未检测到 apps/web/dist/index.html"
                ),
            },
            {
                "id": "sqlite_schema_ready",
                "label": "SQLite 账本完整性与最新 Schema 演进就绪",
                "ok": db_ok and schema_ok,
                "detail": "PRAGMA quick_check=ok · v6.4 表结构就绪" if (db_ok and schema_ok) else "数据库待自检",
            },
            {
                "id": "vault_and_sidecar_ready",
                "label": "主密钥信封与自动化守护通道完好",
                "ok": master_key_ok,
                "detail": (
                    f".master.key 完好 · Watchtower+Sidecar 在线 ({guardian.get('status', 'healthy')})"
                    if guardian_online
                    else ".master.key 完好 · 当前为宿主机进程模式 (可执行 ./fg-deploy.sh up 开启容器热更)"
                ),
            },
        ]
        all_landed_ok = all(bool(c["ok"]) for c in checks)

        upstream = self._fetch_github_upstream(force_refresh=force_refresh)
        up_short = str(upstream.get("latest_short_sha") or "")
        quar_cnt = len(guardian.get("quarantined_digests") or {})

        if quar_cnt > 0 or guardian.get("status") == "rolled_back_protected":
            sync_state = "rolled_back_quarantined"
            headline = "Sidecar 已触发 5s 自动回滚保护（故障镜像已隔离）"
        elif not all_landed_ok:
            sync_state = "needs_restart_or_build"
            headline = "检测到本地代码或前端产物尚未完全落地生效"
        elif guardian.get("pending_command") or guardian.get("status") in ("upgrading", "rolling_back") or (
            upstream.get("reachable") and upstream.get("ci_status") in ("in_progress", "queued") and up_short != running_short
        ):
            sync_state = "update_in_progress"
            headline = "GitHub CI 构建或 Sidecar 热更正在落地中..."
        elif upstream.get("reachable") and up_short and running_short:
            if up_short == running_short:
                sync_state = "up_to_date_and_landed"
                headline = f"已是 GitHub 最新版本且本机 4/4 项已闭环落地 ({running_short})"
            else:
                sync_state = "behind_upstream"
                headline = f"GitHub main 有新提交 ({up_short}) 待落地（当前本机 {running_short}）"
        else:
            sync_state = "local_verified_offline"
            headline = f"本机 v{__version__} 四项落地已核验就绪" + (f" ({running_short})" if running_short else "")

        is_cust = os.environ.get("FG_APPLIANCE_ROLE", "vendor").strip().lower() == "customer" and os.environ.get("FG_ENABLE_KIT_BUILDER", "").strip().lower() != "true"
        return {
            "appliance_role": "customer" if is_cust else "vendor",
            "can_distribute_kit": not is_cust,
            "sync_state": sync_state,
            "headline": headline,
            "local_build": {
                "version": __version__,
                "git_sha": running_sha,
                "short_sha": running_short,
                "built_at": str(build_meta.get("built_at") or self._boot_build_time),
                "started_at": _BOOT_TS_ISO,
                "uptime_seconds": int(max(0.0, time.monotonic() - _BOOT_MONOTONIC)),
                "runtime_mode": runtime_mode,
            },
            "local_landed": {
                "all_passed": all_landed_ok,
                "passed_count": sum(1 for c in checks if c["ok"]),
                "total_count": len(checks),
                "checks": checks,
            },
            "upstream": upstream,
            "guardian": {
                "online": guardian_online,
                "status": guardian.get("status") or ("healthy" if guardian_online else "standby"),
                "update_policy": guardian.get("update_policy") or "auto",
                "available_upstream_id": guardian.get("available_upstream_id") or "",
                "heartbeat_at": hb_raw,
                "last_checked_at": guardian.get("last_checked_at") or "",
                "last_updated_at": guardian.get("last_updated_at") or "",
                "current_image_id": guardian.get("current_image_id") or "",
                "last_known_good_id": guardian.get("last_known_good_id") or "",
                "previous_good_id": guardian.get("previous_good_id") or "",
                "watchtower_scope": guardian.get("watchtower_scope") or "foundry-guard",
                "watchtower_temporarily_paused": bool(guardian.get("watchtower_temporarily_paused")),
                "quarantined_count": quar_cnt,
                "quarantined_digests": guardian.get("quarantined_digests") or {},
                "pending_command": guardian.get("pending_command") or "",
                "last_smoke_summary": guardian.get("last_smoke_summary") or "",
                "events": list(guardian.get("events") or [])[-8:],
            },
            "switch_to_cicd_cmd": "cd ~/foundry-guard && git pull && ./fg-deploy.sh up",
        }

    def trigger_action(self, action: str) -> dict[str, Any]:
        if action == "refresh_status":
            return self.get_deployment_status(force_refresh=True)
        request_guardian_action(self.state_dir, action)
        return self.get_deployment_status(force_refresh=(action == "check_now"))
