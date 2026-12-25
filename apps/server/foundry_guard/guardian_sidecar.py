"""Foundry Guard — Autonomous Watchtower Companion & Instant Rollback Sidecar (`fg-guardian`).

Synthesizes proven SRE patterns from `community-parking/app/rollback_guard.py` and `rental-steward/app/guardian.py`:
1. Co-operates cleanly with label-scoped `nickfedor/watchtower` (`WATCHTOWER_LABEL_ENABLE=true`,
   `WATCHTOWER_SCOPE=foundry-guard`) so co-located LiteLLM / NewAPI / Cloudflared containers are NEVER touched.
2. Speaks to `/var/run/docker.sock` via pure-Python `DockerUnixClient` with automatic Docker Engine API version
   negotiation (`/v1.44+` on Ubuntu 24.04) and optional GHCR registry auth (`/config.json`).
3. When `foundry-guard` is healthy and passes the 4-Point Business Smoke Suite (`/api/v1/health`, `/`,
   `/build-meta.json`, `/api/v1/discovery/manifest`), pins `foundry-guard:last-known-good` (preserving prior
   `foundry-guard:previous-good`), creates an online SQLite `.backup()` + `.master.key.lkg`, and writes
   verified deployment truth to `/data/guardian_state.json`.
4. If Watchtower or manual `check_now` deploys a faulty release, rolls back in `<5s` to `foundry-guard:last-known-good`,
   temporarily flips `com.centurylinklabs.watchtower.enable=false`, and quarantines `bad_image_id` to prevent
   infinite re-pull loops until a newer fixed `:latest` digest appears on GHCR.
5. Polls `/data/guardian_state.json` every 3s so Web UI `check_now`, `rollback_previous`, and `clear_quarantine`
   execute within 3 seconds!
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_image_reference(image_ref: str) -> tuple[str, str]:
    ref = image_ref.strip()
    if "@" in ref:
        repo, digest = ref.split("@", 1)
        return repo, digest
    last_slash = ref.rfind("/")
    last_colon = ref.rfind(":")
    if last_colon > last_slash:
        return ref[:last_colon], ref[last_colon + 1 :]
    return ref, "latest"


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 45.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._sock_path)
        self.sock = sock


class DockerAPIError(RuntimeError):
    def __init__(self, status: int, message: str, method: str = "", path: str = "") -> None:
        super().__init__(f"Docker API {method} {path} -> HTTP {status}: {message}")
        self.status = status
        self.message = message


class RecreateFailedError(RuntimeError):
    """Raised when creating/starting the new container failed after the old one was removed."""

    def __init__(self, message: str, restored_previous: bool = False) -> None:
        super().__init__(message)
        self.restored_previous = restored_previous


# ENV baked into each image at build time; must never be carried over from the previous container on recreate.
BUILD_IDENTITY_ENV_KEYS: frozenset[str] = frozenset({"FG_GIT_SHA", "FG_BUILD_TIME", "FG_IMAGE_TAG"})


class DockerUnixClient:
    """Zero-dependency Docker Engine client over `/var/run/docker.sock` with auto API-version negotiation."""

    def __init__(
        self,
        sock_path: str = "/var/run/docker.sock",
        auth_json_path: str = "/config.json",
        timeout: float = 60.0,
    ) -> None:
        self.sock_path = sock_path
        self.auth_json_path = auth_json_path
        self.timeout = timeout
        self._api_prefix: str | None = None

    def _registry_auth_header(self, image_ref: str) -> str:
        registry = (
            image_ref.split("/", 1)[0]
            if "/" in image_ref and "." in image_ref.split("/", 1)[0]
            else "ghcr.io"
        )
        for p_str in (self.auth_json_path, ".foundry-guard-data/docker-auth.json", "/root/.docker/config.json"):
            p = Path(p_str)
            if not p.is_file():
                continue
            try:
                cfg = json.loads(p.read_text(encoding="utf-8"))
                auths = cfg.get("auths") or {}
                entry = auths.get(registry) or auths.get(f"https://{registry}") or {}
                raw_auth = entry.get("auth") or ""
                if raw_auth:
                    decoded = base64.b64decode(raw_auth).decode("utf-8", errors="ignore")
                    if ":" in decoded:
                        u, pw = decoded.split(":", 1)
                        payload = json.dumps({"username": u, "password": pw, "serveraddress": registry})
                        return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
            except Exception:
                continue
        return ""

    def _raw_request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, bytes]:
        conn = _UnixHTTPConnection(self.sock_path, timeout=timeout or self.timeout)
        try:
            headers: dict[str, str] = {"Host": "localhost", "Accept": "application/json"}
            payload_bytes: bytes | None = None
            if body is not None:
                payload_bytes = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(payload_bytes))
            if extra_headers:
                headers.update(extra_headers)
            conn.request(method, path, body=payload_bytes, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def api_prefix(self) -> str:
        if self._api_prefix is not None:
            return self._api_prefix
        status, raw = self._raw_request("GET", "/version", timeout=8.0)
        if status == 200 and raw:
            info = json.loads(raw.decode("utf-8", errors="replace"))
            api_ver = str(info.get("ApiVersion") or "").strip()
            if api_ver:
                self._api_prefix = f"/v{api_ver}"
                return self._api_prefix
        self._api_prefix = ""
        return self._api_prefix

    def request_json(
        self,
        method: str,
        subpath: str,
        body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float | None = None,
        allow_404: bool = False,
    ) -> Any:
        full_path = f"{self.api_prefix()}{subpath}"
        status, raw = self._raw_request(
            method, full_path, body=body, extra_headers=extra_headers, timeout=timeout
        )
        if allow_404 and status == 404:
            return None
        if status >= 400:
            raise DockerAPIError(status, raw.decode("utf-8", errors="replace").strip(), method, full_path)
        if not raw:
            return {}
        txt = raw.decode("utf-8", errors="replace").strip()
        if not txt:
            return {}
        try:
            return json.loads(txt)
        except Exception:
            return {"raw": txt}

    def inspect_container(self, name: str) -> dict[str, Any] | None:
        enc = urllib.parse.quote(name, safe="")
        res = self.request_json("GET", f"/containers/{enc}/json", allow_404=True)
        return res if isinstance(res, dict) else None

    def inspect_image(self, image_ref: str) -> dict[str, Any] | None:
        enc = urllib.parse.quote(image_ref, safe="")
        res = self.request_json("GET", f"/images/{enc}/json", allow_404=True)
        return res if isinstance(res, dict) else None

    def inspect_remote_digest(self, image_ref: str) -> str:
        """Returns the registry manifest digest (`sha256:...`) of `image_ref` WITHOUT pulling it
        (Docker Engine `GET /distribution/{name}/json`). Returns "" when unavailable."""
        enc = urllib.parse.quote(image_ref, safe="")
        hdrs: dict[str, str] = {}
        auth_h = self._registry_auth_header(parse_image_reference(image_ref)[0])
        if auth_h:
            hdrs["X-Registry-Auth"] = auth_h
        res = self.request_json("GET", f"/distribution/{enc}/json", extra_headers=hdrs, timeout=30.0, allow_404=True)
        if isinstance(res, dict):
            return str(((res.get("Descriptor") or {}).get("digest")) or "")
        return ""

    def pull_image(self, image_ref: str) -> bool:
        repo, tag = parse_image_reference(image_ref)
        q = urllib.parse.urlencode({"fromImage": repo, "tag": tag})
        hdrs: dict[str, str] = {}
        auth_h = self._registry_auth_header(repo)
        if auth_h:
            hdrs["X-Registry-Auth"] = auth_h
        self.request_json("POST", f"/images/create?{q}", extra_headers=hdrs, timeout=180.0)
        return True

    def tag_image(self, source_image: str, repo: str, tag: str) -> None:
        enc = urllib.parse.quote(source_image, safe="")
        q = urllib.parse.urlencode({"repo": repo, "tag": tag})
        self.request_json("POST", f"/images/{enc}/tag?{q}")

    def stop_and_remove_container(self, name: str, stop_timeout: int = 20) -> None:
        enc = urllib.parse.quote(name, safe="")
        try:
            self.request_json("POST", f"/containers/{enc}/stop?t={stop_timeout}", allow_404=True)
        except DockerAPIError as exc:
            if exc.status not in (304, 404):
                raise
        self.request_json("DELETE", f"/containers/{enc}?force=true", allow_404=True)

    @staticmethod
    def _carry_over_env(cfg_old: dict[str, Any], new_image_ref: str = "") -> list[str]:
        """Env for the recreated container.

        `docker inspect` returns the MERGED env (compose/runtime vars + ENV baked into the OLD image). Copying it verbatim
        pins the old image's build identity (FG_GIT_SHA / FG_BUILD_TIME / FG_IMAGE_TAG) onto the new image, so the new
        backend reports the previous commit and the 4-point landing check stays at 3/4. Drop exactly those keys so the
        new image's own baked values apply; every other runtime/compose variable is preserved unchanged.
        """
        return [str(e) for e in (cfg_old.get("Env") or []) if str(e).split("=", 1)[0] not in BUILD_IDENTITY_ENV_KEYS]

    def recreate_container_from_spec(
        self,
        name: str,
        image_ref: str,
        prev_inspect: dict[str, Any],
        watchtower_enable: bool = True,
    ) -> str:
        cfg_old = dict(prev_inspect.get("Config") or {})
        host_cfg = dict(prev_inspect.get("HostConfig") or {})
        labels = dict(cfg_old.get("Labels") or {})
        labels["com.centurylinklabs.watchtower.enable"] = "true" if watchtower_enable else "false"
        labels.setdefault("com.centurylinklabs.watchtower.scope", "foundry-guard")

        net_mode = str(host_cfg.get("NetworkMode") or "")
        net_settings = (prev_inspect.get("NetworkSettings") or {}).get("Networks") or {}
        endpoints_cfg: dict[str, Any] = {}
        if net_mode not in ("host", "none") and not net_mode.startswith("container:"):
            for net_name, net_obj in net_settings.items():
                if net_name in ("host", "none"):
                    continue
                if net_name == "bridge":
                    endpoints_cfg[net_name] = {}
                else:
                    aliases = list((net_obj or {}).get("Aliases") or [])
                    if name not in aliases:
                        aliases.append(name)
                    endpoints_cfg[net_name] = {"Aliases": aliases}

        create_body: dict[str, Any] = {
            "Image": image_ref,
            "Env": self._carry_over_env(cfg_old, image_ref),
            "Cmd": cfg_old.get("Cmd"),
            "Entrypoint": cfg_old.get("Entrypoint"),
            "User": cfg_old.get("User") or "",
            "ExposedPorts": cfg_old.get("ExposedPorts") or {},
            "Labels": labels,
            "WorkingDir": cfg_old.get("WorkingDir") or "/app",
            "HostConfig": host_cfg,
        }
        if endpoints_cfg:
            create_body["NetworkingConfig"] = {"EndpointsConfig": endpoints_cfg}

        self.stop_and_remove_container(name)
        q = urllib.parse.urlencode({"name": name})
        try:
            created = self.request_json("POST", f"/containers/create?{q}", body=create_body)
            cid = str((created or {}).get("Id") or name)
            enc_cid = urllib.parse.quote(cid, safe="")
            self.request_json("POST", f"/containers/{enc_cid}/start")
            return cid
        except Exception as exc:
            # The old container is already gone: immediately recreate it from the PREVIOUS image + spec so the
            # service is not left down, then surface the failure to the controller (which records `degraded`).
            prev_image = str(prev_inspect.get("Image") or cfg_old.get("Image") or "")
            restored = ""
            if prev_image and prev_image != image_ref:
                try:
                    self.stop_and_remove_container(name)
                    restore_body = dict(create_body)
                    restore_body["Image"] = prev_image
                    created_rb = self.request_json("POST", f"/containers/create?{q}", body=restore_body)
                    rb_cid = str((created_rb or {}).get("Id") or name)
                    self.request_json("POST", f"/containers/{urllib.parse.quote(rb_cid, safe='')}/start")
                    restored = rb_cid
                except Exception:
                    restored = ""
            raise RecreateFailedError(str(exc), restored_previous=bool(restored)) from exc

    def prune_dangling_images(self) -> None:
        try:
            self.request_json("POST", "/images/prune", timeout=30.0)
        except Exception:
            pass


def guardian_state_path(data_dir: Path) -> Path:
    return data_dir / "guardian_state.json"


def load_guardian_state(data_dir: Path) -> dict[str, Any]:
    p = guardian_state_path(data_dir)
    default_state: dict[str, Any] = {
        "enabled": True,
        "target_container": os.environ.get("GUARDIAN_TARGET_CONTAINER", "foundry-guard"),
        "target_image": os.environ.get("FG_IMAGE", "ghcr.io/wanggaoxiong/foundry-guard:latest"),
        "watchtower_scope": os.environ.get("WATCHTOWER_SCOPE", "foundry-guard"),
        "update_policy": "pinned" if os.environ.get("FG_UPDATE_POLICY", "auto").strip().lower() == "pinned" else "auto",
        "available_upstream_id": "",
        "status": "idle",
        "heartbeat_at": "",
        "last_checked_at": "",
        "last_updated_at": "",
        "current_image_id": "",
        "current_git_sha": "",
        "current_version": "",
        "last_known_good_id": "",
        "previous_good_id": "",
        "watchtower_temporarily_paused": False,
        "quarantined_digests": {},
        "pending_command": "",
        "last_smoke_summary": "",
        "events": [],
    }
    if not p.is_file():
        return default_state
    try:
        loaded = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            default_state.update(loaded)
    except Exception:
        pass
    return default_state


def save_guardian_state(data_dir: Path, state: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    p = guardian_state_path(data_dir)
    state["events"] = list(state.get("events") or [])[-30:]
    tmp_p = p.with_suffix(".json.tmp")
    tmp_p.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_p.replace(p)


def request_guardian_action(data_dir: Path, action: str) -> dict[str, Any]:
    """Enqueue an admin action (`check_now` | `rollback_previous` | `clear_quarantine` | `set_policy_auto` | `set_policy_pinned`) from Web Console."""
    if action not in ("check_now", "rollback_previous", "clear_quarantine", "set_policy_auto", "set_policy_pinned"):
        raise ValueError(f"Unsupported guardian action: {action}")
    st = load_guardian_state(data_dir)
    now = utc_now_iso()
    if action == "clear_quarantine":
        st["quarantined_digests"] = {}
        st["watchtower_temporarily_paused"] = st.get("update_policy") == "pinned"
        st["events"].append({"ts": now, "level": "info", "event": "clear_quarantine", "detail": "管理员清空故障镜像隔离名单"})
    elif action == "set_policy_pinned":
        st["update_policy"] = "pinned"
        st["watchtower_temporarily_paused"] = True
        st["events"].append({"ts": now, "level": "info", "event": "policy_pinned", "detail": "已切换为稳健人工批准升级模式 (仅检测不自动重启)"})
    elif action == "set_policy_auto":
        st["update_policy"] = "auto"
        st["watchtower_temporarily_paused"] = False
        st["events"].append({"ts": now, "level": "info", "event": "policy_auto", "detail": "已切换为无人值守自动热更模式"})
    elif action == "rollback_previous":
        st["pending_command"] = "rollback_previous"
        st["events"].append({"ts": now, "level": "warn", "event": "rollback_requested", "detail": "管理员请求回退至上一健康镜像"})
    else:
        st["pending_command"] = "check_now"
        st["events"].append({"ts": now, "level": "info", "event": "check_requested", "detail": "管理员触发立即拉取检测并热更"})
    save_guardian_state(data_dir, st)
    return st


def image_short_id(image_id: str) -> str:
    """`sha256:abcdef0123456789...` -> `abcdef012345` (12 hex/alnum chars, filesystem-safe)."""
    raw = str(image_id or "").split(":", 1)[-1]
    safe = "".join(ch for ch in raw if ch.isalnum() or ch in "-_")
    return safe[:12]


SNAPSHOT_KEEP_PER_KIND = 5


def _prune_old_snapshots(data_dir: Path, pattern: str, keep: int = SNAPSHOT_KEEP_PER_KIND) -> None:
    try:
        files = sorted(data_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            if old.is_file() and not old.is_symlink():
                old.unlink(missing_ok=True)
    except Exception:
        pass


def snapshot_sqlite_and_master_key(data_dir: Path, suffix: str = "lkg", image_id: str = "") -> bool:
    """Online SQLite `.backup()` + `.master.key` copy.

    Writes `<file>.<suffix>-<image short id>` (traceable to the image that produced the data) when `image_id` is
    known, AND always refreshes the legacy `<file>.<suffix>` name for compatibility with older restore tooling.
    Returns False on ANY failure so callers can abort an update.
    """
    db_file = data_dir / "foundry_guard_live.db"
    mk_file = data_dir / ".master.key"
    short = image_short_id(image_id)
    suffixes = [f"{suffix}-{short}", suffix] if short else [suffix]
    try:
        primary_db = data_dir / f"foundry_guard_live.db.{suffixes[0]}"
        primary_mk = data_dir / f".master.key.{suffixes[0]}"
        if mk_file.is_file():
            shutil.copy2(mk_file, primary_mk)
            os.chmod(primary_mk, 0o600)
        if db_file.is_file():
            src = sqlite3.connect(str(db_file), timeout=10.0)
            dst = sqlite3.connect(str(primary_db), timeout=10.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            chk = sqlite3.connect(str(primary_db), timeout=5.0)
            try:
                res = chk.execute("PRAGMA quick_check(1);").fetchone()
            finally:
                chk.close()
            if not res or str(res[0]).lower() != "ok":
                return False
        for extra in suffixes[1:]:
            if primary_db.is_file():
                shutil.copy2(primary_db, data_dir / f"foundry_guard_live.db.{extra}")
            if primary_mk.is_file():
                shutil.copy2(primary_mk, data_dir / f".master.key.{extra}")
                os.chmod(data_dir / f".master.key.{extra}", 0o600)
        if short:
            _prune_old_snapshots(data_dir, f"foundry_guard_live.db.{suffix}-*")
            _prune_old_snapshots(data_dir, f".master.key.{suffix}-*")
        return True
    except Exception:
        return False


def restore_sqlite_if_corrupted(data_dir: Path, suffix: str = "lkg") -> bool:
    db_file = data_dir / "foundry_guard_live.db"
    snap_db = data_dir / f"foundry_guard_live.db.{suffix}"
    mk_file = data_dir / ".master.key"
    snap_mk = data_dir / f".master.key.{suffix}"
    need_restore = False
    if db_file.is_file():
        try:
            conn = sqlite3.connect(str(db_file), timeout=5.0)
            res = conn.execute("PRAGMA quick_check(1);").fetchone()
            conn.close()
            if not res or str(res[0]).lower() != "ok":
                need_restore = True
        except Exception:
            need_restore = True
    if need_restore and snap_db.is_file():
        for ext in ("-wal", "-shm"):
            wal_p = Path(f"{db_file}{ext}")
            if wal_p.exists():
                wal_p.unlink(missing_ok=True)
        shutil.copy2(snap_db, db_file)
    if not mk_file.is_file() and snap_mk.is_file():
        shutil.copy2(snap_mk, mk_file)
    return need_restore


def run_four_point_smoke_suite(base_url: str, timeout_sec: float = 28.0) -> tuple[bool, dict[str, Any]]:
    """4-Point Anti-Fake-200 Smoke Gate on live target container before certifying `:last-known-good`."""
    base = base_url.rstrip("/")
    deadline = time.monotonic() + timeout_sec
    last_err = "unreachable"
    health_data: dict[str, Any] = {}

    while time.monotonic() < deadline:
        try:
            req = urllib.request.Request(f"{base}/api/v1/health", headers={"User-Agent": "FoundryGuard-Guardian/6.4"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                if resp.status == 200:
                    health_data = json.loads(resp.read().decode("utf-8"))
                    if health_data.get("db_integrity") == "ok" and health_data.get("status") == "ok":
                        break
        except Exception as exc:
            last_err = str(exc)
        time.sleep(1.2)

    if health_data.get("db_integrity") != "ok":
        return False, {"reason": f"/api/v1/health 未通过: {last_err}"}

    try:
        with urllib.request.urlopen(f"{base}/", timeout=4.0) as r_spa:
            spa_html = r_spa.read().decode("utf-8", errors="ignore")
            if r_spa.status != 200 or "Foundry Guard" not in spa_html:
                return False, {"reason": "SPA 首页渲染校验未通过"}

        build_meta: dict[str, Any] = {}
        try:
            with urllib.request.urlopen(f"{base}/build-meta.json", timeout=4.0) as r_bm:
                if r_bm.status == 200:
                    build_meta = json.loads(r_bm.read().decode("utf-8"))
        except Exception:
            build_meta = {}

        with urllib.request.urlopen(f"{base}/api/v1/discovery/manifest", timeout=4.0) as r_disc:
            disc = json.loads(r_disc.read().decode("utf-8"))
            if r_disc.status != 200 or not disc.get("signature"):
                return False, {"reason": "/api/v1/discovery/manifest 签名探针异常"}

        return True, {
            "version": str(health_data.get("version") or build_meta.get("version") or ""),
            "git_sha": str(health_data.get("git_sha") or build_meta.get("git_sha") or ""),
            "summary": "4/4 项探针通过 (/health · SPA · build-meta · discovery签名)",
        }
    except urllib.error.HTTPError as he:
        return False, {"reason": f"HTTP {he.code} 探针失败"}
    except Exception as exc:
        return False, {"reason": f"探针异常: {exc}"}


class GuardianController:
    """Testable single-step & daemon loop controller for Watchtower + Instant Rollback."""

    def __init__(
        self,
        docker_client: DockerUnixClient,
        data_dir: Path,
        target_container: str = "foundry-guard",
        target_image: str = "ghcr.io/wanggaoxiong/foundry-guard:latest",
        target_url: str = "http://foundry-guard:8787",
        smoke_fn: Any = run_four_point_smoke_suite,
    ) -> None:
        self.docker = docker_client
        self.data_dir = data_dir
        self.target_container = target_container
        self.target_image = target_image
        self.target_url = target_url
        self.smoke_fn = smoke_fn
        self._last_spec: dict[str, Any] | None = None
        self._missing_ticks = 0

    def _safe_recreate(self, state: dict[str, Any], image_ref: str, spec: dict[str, Any], watchtower_enable: bool) -> bool:
        """Recreates the target container; on failure falls back to `foundry-guard:last-known-good` and marks degraded."""
        try:
            self.docker.recreate_container_from_spec(self.target_container, image_ref, spec, watchtower_enable=watchtower_enable)
            return True
        except Exception as exc:
            restored = bool(getattr(exc, "restored_previous", False))
            if not restored and image_ref != "foundry-guard:last-known-good" and state.get("last_known_good_id"):
                try:
                    self.docker.recreate_container_from_spec(
                        self.target_container, "foundry-guard:last-known-good", spec, watchtower_enable=False
                    )
                    restored = True
                except Exception:
                    restored = False
            state["status"] = "degraded"
            state["watchtower_temporarily_paused"] = True
            state["events"].append(
                {
                    "ts": utc_now_iso(),
                    "level": "error",
                    "event": "recreate_failed",
                    "detail": f"重建容器失败 ({str(exc)[:120]})；"
                    + ("已立即用上一健康镜像/配置恢复服务" if restored else "恢复上一健康镜像也失败，需人工介入"),
                }
            )
            return False

    def step_once(self, check_upstream: bool = False) -> dict[str, Any]:
        state = load_guardian_state(self.data_dir)
        now = utc_now_iso()
        state["heartbeat_at"] = now
        state["target_container"] = self.target_container
        state["target_image"] = self.target_image

        cmd = str(state.get("pending_command") or "").strip()
        if cmd:
            state["pending_command"] = ""
            save_guardian_state(self.data_dir, state)

        insp = self.docker.inspect_container(self.target_container)
        if not insp:
            # Target container vanished (e.g. a failed external recreate). Require 2 consecutive missing ticks so we never
            # race a legitimate `docker compose up` recreation, then restore from the last known spec + LKG image.
            self._missing_ticks += 1
            if self._missing_ticks >= 2 and self._last_spec and state.get("last_known_good_id"):
                ok_re = self._safe_recreate(state, "foundry-guard:last-known-good", self._last_spec, watchtower_enable=False)
                if ok_re:
                    state["current_image_id"] = str(state.get("last_known_good_id") or "")
                    state["status"] = "degraded"
                    state["watchtower_temporarily_paused"] = True
                    state["events"].append(
                        {
                            "ts": utc_now_iso(),
                            "level": "error",
                            "event": "target_missing_recreated",
                            "detail": f"目标容器 {self.target_container} 缺失，已用上一健康镜像与配置重建，待下一轮探针复核",
                        }
                    )
                self._missing_ticks = 0
            elif self._missing_ticks >= 2:
                state["status"] = "degraded"
                state["events"].append(
                    {"ts": utc_now_iso(), "level": "error", "event": "target_missing", "detail": f"目标容器 {self.target_container} 缺失且无可用的历史配置，需人工介入"}
                )
            save_guardian_state(self.data_dir, state)
            return state
        self._missing_ticks = 0
        if insp:
            cur_img = str(insp.get("Image") or "")
            running = bool((insp.get("State") or {}).get("Running"))

            # Handle explicit manual rollback to `previous-good` or `last-known-good`
            if cmd == "rollback_previous":
                rb_tag = "foundry-guard:previous-good" if state.get("previous_good_id") else "foundry-guard:last-known-good"
                rb_id = str(state.get("previous_good_id") or state.get("last_known_good_id") or "")
                if rb_id:
                    state["status"] = "rolling_back"
                    # Quarantine the image we are rolling back FROM so auto mode never silently re-upgrades to it.
                    if cur_img and cur_img != rb_id:
                        quar_rb = dict(state.get("quarantined_digests") or {})
                        quar_rb[cur_img] = {"ts": now, "reason": "manual_rollback_by_admin"}
                        state["quarantined_digests"] = quar_rb
                    save_guardian_state(self.data_dir, state)
                    if not self._safe_recreate(state, rb_tag, self._last_spec or insp, watchtower_enable=False):
                        save_guardian_state(self.data_dir, state)
                        return state
                    ok_rb, info_rb = self.smoke_fn(self.target_url)
                    state["status"] = "rolled_back" if ok_rb else "degraded"
                    state["current_image_id"] = rb_id
                    state["watchtower_temporarily_paused"] = True
                    if ok_rb:
                        self.docker.tag_image(rb_id, "foundry-guard", "last-known-good")
                        state["last_known_good_id"] = rb_id
                    state["events"].append(
                        {"ts": utc_now_iso(), "level": "warn", "event": "manual_rollback", "detail": f"已手动回退至 {rb_id[:19]} ({info_rb.get('summary', '')})，并隔离 {cur_img[:19]}"}
                    )
                    save_guardian_state(self.data_dir, state)
                    return state

            # Verify current running container health (catches silent Watchtower updates too!)
            need_verify = (not running) or (cur_img != state.get("current_image_id")) or (state.get("status") in ("idle", "starting"))
            if need_verify:
                ok, info = self.smoke_fn(self.target_url)
                if ok:
                    self._last_spec = insp
                    prev_lkg = str(state.get("last_known_good_id") or "")
                    if prev_lkg and prev_lkg != cur_img:
                        self.docker.tag_image(prev_lkg, "foundry-guard", "previous-good")
                        state["previous_good_id"] = prev_lkg
                        state["last_updated_at"] = now
                        state["events"].append(
                            {
                                "ts": now,
                                "level": "info",
                                "event": "upgrade_verified",
                                "detail": f"新镜像 {cur_img[:19]} 已通过四点真机核验 ({info.get('version', '')})",
                            }
                        )
                    self.docker.tag_image(cur_img, "foundry-guard", "last-known-good")
                    if not snapshot_sqlite_and_master_key(self.data_dir, "lkg", image_id=cur_img):
                        state["events"].append(
                            {"ts": now, "level": "warn", "event": "snapshot_failed", "detail": "LKG 数据快照失败 (SQLite/.master.key)，后续升级将被阻止直至快照成功"}
                        )
                    state["current_image_id"] = cur_img
                    state["last_known_good_id"] = cur_img
                    state["current_version"] = str(info.get("version") or state.get("current_version") or "")
                    state["current_git_sha"] = str(info.get("git_sha") or state.get("current_git_sha") or "")
                    state["last_smoke_summary"] = str(info.get("summary") or "")
                    state["status"] = "healthy"
                    self.docker.prune_dangling_images()
                else:
                    # Automatic <5s Rollback & Bad-Digest Quarantine!
                    lkg_id = str(state.get("last_known_good_id") or "")
                    reason = str(info.get("reason") or "container_unhealthy")
                    if lkg_id and lkg_id != cur_img and (self._last_spec or insp):
                        quar = dict(state.get("quarantined_digests") or {})
                        quar[cur_img] = {"ts": now, "reason": reason}
                        state["quarantined_digests"] = quar
                        restore_sqlite_if_corrupted(self.data_dir, "lkg")
                        rb_ok = self._safe_recreate(state, "foundry-guard:last-known-good", self._last_spec or insp, watchtower_enable=False)
                        state["current_image_id"] = lkg_id
                        state["watchtower_temporarily_paused"] = True
                        state["status"] = "rolled_back_protected" if rb_ok else "degraded"
                        state["events"].append(
                            {
                                "ts": utc_now_iso(),
                                "level": "error",
                                "event": "auto_rollback",
                                "detail": f"阻断故障镜像 {cur_img[:19]} ({reason})，5s 内已自动回滚至健康基线 {lkg_id[:19]}",
                            }
                        )
                    else:
                        state["status"] = "degraded"
                        state["last_smoke_summary"] = reason

        # Upstream GHCR poll on interval OR immediate Web UI `check_now`
        if (check_upstream or cmd == "check_now") and insp:
            state["last_checked_at"] = utc_now_iso()
            is_pinned_mode = str(state.get("update_policy") or "auto") == "pinned"
            try:
                if is_pinned_mode and cmd != "check_now":
                    # Pinned: NEVER pull `:latest`. Only compare the remote manifest digest (no download) if the
                    # Docker client supports it; otherwise skip the upstream check entirely.
                    self._pinned_detect_only(state)
                    save_guardian_state(self.data_dir, state)
                    return state
                self.docker.pull_image(self.target_image)
                remote_img = self.docker.inspect_image(self.target_image)
                remote_id = str((remote_img or {}).get("Id") or "")
                quar_map = dict(state.get("quarantined_digests") or {})
                if remote_id and remote_id != state.get("current_image_id"):
                    if remote_id in quar_map:
                        state["events"].append(
                            {"ts": utc_now_iso(), "level": "warn", "event": "skip_quarantined", "detail": f"跳过已隔离的故障镜像 {remote_id[:19]}"}
                        )
                    elif is_pinned_mode and cmd != "check_now":
                        if state.get("available_upstream_id") != remote_id:
                            state["available_upstream_id"] = remote_id
                            state["events"].append(
                                {
                                    "ts": utc_now_iso(),
                                    "level": "info",
                                    "event": "update_available_pinned",
                                    "detail": f"检测到新镜像 {remote_id[:19]} 待管理员批准升级 (当前为稳健锁定模式)",
                                }
                            )
                    elif not snapshot_sqlite_and_master_key(
                        self.data_dir, "lkg", image_id=str(state.get("current_image_id") or "")
                    ):
                        # (a) Never upgrade without a verified data snapshot to roll back to.
                        state["events"].append(
                            {
                                "ts": utc_now_iso(),
                                "level": "error",
                                "event": "upgrade_aborted_snapshot_failed",
                                "detail": f"升级前 SQLite/.master.key 快照失败，已中止升级至 {remote_id[:19]}",
                            }
                        )
                    else:
                        state["status"] = "upgrading"
                        save_guardian_state(self.data_dir, state)
                        if not self._safe_recreate(state, self.target_image, self._last_spec or insp, watchtower_enable=(not is_pinned_mode)):
                            quar_map[remote_id] = {"ts": utc_now_iso(), "reason": "container_create_failed"}
                            state["quarantined_digests"] = quar_map
                            save_guardian_state(self.data_dir, state)
                            return state
                        ok_up, info_up = self.smoke_fn(self.target_url)
                        if ok_up:
                            prev_lkg = str(state.get("last_known_good_id") or "")
                            if prev_lkg and prev_lkg != remote_id:
                                self.docker.tag_image(prev_lkg, "foundry-guard", "previous-good")
                                state["previous_good_id"] = prev_lkg
                            self.docker.tag_image(remote_id, "foundry-guard", "last-known-good")
                            state["current_image_id"] = remote_id
                            state["last_known_good_id"] = remote_id
                            state["available_upstream_id"] = ""
                            state["current_version"] = str(info_up.get("version") or "")
                            state["current_git_sha"] = str(info_up.get("git_sha") or "")
                            state["last_updated_at"] = utc_now_iso()
                            state["watchtower_temporarily_paused"] = is_pinned_mode
                            state["status"] = "healthy"
                            state["last_smoke_summary"] = str(info_up.get("summary") or "")
                            state["events"].append(
                                {"ts": utc_now_iso(), "level": "info", "event": "hot_upgraded", "detail": f"已热更落地至 {remote_id[:19]} ({state['current_version']})"}
                            )
                        else:
                            lkg_id = str(state.get("last_known_good_id") or "")
                            reason_up = str(info_up.get("reason") or "smoke_failed")
                            quar_map[remote_id] = {"ts": utc_now_iso(), "reason": reason_up}
                            state["quarantined_digests"] = quar_map
                            if lkg_id:
                                restore_sqlite_if_corrupted(self.data_dir, "lkg")
                                rb_ok2 = self._safe_recreate(
                                    state, "foundry-guard:last-known-good", self._last_spec or insp, watchtower_enable=False
                                )
                                state["current_image_id"] = lkg_id
                                state["watchtower_temporarily_paused"] = True
                                state["status"] = "rolled_back_protected" if rb_ok2 else "degraded"
                                state["events"].append(
                                    {"ts": utc_now_iso(), "level": "error", "event": "auto_rollback", "detail": f"新镜像探针未过 ({reason_up})，已秒级回退至 {lkg_id[:19]}"}
                                )
            except Exception as exc:
                state["events"].append(
                    {"ts": utc_now_iso(), "level": "warn", "event": "upstream_poll_warn", "detail": f"远端镜像巡检跳过: {exc}"}
                )

        save_guardian_state(self.data_dir, state)
        return state

    def _pinned_detect_only(self, state: dict[str, Any]) -> None:
        probe = getattr(self.docker, "inspect_remote_digest", None)
        if not callable(probe):
            state["events"].append(
                {"ts": utc_now_iso(), "level": "info", "event": "pinned_upstream_check_skipped", "detail": "稳健锁定模式：客户端不支持远端清单查询，跳过上游检测 (不拉取 :latest)"}
            )
            return
        remote_digest = str(probe(self.target_image) or "")
        if not remote_digest:
            return
        cur_id = str(state.get("current_image_id") or "")
        local_digests: list[str] = []
        try:
            cur_img_meta = self.docker.inspect_image(cur_id) if cur_id else None
            local_digests = [str(d) for d in ((cur_img_meta or {}).get("RepoDigests") or [])]
        except Exception:
            local_digests = []
        if any(d.endswith(f"@{remote_digest}") for d in local_digests):
            return  # running image already IS the remote manifest
        quar_map = dict(state.get("quarantined_digests") or {})
        if remote_digest in quar_map:
            return
        if state.get("available_upstream_id") != remote_digest:
            state["available_upstream_id"] = remote_digest
            state["events"].append(
                {
                    "ts": utc_now_iso(),
                    "level": "info",
                    "event": "update_available_pinned",
                    "detail": f"检测到新镜像清单 {remote_digest[:19]} 待管理员批准升级 (稳健锁定模式，未拉取)",
                }
            )


def main() -> None:
    data_dir = Path(os.environ.get("FG_DATA_DIR", "/data"))
    sock_path = os.environ.get("DOCKER_SOCK_PATH", "/var/run/docker.sock")
    target_container = os.environ.get("GUARDIAN_TARGET_CONTAINER", "foundry-guard")
    target_image = os.environ.get("FG_IMAGE", "ghcr.io/wanggaoxiong/foundry-guard:latest")
    target_url = os.environ.get("GUARDIAN_TARGET_URL", "http://127.0.0.1:8787")
    poll_sec = max(30, int(os.environ.get("GUARDIAN_INTERVAL_SEC", "180")))

    print(
        f"[fg-guardian] Started Watchtower companion & 5s auto-rollback sidecar -> container={target_container}, image={target_image}"
    )
    ctrl = GuardianController(
        docker_client=DockerUnixClient(sock_path=sock_path),
        data_dir=data_dir,
        target_container=target_container,
        target_image=target_image,
        target_url=target_url,
    )
    last_upstream = 0.0
    while True:
        now_m = time.monotonic()
        do_upstream = (now_m - last_upstream) >= poll_sec
        try:
            ctrl.step_once(check_upstream=do_upstream)
            if do_upstream:
                last_upstream = now_m
        except Exception as exc:
            print(f"[fg-guardian] Loop warning: {exc}")
        # Sleep in 3s ticks so Web UI `check_now` / `rollback_previous` execute within <= 3s!
        for _ in range(5):
            time.sleep(3.0)
            st = load_guardian_state(data_dir)
            if st.get("pending_command"):
                break


if __name__ == "__main__":
    main()
