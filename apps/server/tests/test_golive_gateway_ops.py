"""Go-live hardening regression suite (gateway sync ownership, credential read-only path, key rotation honesty,
inventory collisions, guardian sidecar recovery, deterministic appliance kit, config-vault rollback safety).

Fakes are self-contained (minimal copies of the patterns used in test_foundry_guard_e2e.py)."""

from __future__ import annotations

import io
import json
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from foundry_guard.main import create_app


# ---------------------------------------------------------------------------------------------------------------
# Shared fixtures & helpers
# ---------------------------------------------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("FG_AZURE_MODE", "twin")
    monkeypatch.delenv("FG_PORT", raising=False)
    monkeypatch.delenv("FG_RUNTIME_MODE", raising=False)
    db_file = tmp_path / "test_golive.db"
    app = create_app(db_path=str(db_file))
    return TestClient(app)


class _MockServer:
    """Tiny threaded HTTP server whose behaviour is a single `route(method, path, query, body, headers)` callable."""

    def __init__(self, route: Callable[[str, str, dict[str, list[str]], dict[str, Any], dict[str, str]], tuple[int, Any]]) -> None:
        outer = self

        class _H(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return None

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    body = {}
                parsed = urlparse(self.path)
                status, payload = outer.route(method, parsed.path, parse_qs(parsed.query), body, dict(self.headers.items()))
                data = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                extra = outer.extra_headers.pop(0) if outer.extra_headers else {}
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def do_PUT(self) -> None:
                self._handle("PUT")

            def do_DELETE(self) -> None:
                self._handle("DELETE")

        self.route = route
        self.extra_headers: list[dict[str, str]] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._th = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_MockServer":
        self._th.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _insert_gateway_node(
    db: Any,
    node_id: str,
    engine: str,
    port: int,
    endpoint: str,
    *,
    action: str = "provisioned",
    target_type: str = "local",
    archived_at: str = "",
    admin_key: str = "sk-fg-admin-golive-0001",
) -> None:
    with db.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO gateway_nodes (
                id, name, engine, target_type, host, os_family, port, endpoint, action,
                skipped_install, detected_version, synced_models_count, last_checked_at,
                upstream_mode, upstream_resource_name, upstream_resources_json, upstream_region, fg_bridge_url, archived_at
            ) VALUES (?, ?, ?, ?, 'localhost', 'linux', ?, ?, ?, 0, 'v1-test', 0, '2026-12-24T00:00:00Z',
                      'fg_bridge', '', '[]', 'multi-region', '', ?)
            """,
            (node_id, f"{engine.upper()}-TEST", engine, target_type, port, endpoint, action, archived_at),
        )
        conn.execute(
            "INSERT OR REPLACE INTO gateway_node_credentials (node_id, admin_key, callback_url) VALUES (?, ?, '')",
            (node_id, db.encrypt_secret(admin_key)),
        )


class _FakeLiteLLM:
    def __init__(self, bridge_root: str) -> None:
        self.models: list[dict[str, Any]] = [
            {
                "model_name": "customer-own-gpt",
                "model_info": {"id": "cust-foreign-1"},
                "litellm_params": {"model": "azure/customer", "api_base": "https://customer-prod.openai.azure.com"},
            },
            {
                "model_name": "old-fg-model",
                "model_info": {"id": "fg-managed-1", "fg_managed": True, "managed_by": "foundry-guard"},
                "litellm_params": {"model": "openai/old-fg-model", "api_base": "http://somewhere/v1"},
            },
            {
                # Legacy (pre-marker) FG entry pointing at this node's FG bridge
                "model_name": "legacy-fg-model",
                "model_info": {"id": "fg-legacy-1"},
                "litellm_params": {"model": "openai/legacy", "api_base": f"{bridge_root}/res/old-res/v1"},
            },
        ]
        self.deleted: list[str] = []
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.calls: list[str] = []

    def route(self, method: str, path: str, q: dict[str, list[str]], body: dict[str, Any], _h: dict[str, str]) -> tuple[int, Any]:
        self.calls.append(f"{method} {path}")
        if method == "GET" and path == "/model/info":
            return 200, {"data": self.models}
        if method == "POST" and path == "/model/delete":
            self.deleted.append(str(body.get("id")))
            self.models = [m for m in self.models if m["model_info"]["id"] != body.get("id")]
            return 200, {"message": "deleted"}
        if method == "POST" and path == "/model/new":
            self.created.append(body)
            return 200, {"model_id": f"new-{len(self.created)}"}
        if method == "POST" and path == "/model/update":
            self.updated.append(body)
            return 200, {"ok": True}
        if method == "POST" and path == "/user/new":
            return 200, {"user_id": "default_user_id"}
        return 404, {"error": "not found"}


# ---------------------------------------------------------------------------------------------------------------
# Item 1: LiteLLM sync never wipes customer models; adopted -> nothing deleted; archived -> skipped
# ---------------------------------------------------------------------------------------------------------------


def test_litellm_sync_deletes_only_fg_managed_models(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    ctl = bundle.azure_ctl
    bridge_root = ctl._resolve_effective_bridge_url("local", "").removesuffix("/v1")
    fake = _FakeLiteLLM(bridge_root)
    with _MockServer(fake.route) as srv:
        _insert_gateway_node(bundle.db, "gw-golive-ll-owned", "litellm", srv.port, srv.url)
        res = ctl.sync_channels_to_gateway("gw-golive-ll-owned")

    assert sorted(fake.deleted) == ["fg-legacy-1", "fg-managed-1"]
    assert "cust-foreign-1" not in fake.deleted
    assert fake.created, "FG deployments must be registered"
    for body in fake.created:
        assert body["model_info"]["fg_managed"] is True
        assert body["model_info"]["managed_by"] == "foundry-guard"
        assert "litellm_params" in body and "model_name" in body
    assert int(res["pushed_models"]) > 0


def test_litellm_sync_on_adopted_node_deletes_nothing_and_skips_placeholder(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    ctl = bundle.azure_ctl
    bridge_root = ctl._resolve_effective_bridge_url("local", "").removesuffix("/v1")
    fake = _FakeLiteLLM(bridge_root)
    with _MockServer(fake.route) as srv:
        _insert_gateway_node(bundle.db, "gw-golive-ll-adopted", "litellm", srv.port, srv.url, action="adopted")
        ctl.sync_channels_to_gateway("gw-golive-ll-adopted")
        assert fake.deleted == []
        # Our own (marked) entry is updated in place on adopted nodes instead of delete + re-add
        assert all(u["model_info"]["fg_managed"] is True for u in fake.updated)

        # External (adopted_remote_url) node with NO deployments: no placeholder `gpt-5.4` registration at all
        with bundle.db.connect() as conn:
            saved_deps = [tuple(r) for r in conn.execute("SELECT * FROM foundry_deployments").fetchall()]
            conn.execute("DELETE FROM foundry_deployments")
        fake.created.clear()
        _insert_gateway_node(
            bundle.db, "gw-golive-ll-ext", "litellm", srv.port, srv.url, action="adopted_remote_url", target_type="external_url"
        )
        res_ext = ctl.sync_channels_to_gateway("gw-golive-ll-ext")
        assert fake.created == []
        assert fake.deleted == []
        assert res_ext["pushed_models"] == 0
        assert res_ext["status"] == "skipped_no_deployments_on_adopted_node"

        # Explicit purge_unmanaged=True is the ONLY way to delete customer entries on an adopted node
        with bundle.db.connect() as conn:
            ph = ",".join("?" for _ in saved_deps[0])
            conn.executemany(f"INSERT INTO foundry_deployments VALUES ({ph})", saved_deps)
        ctl.sync_channels_to_gateway("gw-golive-ll-adopted", purge_unmanaged=True)
        assert "cust-foreign-1" in fake.deleted


def test_sync_skips_archived_node_without_any_http_call(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    fake = _FakeLiteLLM("http://unused")
    with _MockServer(fake.route) as srv:
        _insert_gateway_node(bundle.db, "gw-golive-ll-arch", "litellm", srv.port, srv.url, archived_at="2026-12-01T00:00:00Z")
        res = bundle.azure_ctl.sync_channels_to_gateway("gw-golive-ll-arch")
    assert res["status"] == "skipped_archived"
    assert res["pushed_models"] == 0
    assert fake.calls == []


# ---------------------------------------------------------------------------------------------------------------
# Item 2: NewAPI customer channel `foundry-prod` survives; pagination reaches page 2
# ---------------------------------------------------------------------------------------------------------------


class _FakeNewAPI:
    def __init__(self) -> None:
        self.channels: dict[int, dict[str, Any]] = {}
        for i in range(1, 101):
            self.channels[i] = {"id": i, "name": f"customer-channel-{i}", "models": "gpt-4o", "base_url": "https://c.example"}
        self.channels[120] = {"id": 120, "name": "foundry-prod", "models": "gpt-4o", "base_url": "https://customer-prod.example"}
        self.channels[140] = {"id": 140, "name": "fg-bridge-stale-resource", "models": "old", "base_url": "http://x/res/stale"}
        self.next_id = 200
        self.deleted: list[int] = []
        self.pages_requested: list[int] = []

    def route(self, method: str, path: str, q: dict[str, list[str]], body: dict[str, Any], _h: dict[str, str]) -> tuple[int, Any]:
        if method == "GET" and path == "/api/channel/":
            p = int((q.get("p") or ["0"])[0])
            size = int((q.get("page_size") or ["10"])[0])
            self.pages_requested.append(p)
            ordered = [self.channels[k] for k in sorted(self.channels)]
            items = ordered[p * size : (p + 1) * size]
            return 200, {"success": True, "data": {"items": items, "total": len(ordered)}}
        if method == "DELETE" and path.startswith("/api/channel/"):
            cid = int(path.rstrip("/").rsplit("/", 1)[-1])
            self.deleted.append(cid)
            self.channels.pop(cid, None)
            return 200, {"success": True}
        if method == "POST" and path == "/api/channel/":
            ch = dict(body.get("channel") or body)
            ch["id"] = self.next_id
            self.channels[self.next_id] = ch
            self.next_id += 1
            return 200, {"success": True}
        if method == "PUT" and path == "/api/channel/":
            cid = int(body["id"])
            self.channels[cid] = {**self.channels.get(cid, {}), **body}
            return 200, {"success": True}
        if method == "POST" and path == "/api/channel/fix":
            return 200, {"success": True}
        return 404, {"success": False}


def test_newapi_sync_keeps_customer_foundry_prefixed_channel_and_paginates(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    fake = _FakeNewAPI()
    with _MockServer(fake.route) as srv:
        _insert_gateway_node(bundle.db, "gw-golive-na-owned", "newapi", srv.port, srv.url)
        res = bundle.azure_ctl.sync_channels_to_gateway("gw-golive-na-owned")

    assert 1 in fake.pages_requested, "must paginate past the first 100 channels"
    assert 140 in fake.deleted, "stale FG channel on page 2 must be cleaned"
    assert 120 not in fake.deleted and 120 in fake.channels, "customer channel `foundry-prod` must survive"
    assert not any(cid <= 100 for cid in fake.deleted)
    assert int(res["pushed_models"]) > 0


# ---------------------------------------------------------------------------------------------------------------
# Item 3: bridge VK is reused for local nodes (no churn on every sync)
# ---------------------------------------------------------------------------------------------------------------


def test_local_bridge_vk_reused_across_syncs(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    ctl = bundle.azure_ctl
    bridge_root = ctl._resolve_effective_bridge_url("local", "").removesuffix("/v1")
    fake = _FakeLiteLLM(bridge_root)
    with _MockServer(fake.route) as srv:
        node_id = "gw-golive-ll-vk"
        _insert_gateway_node(bundle.db, node_id, "litellm", srv.port, srv.url)
        gw_dir = Path(bundle.db.db_path).resolve().parent / f"gateway-litellm-{srv.port}"
        gw_dir.mkdir(parents=True, exist_ok=True)
        (gw_dir / "gateway-credentials.env").write_text("GATEWAY_ADMIN_KEY=sk-fg-admin-golive-0001\n", encoding="utf-8")

        ctl.sync_channels_to_gateway(node_id)
        env_txt_1 = (gw_dir / "gateway-credentials.env").read_text(encoding="utf-8")
        vk1 = next(ln.split("=", 1)[1] for ln in env_txt_1.splitlines() if ln.startswith("FG_BRIDGE_VIRTUAL_KEY="))
        with bundle.db.connect() as conn:
            h1 = conn.execute("SELECT virtual_key_hash FROM principals WHERE owner_node_id = ?", (node_id,)).fetchone()[0]
        keys_1 = {b["litellm_params"].get("api_key") for b in fake.created}

        fake.created.clear()
        ctl.sync_channels_to_gateway(node_id)
        env_txt_2 = (gw_dir / "gateway-credentials.env").read_text(encoding="utf-8")
        with bundle.db.connect() as conn:
            h2 = conn.execute("SELECT virtual_key_hash FROM principals WHERE owner_node_id = ?", (node_id,)).fetchone()[0]
        keys_2 = {b["litellm_params"].get("api_key") for b in fake.created}

    assert vk1.startswith("fg-vk-bridge-")
    assert h1 == h2, "bridge VK must not rotate on a plain re-sync"
    assert env_txt_1 == env_txt_2
    assert keys_1 == keys_2 == {vk1}


# ---------------------------------------------------------------------------------------------------------------
# Contract C3: GET credentials is read-only; explicit reconcile heals only FG-owned local nodes
# ---------------------------------------------------------------------------------------------------------------


def test_get_credentials_never_changes_newapi_root_password(client: TestClient) -> None:
    bundle = client.app.state.demo_bundle
    ctl = bundle.azure_ctl
    state = {"root_pw": "123456", "puts": 0}

    def _route(method: str, path: str, q: dict[str, list[str]], body: dict[str, Any], h: dict[str, str]) -> tuple[int, Any]:
        if method == "POST" and path == "/api/user/login":
            if body.get("username") == "root" and body.get("password") == state["root_pw"]:
                srv.extra_headers.append({"Set-Cookie": "session=na_sess; Path=/"})
                return 200, {"success": True, "data": {"id": 1, "username": "root"}}
            return 200, {"success": False, "message": "invalid"}
        if method == "PUT" and path == "/api/user/self":
            state["puts"] += 1
            if "na_sess" in (h.get("Cookie") or h.get("cookie") or "") and body.get("original_password") == state["root_pw"]:
                state["root_pw"] = str(body["password"])
                return 200, {"success": True}
            return 400, {"success": False}
        return 404, {"success": False}

    orig_mode = ctl.mode
    srv = _MockServer(_route)
    with srv:
        try:
            ctl.mode = "live"
            gw_dir = Path(bundle.db.db_path).resolve().parent / f"gateway-newapi-{srv.port}"
            gw_dir.mkdir(parents=True, exist_ok=True)
            (gw_dir / "docker-compose.yml").write_text("name: foundry-guard-newapi\nservices: {}\n", encoding="utf-8")
            (gw_dir / "gateway-credentials.env").write_text(
                "GATEWAY_ADMIN_KEY=sk-fg-na-admin-777\nNEWAPI_ROOT_PASSWORD=FgAdm_GoLive!9\nNEWAPI_CLIENT_KEY=sk-na-client-777\n",
                encoding="utf-8",
            )
            _insert_gateway_node(bundle.db, "gw-golive-na-cred", "newapi", srv.port, srv.url, admin_key="sk-fg-na-admin-777")

            cred = ctl.get_gateway_credentials("gw-golive-na-cred", reveal_raw=True)
            assert state["root_pw"] == "123456", "GET credentials must never change the gateway password"
            assert state["puts"] == 0
            assert cred["web_login_password_verified"] is False
            assert cred["root_password_reconcile_available"] is True

            # Adopted node: explicit reconcile is refused without force
            _insert_gateway_node(bundle.db, "gw-golive-na-adopt", "newapi", srv.port + 1, srv.url, action="adopted")
            with pytest.raises(ValueError):
                ctl.reconcile_gateway_root_password("gw-golive-na-adopt")

            healed = ctl.reconcile_gateway_root_password("gw-golive-na-cred")
            assert healed["password_changed"] is True and healed["verified"] is True and healed["persisted"] is True
            assert state["root_pw"] == "FgAdm_GoLive!9"
            assert "NEWAPI_ROOT_PASSWORD=FgAdm_GoLive!9" in (gw_dir / "gateway-credentials.env").read_text(encoding="utf-8")
        finally:
            ctl.mode = orig_mode


# ---------------------------------------------------------------------------------------------------------------
# Item 6: key rotation honesty — failure / dry-run never flips the active slot; per-resource lock
# ---------------------------------------------------------------------------------------------------------------


class _Resp:
    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._p = payload

    def json(self) -> dict[str, Any]:
        return self._p


def _first_resource(db: Any) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM foundry_resources ORDER BY id LIMIT 1").fetchone()
        conn.execute(
            "UPDATE foundry_resources SET subscription_id = COALESCE(NULLIF(subscription_id, ''), 'sub-golive'), "
            "resource_group = COALESCE(NULLIF(resource_group, ''), 'rg-golive'), security_mode = 'entra_rbac' WHERE id = ?",
            (row["id"],),
        )
        return dict(conn.execute("SELECT * FROM foundry_resources WHERE id = ?", (row["id"],)).fetchone())


def test_rotation_failure_and_dry_run_never_flip_slot(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = client.app.state.demo_bundle
    ctl = bundle.azure_ctl
    res = _first_resource(bundle.db)
    slot0 = res["active_key_slot"]

    # Dry-run: steps simulated/skipped, slot unchanged
    dry = ctl.rotate_dual_keys_zero_downtime(res["id"], execute_live_azure=False)
    assert dry["active_slot"] == slot0 and dry["slot_flipped"] is False
    assert all(s["status"] in ("simulated", "skipped") for s in dry["steps"])

    bundle.db.set_setting("consent_policy", {**bundle.db.get_setting("consent_policy"), "l3_allow_resource_mutations": True})
    orig_mode = ctl.mode
    try:
        ctl.mode = "live"
        monkeypatch.setattr(ctl, "_get_resource_arm_token", lambda _r: ("arm-tok", "http://127.0.0.1:9"))

        # (a) ARM exception -> slot unchanged, a step reports failed
        def _boom(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("ARM down")

        monkeypatch.setattr(ctl, "_arm_regenerate_key", _boom)
        r_fail = ctl.rotate_dual_keys_zero_downtime(res["id"], execute_live_azure=True)
        assert r_fail["slot_flipped"] is False and r_fail["active_slot"] == slot0
        assert any(s["status"] == "failed" for s in r_fail["steps"])
        assert not any(s["status"] == "completed" and "Invalidate" in s["name"] for s in r_fail["steps"])

        # (b) Regenerate OK but standby probe fails -> slot unchanged, old key NOT invalidated
        regen_calls: list[str] = []

        def _regen(_url: str, _tok: str, key_name: str) -> _Resp:
            regen_calls.append(key_name)
            return _Resp(200, {"key1": "k1-new-0123456789abcdef", "key2": "k2-new-0123456789abcdef"})

        monkeypatch.setattr(ctl, "_arm_regenerate_key", _regen)
        monkeypatch.setattr(ctl, "_execute_data_plane_probe", lambda *_a, **_k: {"ok": False, "detail": "HTTP 401", "status_code": 401})
        r_probe = ctl.rotate_dual_keys_zero_downtime(res["id"], execute_live_azure=True)
        assert r_probe["slot_flipped"] is False and r_probe["active_slot"] == slot0
        assert len(regen_calls) == 1, "retired key must not be regenerated when the standby probe fails"
        assert r_probe["steps"][2]["status"] == "failed"

        with bundle.db.connect() as conn:
            assert conn.execute("SELECT active_key_slot FROM foundry_resources WHERE id = ?", (res["id"],)).fetchone()[0] == slot0

        # (c) Happy path flips exactly once
        monkeypatch.setattr(ctl, "_execute_data_plane_probe", lambda *_a, **_k: {"ok": True, "status_code": 200})
        r_ok = ctl.rotate_dual_keys_zero_downtime(res["id"], execute_live_azure=True)
        assert r_ok["slot_flipped"] is True and r_ok["active_slot"] != slot0
        assert r_ok["execution_mode"] == "live_azure_arm_executed"

        # (d) Concurrent rotation of the same resource is refused
        lk = ctl._get_rotation_lock(res["id"])
        lk.acquire()
        try:
            with pytest.raises(ValueError):
                ctl.rotate_dual_keys_zero_downtime(res["id"], execute_live_azure=True)
        finally:
            lk.release()
    finally:
        ctl.mode = orig_mode


# ---------------------------------------------------------------------------------------------------------------
# Item 7: same-name resource collision across subscriptions is rejected
# ---------------------------------------------------------------------------------------------------------------


def test_inventory_same_name_collision_is_rejected(client: TestClient) -> None:
    from foundry_guard.security_and_azure import AzureFoundryControlEngine

    bundle = client.app.state.demo_bundle
    with bundle.db.connect() as conn:
        row = dict(conn.execute("SELECT name, subscription_id, endpoint FROM foundry_resources ORDER BY id LIMIT 1").fetchone())
        msg = AzureFoundryControlEngine._resource_name_collision_reason(conn, row["name"], "sub-OTHER-tenant", row["endpoint"])
        same = AzureFoundryControlEngine._resource_name_collision_reason(conn, row["name"], row["subscription_id"], "https://new-format.example")
        fresh = AzureFoundryControlEngine._resource_name_collision_reason(conn, "brand-new-resource-xyz", "sub-OTHER-tenant", "")
    if row["subscription_id"]:
        assert msg.startswith("同名资源冲突：") and "sub-OTHER-tenant" in msg
        assert same == "", "same-subscription updates continue as before"
    assert fresh == ""


# ---------------------------------------------------------------------------------------------------------------
# Item 8: guardian sidecar — manual rollback quarantines, create failure recovers, pinned never pulls, snapshots
# ---------------------------------------------------------------------------------------------------------------


class _GuardianFakeDocker:
    def __init__(self) -> None:
        self.active_image_id = "sha256:good_v1_aaaaaaaaaaaa"
        self.remote_latest_id = "sha256:good_v1_aaaaaaaaaaaa"
        self.tags: dict[str, str] = {}
        self.recreate_calls: list[str] = []
        self.pull_calls = 0
        self.fail_images: set[str] = set()
        self.container_present = True
        self.remote_digest = ""

    def inspect_container(self, name: str) -> dict[str, Any] | None:
        if not self.container_present:
            return None
        return {
            "Id": "cid-fg",
            "Image": self.active_image_id,
            "State": {"Running": True},
            "Config": {"Env": ["FG_PORT=8787"], "Labels": {}},
            "HostConfig": {"NetworkMode": "host"},
            "NetworkSettings": {"Networks": {"host": {}}},
        }

    def inspect_image(self, image_ref: str) -> dict[str, Any]:
        return {"Id": self.remote_latest_id, "RepoDigests": []}

    def pull_image(self, image_ref: str) -> bool:
        self.pull_calls += 1
        return True

    def tag_image(self, source_image: str, repo: str, tag: str) -> None:
        self.tags[f"{repo}:{tag}"] = source_image

    def recreate_container_from_spec(self, name: str, image_ref: str, prev_inspect: dict[str, Any], watchtower_enable: bool = True) -> str:
        self.recreate_calls.append(image_ref)
        if image_ref in self.fail_images:
            self.container_present = False
            raise RuntimeError(f"create failed for {image_ref}")
        self.container_present = True
        self.active_image_id = self.tags.get(image_ref, self.remote_latest_id)
        return "cid-new"

    def prune_dangling_images(self) -> None:
        return None


def _ok_smoke(_u: str) -> tuple[bool, dict[str, Any]]:
    return True, {"version": "6.5.0", "git_sha": "abc1234", "summary": "ok"}


def test_guardian_manual_rollback_quarantines_and_auto_mode_does_not_reupgrade(tmp_path: Path) -> None:
    from foundry_guard.guardian_sidecar import GuardianController, request_guardian_action

    fd = _GuardianFakeDocker()
    g_dir = tmp_path / "g1"
    g_dir.mkdir()
    ctrl = GuardianController(docker_client=fd, data_dir=g_dir, smoke_fn=_ok_smoke)  # type: ignore[arg-type]
    assert ctrl.step_once(check_upstream=False)["status"] == "healthy"

    fd.remote_latest_id = "sha256:new_v2_bbbbbbbbbbbb"
    st_up = ctrl.step_once(check_upstream=True)
    assert st_up["current_image_id"] == "sha256:new_v2_bbbbbbbbbbbb"

    request_guardian_action(g_dir, "rollback_previous")
    st_rb = ctrl.step_once(check_upstream=False)
    assert st_rb["status"] == "rolled_back"
    assert st_rb["current_image_id"] == "sha256:good_v1_aaaaaaaaaaaa"
    assert "sha256:new_v2_bbbbbbbbbbbb" in st_rb["quarantined_digests"]

    n_before = len(fd.recreate_calls)
    st_next = ctrl.step_once(check_upstream=True)  # remote still v2 -> must NOT re-upgrade
    assert len(fd.recreate_calls) == n_before
    assert st_next["current_image_id"] == "sha256:good_v1_aaaaaaaaaaaa"
    assert any(ev["event"] == "skip_quarantined" for ev in st_next["events"])


def test_guardian_create_failure_recovers_from_last_known_good(tmp_path: Path) -> None:
    from foundry_guard.guardian_sidecar import GuardianController

    fd = _GuardianFakeDocker()
    g_dir = tmp_path / "g2"
    g_dir.mkdir()
    ctrl = GuardianController(docker_client=fd, data_dir=g_dir, target_image="ghcr.io/acme/fg:latest", smoke_fn=_ok_smoke)  # type: ignore[arg-type]
    ctrl.step_once(check_upstream=False)

    fd.remote_latest_id = "sha256:broken_v3_cccccccccccc"
    fd.fail_images.add("ghcr.io/acme/fg:latest")
    st = ctrl.step_once(check_upstream=True)
    assert st["status"] == "degraded"
    assert fd.recreate_calls[-1] == "foundry-guard:last-known-good"
    assert fd.active_image_id == "sha256:good_v1_aaaaaaaaaaaa"
    assert any(ev["event"] == "recreate_failed" for ev in st["events"])
    assert "sha256:broken_v3_cccccccccccc" in st["quarantined_digests"]

    # Target container vanishes: recreated from the last spec + LKG after 2 consecutive missing ticks
    fd.container_present = False
    fd.fail_images.clear()
    ctrl.step_once(check_upstream=False)
    assert fd.container_present is False
    st_missing = ctrl.step_once(check_upstream=False)
    assert fd.container_present is True
    assert any(ev["event"] == "target_missing_recreated" for ev in st_missing["events"])


def test_docker_client_recreate_restores_previous_image_on_create_failure() -> None:
    from foundry_guard.guardian_sidecar import DockerUnixClient, RecreateFailedError

    bodies: list[dict[str, Any]] = []

    class _Stub(DockerUnixClient):
        def stop_and_remove_container(self, name: str, stop_timeout: int = 20) -> None:
            return None

        def request_json(self, method: str, subpath: str, body: dict | None = None, **kwargs: object) -> object:  # type: ignore[override]
            if method == "POST" and subpath.startswith("/containers/create"):
                bodies.append(dict(body or {}))
                if len(bodies) == 1:
                    raise RuntimeError("no such image")
                return {"Id": "cid-restored"}
            return {}

    with pytest.raises(RecreateFailedError) as ei:
        _Stub().recreate_container_from_spec(
            "foundry-guard",
            "ghcr.io/acme/fg:broken",
            {"Image": "sha256:prev_good_1111", "Config": {"Env": [], "Labels": {}}, "HostConfig": {"NetworkMode": "host"}},
        )
    assert ei.value.restored_previous is True
    assert bodies[1]["Image"] == "sha256:prev_good_1111"


def test_guardian_snapshot_failure_aborts_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import foundry_guard.guardian_sidecar as gs

    fd = _GuardianFakeDocker()
    g_dir = tmp_path / "g3"
    g_dir.mkdir()
    ctrl = gs.GuardianController(docker_client=fd, data_dir=g_dir, smoke_fn=_ok_smoke)  # type: ignore[arg-type]
    ctrl.step_once(check_upstream=False)
    monkeypatch.setattr(gs, "snapshot_sqlite_and_master_key", lambda *_a, **_k: False)
    fd.remote_latest_id = "sha256:new_v2_dddddddddddd"
    n_before = len(fd.recreate_calls)
    st = ctrl.step_once(check_upstream=True)
    assert len(fd.recreate_calls) == n_before
    assert any(ev["event"] == "upgrade_aborted_snapshot_failed" for ev in st["events"])


def test_guardian_pinned_policy_never_pulls(tmp_path: Path) -> None:
    from foundry_guard.guardian_sidecar import GuardianController, request_guardian_action

    fd = _GuardianFakeDocker()
    g_dir = tmp_path / "g4"
    g_dir.mkdir()
    request_guardian_action(g_dir, "set_policy_pinned")
    ctrl = GuardianController(docker_client=fd, data_dir=g_dir, smoke_fn=_ok_smoke)  # type: ignore[arg-type]
    ctrl.step_once(check_upstream=False)

    # Client without remote-manifest support: upstream check skipped entirely, no pull
    st0 = ctrl.step_once(check_upstream=True)
    assert fd.pull_calls == 0
    assert any(ev["event"] == "pinned_upstream_check_skipped" for ev in st0["events"])

    # Client WITH remote-manifest support: detects without pulling
    fd.inspect_remote_digest = lambda _ref: "sha256:manifest_new_eeee"  # type: ignore[attr-defined]
    st1 = ctrl.step_once(check_upstream=True)
    assert fd.pull_calls == 0 and fd.recreate_calls == []
    assert st1["available_upstream_id"] == "sha256:manifest_new_eeee"


def test_guardian_snapshot_names_include_image_id_and_legacy(tmp_path: Path) -> None:
    import sqlite3

    from foundry_guard.guardian_sidecar import snapshot_sqlite_and_master_key

    d = tmp_path / "snap"
    d.mkdir()
    conn = sqlite3.connect(str(d / "foundry_guard_live.db"))
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.close()
    (d / ".master.key").write_text("k" * 64, encoding="utf-8")
    assert snapshot_sqlite_and_master_key(d, "lkg", image_id="sha256:0123456789abcdef9999") is True
    assert (d / "foundry_guard_live.db.lkg").is_file()
    assert (d / "foundry_guard_live.db.lkg-0123456789ab").is_file()
    assert (d / ".master.key.lkg").is_file() and (d / ".master.key.lkg-0123456789ab").is_file()


# ---------------------------------------------------------------------------------------------------------------
# Item 11: deterministic appliance kit archive
# ---------------------------------------------------------------------------------------------------------------


def test_appliance_kit_is_byte_for_byte_reproducible(client: TestClient) -> None:
    import hashlib

    bundle = client.app.state.demo_bundle
    b1, _f1, sha1 = bundle.appliance.build_clean_room_kit_tar_gz("pinned")
    time.sleep(1.1)
    b2, _f2, sha2 = bundle.appliance.build_clean_room_kit_tar_gz("pinned")
    assert sha1 == sha2 == hashlib.sha256(b1).hexdigest() == hashlib.sha256(b2).hexdigest()
    with tarfile.open(fileobj=io.BytesIO(b1), mode="r:gz") as tf:
        compose = tf.extractfile("foundry-guard-appliance/docker-compose.prod.yml").read().decode("utf-8")  # type: ignore[union-attr]
        env_ex = tf.extractfile("foundry-guard-appliance/.env.customer.example").read().decode("utf-8")  # type: ignore[union-attr]
    assert 'profiles: ["watchtower"]' in compose
    assert "FG_UPDATE_POLICY=${FG_UPDATE_POLICY:-pinned}" in compose
    assert "FG_IMAGE=" in env_ex and "IMAGE_TAG=" in env_ex and "FG_GITHUB_REPO=" in env_ex


# ---------------------------------------------------------------------------------------------------------------
# Item 12: vault rollback path safety & redacted preview
# ---------------------------------------------------------------------------------------------------------------


def test_vault_rollback_rejects_traversal_and_outside_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from foundry_guard.local_radar_and_vault import LocalRadarAndConfigVault

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FG_VAULT_EXTRA_ROOTS", raising=False)
    vault = LocalRadarAndConfigVault(tmp_path / "state" / "config-vault")

    for bad in ("../../etc", "v1-20260101T000000Z/../../x", "/etc/passwd", "v1;rm -rf", ""):
        with pytest.raises((ValueError, PermissionError, FileNotFoundError)):
            vault.rollback_version(bad)

    # Tampered manifest pointing OUTSIDE the home directory -> refused, file untouched
    outside = tmp_path / "outside" / "victim.txt"
    outside.parent.mkdir()
    outside.write_text("do-not-touch", encoding="utf-8")
    ver_id = "v1-20260101T000000Z"
    ver_dir = vault.vault_root / ver_id
    ver_dir.mkdir(parents=True)
    import base64
    import hashlib

    raw = b"pwned"
    manifest = {
        "version_id": ver_id,
        "version_tag": "v1",
        "label": "tampered",
        "scope": "custom",
        "created_at": "2026-01-01T00:00:00+00:00",
        "files_count": 1,
        "files": [
            {
                "file_path": str(outside),
                "existed": True,
                "before_mode": 0o644,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "content_b64": vault.cipher.encrypt(base64.b64encode(raw).decode("ascii")),
            }
        ],
    }
    (ver_dir / "vault_commit.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PermissionError):
        vault.rollback_version(ver_id)
    with pytest.raises(PermissionError):
        vault.rollback_version("v1")
    assert outside.read_text(encoding="utf-8") == "do-not-touch"

    # Legacy plaintext blob inside home -> refused unless explicitly allowed
    inside = home / "proj" / ".env"
    inside.parent.mkdir()
    inside.write_text("CURRENT=1\n", encoding="utf-8")
    manifest["files"] = [
        {
            "file_path": str(inside),
            "existed": True,
            "before_mode": 0o600,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "content_b64": base64.b64encode(raw).decode("ascii"),
        }
    ]
    (ver_dir / "vault_commit.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PermissionError):
        vault.rollback_version(ver_id)
    assert vault.rollback_version(ver_id, allow_legacy_plaintext=True)["restored_files"] == [str(inside.resolve())]
    assert inside.read_bytes() == raw

    # Symlink leaf is never followed for writes
    link = home / "proj" / ".env.link"
    link.symlink_to(outside)
    manifest["files"][0]["file_path"] = str(link)
    manifest["files"][0]["content_b64"] = vault.cipher.encrypt(base64.b64encode(raw).decode("ascii"))
    (ver_dir / "vault_commit.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PermissionError):
        vault.rollback_version(ver_id)
    assert outside.read_text(encoding="utf-8") == "do-not-touch"


def test_harden_preview_diff_is_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from foundry_guard.local_radar_and_vault import LocalRadarAndConfigVault

    home = tmp_path / "home"
    proj = home / "proj"
    (proj / ".git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    (proj / ".env").write_text("AZURE_API_KEY=plain_leaked_secret_9988776655443322\nKEEP=1\n", encoding="utf-8")
    vault = LocalRadarAndConfigVault(tmp_path / "state" / "config-vault")
    prev = vault.harden_with_vault(scope="custom", custom_path=str(proj), preview_only=True)
    blob = json.dumps(prev)
    assert prev["diffs"], "expected at least one planned edit"
    assert "plain_leaked_secret_9988776655443322" not in blob
    assert "99887766" not in blob
    assert "fg-vk-managed-local-proxy" not in blob
    assert "[REDACTED" in blob


def test_guardian_recreate_does_not_carry_stale_build_identity_env() -> None:
    """Hot-upgrade must not pin the previous image's FG_GIT_SHA onto the new image (landing check stuck at 3/4)."""
    from foundry_guard.guardian_sidecar import DockerUnixClient

    old_cfg = {
        "Image": "sha256:old",
        "Env": [
            "FG_GIT_SHA=82e94ee0000000000000000000000000000000000",
            "FG_BUILD_TIME=2026-12-24T00:00:00Z",
            "FG_IMAGE_TAG=latest",
            "FG_DB_PATH=/data/foundry_guard_live.db",
            "FG_REQUIRE_CONSOLE_AUTH=true",
            "TZ=Asia/Shanghai",
        ],
    }
    env = DockerUnixClient._carry_over_env(old_cfg, "ghcr.io/x/foundry-guard:latest")
    keys = {e.split("=", 1)[0] for e in env}
    assert not keys & {"FG_GIT_SHA", "FG_BUILD_TIME", "FG_IMAGE_TAG"}
    assert "FG_DB_PATH=/data/foundry_guard_live.db" in env
    assert "FG_REQUIRE_CONSOLE_AUTH=true" in env
    assert "TZ=Asia/Shanghai" in env
