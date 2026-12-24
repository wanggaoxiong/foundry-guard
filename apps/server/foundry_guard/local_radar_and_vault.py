from __future__ import annotations

import base64
import difflib
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .crypto_and_redaction import ENC_PREFIX, EnvelopeCipher, redact_sensitive_text


SECRET_PATTERNS = [
    ("AZURE_FOUNDRY_KEY", re.compile(r"(AZURE_(?:OPENAI_)?API_KEY|FOUNDRY_API_KEY|OPENAI_API_KEY)\s*[=:]\s*['\"]?([A-Za-z0-9_\-\.]{16,})['\"]?")),
    ("INLINE_CLI_KEY", re.compile(r"(--(?:azure-)?api-key|--key)\s+['\"]?([A-Za-z0-9_\-]{16,})['\"]?")),
    ("PLIST_SECRET", re.compile(r"<string>AZURE_API_KEY</string>\s*<string>([^<\s]{12,})</string>", re.MULTILINE)),
]

WELL_KNOWN_LOCAL_AI_PORTS = [
    (11434, "ollama", "Ollama Local Runtime"),
    (1234, "lm-studio", "LM Studio Local Server"),
    (8000, "vllm", "vLLM OpenAI Server"),
    (4000, "litellm", "LiteLLM Local Gateway"),
    (3000, "newapi", "NewAPI Local Gateway"),
]


def _mask_secret_inline(val: str) -> str:
    if len(val) <= 8:
        return "••••••••"
    return f"{val[:4]}••••••••{val[-4:]}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


VAULT_VERSION_ID_RE = re.compile(r"^v\d{1,6}-\d{8}T\d{6}Z$")
VAULT_VERSION_TAG_RE = re.compile(r"^v\d{1,6}$")

_GENERIC_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(\b[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSCODE|PWD)[A-Z0-9_]*\s*[=:]\s*['\"]?)([^'\"\s&<]{6,})"
)
_BARE_TOKEN_RES = [
    re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9\-_\.~+/]{8,}=*)"),
    re.compile(r"()(\bfg-vk-[A-Za-z0-9._\-]{8,})"),
    re.compile(r"()(\bsk-[A-Za-z0-9\-_]{12,})"),
]


def _fingerprint(secret_val: str) -> str:
    return f"[REDACTED:{hashlib.sha256(secret_val.encode('utf-8')).hexdigest()[:6]}]"


def redact_diff_text(text: str) -> str:
    """Masks secrets in BOTH before/after texts before they are diffed for previews (never leak raw keys).

    Each secret value becomes `[REDACTED:<6-hex sha256 fingerprint>]`, so the diff still shows THAT a value changes
    without revealing it. Anything left over is passed through `redact_sensitive_text` as a final safety net."""
    out = text or ""
    out = _GENERIC_SECRET_ASSIGN_RE.sub(lambda m: f"{m.group(1)}{_fingerprint(m.group(2))}", out)
    for pat in _BARE_TOKEN_RES:
        out = pat.sub(lambda m: f"{m.group(1)}{_fingerprint(m.group(2))}", out)
    for _label, pat in SECRET_PATTERNS:
        def _mask(m: re.Match[str]) -> str:
            full = m.group(0)
            secret_val = m.group(m.lastindex or 0)
            if not secret_val or secret_val.startswith("[REDACTED"):
                return full
            return full.replace(secret_val, _fingerprint(secret_val))

        out = pat.sub(_mask, out)
    # Final safety net for any pattern not covered above (fingerprints contain no secret material).
    return "\n".join(
        ln if "[REDACTED:" in ln else redact_sensitive_text(ln) for ln in out.split("\n")
    )


def _is_within(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


class LocalRadarAndConfigVault:
    """
    Zero-CLI Local AI/Foundry Model Discovery + 5D Security Posture Scanner +
    Git-like Multi-Version Encrypted/Protected Config Vault with Instant Rollback.
    Guarantees:
      1. Scanning is 100% read-only and masks secrets in memory (raw secrets never leave localhost).
      2. Every hardening commit creates an immutable version (v1, v2, v3...) with unified diff & SHA-256 checksums.
      3. Supports full-version or single-file rollback via Web UI or offline CLI (`fg-cli`).
    """

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root
        self.vault_root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.vault_root, 0o700)
        except OSError:
            pass
        self.cipher = EnvelopeCipher(key_dir=self.vault_root)

    def _sandbox_root(self) -> Path:
        sb = self.vault_root.parent / "local-scan-sandbox"
        if not sb.exists():
            sb.mkdir(parents=True, exist_ok=True)
            # Populate a realistic sandbox project with intentional configuration sprawl so user can safely test Scan -> Diff -> Harden -> Rollback without touching ~/.codex!
            (sb / ".git").mkdir(exist_ok=True)
            env_p = sb / ".env"
            env_p.write_text(
                "# Demo AI App Local Env\n"
                "AZURE_OPENAI_ENDPOINT=https://<your-resource>.cognitiveservices.azure.com\n"
                "AZURE_API_KEY=9f4a8812deadbeefcafe771234567c12\n"
                "MODEL_NAME=gpt-6.2-sol\n",
                encoding="utf-8",
            )
            try:
                os.chmod(env_p, 0o644)
            except OSError:
                pass
            rc_p = sb / ".zshrc.sandbox"
            rc_p.write_text(
                "# Developer shell customizations\n"
                "alias ll='ls -la'\n"
                "export AZURE_API_KEY='legacy_conflict_key_1122334455667788'\n",
                encoding="utf-8",
            )
            try:
                os.chmod(rc_p, 0o644)
            except OSError:
                pass
        return sb

    # --- 1. Zero-CLI Local AI & Foundry Local Model Discovery ---
    def discover_local_models(self) -> dict[str, Any]:
        services: list[dict[str, Any]] = []
        seen_ports: set[int] = set()

        # 1a. Detect dynamic-port Foundry Local & other local model processes via OS socket/process table
        dynamic_candidates = self._probe_process_listening_ports()
        for port, engine_id, label, bind_addr in dynamic_candidates:
            seen_ports.add(port)
            models = self._probe_openai_models_endpoint(port)
            services.append(
                {
                    "engine": engine_id,
                    "label": label,
                    "port": port,
                    "bind_address": bind_addr,
                    "exposed_lan": bind_addr in ("0.0.0.0", "*", "::"),
                    "endpoint": f"http://127.0.0.1:{port}/v1",
                    "models": models,
                    "status": "running",
                }
            )

        # 1b. Probe well-known local AI ports if not already captured
        for port, engine_id, label in WELL_KNOWN_LOCAL_AI_PORTS:
            if port in seen_ports:
                continue
            if self._is_port_open("127.0.0.1", port):
                models = self._probe_openai_models_endpoint(port)
                services.append(
                    {
                        "engine": engine_id,
                        "label": label,
                        "port": port,
                        "bind_address": "127.0.0.1",
                        "exposed_lan": False,
                        "endpoint": f"http://127.0.0.1:{port}/v1",
                        "models": models,
                        "status": "running",
                    }
                )

        # 1c. Scan offline local model weight caches (Foundry Local, Ollama, HuggingFace)
        home = Path.home()
        cache_locations = [
            ("foundry-local", home / ".foundry" / "cache"),
            ("foundry-local-win", Path(os.environ.get("LOCALAPPDATA", str(home))) / "Microsoft" / "FoundryLocal" / "Models"),
            ("ollama-cache", home / ".ollama" / "models" / "manifests"),
            ("huggingface-cache", home / ".cache" / "huggingface" / "hub"),
        ]
        cached_weights: list[dict[str, Any]] = []
        for tag, path in cache_locations:
            if path.is_dir():
                entries: list[str] = []
                total_bytes = 0
                try:
                    for child in list(path.iterdir())[:25]:
                        if not child.name.startswith("."):
                            entries.append(child.name.replace("models--", "").replace("--", "/"))
                    for f in list(path.rglob("*"))[:200]:
                        if f.is_file():
                            total_bytes += f.stat().st_size
                except OSError:
                    pass
                if entries:
                    cached_weights.append(
                        {
                            "source": tag,
                            "cache_dir": str(path),
                            "models": entries[:12],
                            "size_mb": round(total_bytes / (1024 * 1024), 1),
                        }
                    )

        return {
            "os": platform.system().lower(),
            "arch": platform.machine(),
            "running_services": services,
            "cached_weights": cached_weights,
        }

    def _is_port_open(self, host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return True
        except OSError:
            return False

    def _probe_openai_models_endpoint(self, port: int) -> list[str]:
        for path in ("/v1/models", "/openai/models", "/api/tags"):
            try:
                resp = httpx.get(f"http://127.0.0.1:{port}{path}", timeout=0.6)
                if resp.status_code == 200:
                    body = resp.json()
                    if isinstance(body.get("data"), list):
                        return [str(m.get("id", "model")) for m in body["data"][:12]]
                    if isinstance(body.get("models"), list):
                        return [str(m.get("name", "model")) for m in body["models"][:12]]
            except Exception:
                continue
        return []

    def _probe_process_listening_ports(self) -> list[tuple[int, str, str, str]]:
        found: list[tuple[int, str, str, str]] = []
        if not shutil.which("lsof") and not shutil.which("ss"):
            return found
        try:
            if shutil.which("lsof"):
                proc = subprocess.run(
                    ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                )
                for line in proc.stdout.splitlines()[1:]:
                    parts = line.split()
                    if len(parts) < 9:
                        continue
                    cmd_name = parts[0].lower()
                    addr_port = parts[8]
                    if any(k in cmd_name for k in ("foundry", "ollama", "vllm", "litellm", "new-api", "llama")):
                        m = re.search(r"([^\s:]+):(\d+)$", addr_port)
                        if m:
                            bind_addr, p_str = m.group(1), m.group(2)
                            p_num = int(p_str)
                            if p_num == 8787:
                                continue
                            label = "Microsoft Foundry Local (Dynamic Port)" if "foundry" in cmd_name else f"Local {cmd_name}"
                            if not any(x[0] == p_num for x in found):
                                found.append((p_num, cmd_name, label, bind_addr))
            elif shutil.which("ss"):
                proc = subprocess.run(
                    ["ss", "-tlnp"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                )
                for line in proc.stdout.splitlines()[1:]:
                    low_line = line.lower()
                    if not any(k in low_line for k in ("foundry", "ollama", "vllm", "litellm", "new-api", "llama")):
                        continue
                    parts = line.split()
                    if len(parts) < 4:
                        continue
                    addr_port = parts[3]
                    m = re.search(r"([^\s:]+):(\d+)$", addr_port)
                    pm = re.search(r'users:\(\("([^"]+)"', low_line)
                    if m:
                        bind_addr, p_str = m.group(1), m.group(2)
                        p_num = int(p_str)
                        if p_num == 8787:
                            continue
                        cmd_name = pm.group(1) if pm else "local-ai"
                        label = "Microsoft Foundry Local (Dynamic Port)" if "foundry" in cmd_name else f"Local {cmd_name}"
                        if not any(x[0] == p_num for x in found):
                            found.append((p_num, cmd_name, label, bind_addr))
        except Exception:
            pass
        return found

    # --- 2. 5-Dimension Local Security Posture Scanner (Read-Only, Masked) ---
    def resolve_target_files(self, scope: str, custom_path: str | None = None) -> tuple[Path, list[Path]]:
        if scope == "sandbox":
            base = self._sandbox_root()
            candidates = [base / ".env", base / ".zshrc.sandbox", base / ".codex" / "config.toml"]
            return base, [p for p in candidates if p.exists()]
        if scope == "custom" and custom_path:
            base = Path(custom_path).expanduser().resolve()
            candidates = [
                base / ".env",
                base / ".env.local",
                base / ".codex" / "config.toml",
                base / ".zprofile",
                base / ".zshrc",
                base / ".bashrc",
            ]
            return base, [p for p in candidates if p.exists()]

        home = Path.home()
        candidates = [
            home / ".codex" / "config.toml",
            home / ".zprofile",
            home / ".zshrc",
            home / ".bash_profile",
            home / ".bashrc",
            home / "Library" / "LaunchAgents" / "com.openai.codex.azure-env.plist",
        ]
        return home, [p for p in candidates if p.exists()]

    def run_security_scan(self, scope: str = "sandbox", custom_path: str | None = None) -> dict[str, Any]:
        base_dir, files = self.resolve_target_files(scope, custom_path)
        local_models = self.discover_local_models()
        findings: list[dict[str, Any]] = []
        seen_key_fingerprints: dict[str, list[str]] = {}

        # Dimension 1: Local AI service bound to 0.0.0.0 without auth
        for svc in local_models["running_services"]:
            if svc["exposed_lan"]:
                findings.append(
                    {
                        "id": f"lan-expose-{svc['port']}",
                        "category": "UNAUTH_WILDCARD_BIND",
                        "severity": "high",
                        "file_path": svc["endpoint"],
                        "title": f"本地模型服务 {svc['label']} 监听在 {svc['bind_address']}:{svc['port']} 暴露于局域网",
                        "detail": "同网段或公共 Wi-Fi 设备可直接扫描并调用本机算力，建议收敛绑定至 127.0.0.1 或通过 Foundry Guard 鉴权代理。",
                        "remediable": False,
                    }
                )

        # Scan candidate config files (strictly read-only!)
        for fpath in files:
            try:
                raw_text = fpath.read_text(encoding="utf-8", errors="ignore")
                st_mode = stat.S_IMODE(fpath.stat().st_mode)
            except OSError:
                continue

            has_secret = False
            for _, regex in SECRET_PATTERNS:
                for idx, line in enumerate(raw_text.splitlines(), start=1):
                    if line.lstrip().startswith("#"):
                        continue
                    m = regex.search(line)
                    if m:
                        has_secret = True
                        secret_val = m.group(m.lastindex or 1)
                        # Skip placeholders or vault references
                        if secret_val.startswith(("fg-vk-", "$", "<", "os.environ", "ManagedByFoundryGuard")):
                            continue
                        masked = _mask_secret_inline(secret_val)
                        fp = hashlib.sha256(secret_val.encode()).hexdigest()[:8]
                        seen_key_fingerprints.setdefault(fp, []).append(str(fpath))

                        # Dimension 2: Plaintext Secret Sprawl
                        findings.append(
                            {
                                "id": f"secret-{hashlib.md5(f'{fpath}:{idx}'.encode()).hexdigest()[:8]}",
                                "category": "PLAINTEXT_SECRET_SPRAWL",
                                "severity": "high",
                                "file_path": str(fpath),
                                "line": idx,
                                "masked_preview": masked,
                                "title": f"发现散落明文密钥 ({masked}) 于 {fpath.name}:{idx}",
                                "detail": "静态明文 API Key 一旦随备份、日志或终端共享泄露极易遭跨国盗刷，建议收敛替换为受控短效令牌或 Key Vault 引用。",
                                "remediable": True,
                            }
                        )

            # Dimension 3: Missing .gitignore protection on Git directory with .env
            if fpath.name.startswith(".env") and (fpath.parent / ".git").exists():
                gi = fpath.parent / ".gitignore"
                gi_text = gi.read_text(encoding="utf-8", errors="ignore") if gi.exists() else ""
                if ".env" not in gi_text.splitlines():
                    findings.append(
                        {
                            "id": f"gitignore-{hashlib.md5(str(fpath).encode()).hexdigest()[:8]}",
                            "category": "GITIGNORE_MISSING",
                            "severity": "critical",
                            "file_path": str(gi),
                            "title": f"高危防泄漏预警：{fpath.parent.name}/.env 含有模型配置但未加入 .gitignore",
                            "detail": "执行 git add . 将导致 Foundry 密钥直接提交至代码仓库，支持一键补齐 .gitignore 保护规则。",
                            "remediable": True,
                        }
                    )

            # Dimension 4: Overly permissive file permissions (e.g. 0644 instead of 0600)
            if (has_secret or fpath.name in ("config.toml", ".env")) and platform.system() != "Windows":
                if (st_mode & 0o077) != 0:
                    findings.append(
                        {
                            "id": f"perm-{hashlib.md5(str(fpath).encode()).hexdigest()[:8]}",
                            "category": "INSECURE_FILE_MODE",
                            "severity": "medium",
                            "file_path": str(fpath),
                            "current_mode": oct(st_mode),
                            "title": f"配置文件权限过宽 ({oct(st_mode)})：{fpath.name}",
                            "detail": "非 0o600 权限允许同机其他低权限用户或进程读取配置文件，可一键收紧为 0o600（仅属主读写）。",
                            "remediable": True,
                        }
                    )

        # Dimension 5: Conflicting keys across multiple local files (Config Drift)
        if len(seen_key_fingerprints) > 1:
            drift_files = sorted({p for paths in seen_key_fingerprints.values() for p in paths})
            findings.append(
                {
                    "id": "drift-multi-keys",
                    "category": "ENV_CONFIG_DRIFT",
                    "severity": "medium",
                    "file_path": str(base_dir),
                    "affected_files": drift_files,
                    "title": f"检测到 {len(seen_key_fingerprints)} 把不同时期的 API Key 同时散落在多个配置文件中",
                    "detail": "多处环境变量相互覆盖会导致 Codex / SDK 偶发 401 鉴权报错，建议一键收敛至单一受管配置。",
                    "remediable": True,
                }
            )

        score = max(40, 100 - sum(18 if f["severity"] == "critical" else 12 if f["severity"] == "high" else 6 for f in findings))
        return {
            "scope": scope,
            "scanned_root": str(base_dir),
            "scanned_files_count": len(files),
            "local_posture_score": score,
            "findings": findings,
            "local_ai": local_models,
            "vault_versions": self.list_versions(),
        }

    # --- 3. Visual Diff Hardening + Git-like Multi-Version Vault ---
    def harden_with_vault(
        self,
        *,
        scope: str = "sandbox",
        custom_path: str | None = None,
        finding_ids: list[str] | None = None,
        preview_only: bool = True,
        commit_label: str = "Security Hardening & Secret Convergence",
        replacement_virtual_key: str = "fg-vk-managed-local-proxy",
    ) -> dict[str, Any]:
        scan = self.run_security_scan(scope=scope, custom_path=custom_path)
        selected_findings = [
            f for f in scan["findings"]
            if f.get("remediable") and (not finding_ids or f["id"] in finding_ids)
        ]

        planned_edits: dict[str, dict[str, Any]] = {}

        def _apply_secret_or_mode_edit(file_target: Path, category: str) -> None:
            if not file_target.is_file():
                return
            entry = planned_edits.get(str(file_target))
            before = entry["before"] if entry else file_target.read_text(encoding="utf-8", errors="ignore")
            after = entry["after"] if entry else before
            b_mode = entry["before_mode"] if entry else stat.S_IMODE(file_target.stat().st_mode)
            a_mode = entry["after_mode"] if entry else b_mode

            if category in ("PLAINTEXT_SECRET_SPRAWL", "ENV_CONFIG_DRIFT"):
                new_lines: list[str] = []
                for line in after.splitlines():
                    if not line.lstrip().startswith("#"):
                        line = re.sub(
                            r"(AZURE_(?:OPENAI_)?API_KEY|FOUNDRY_API_KEY|OPENAI_API_KEY)(\s*[=:]\s*)(['\"]?)([A-Za-z0-9_\-\.]{16,})\3",
                            rf"\1\2\3{replacement_virtual_key}\3",
                            line,
                        )
                        line = re.sub(
                            r"(AZURE_OPENAI_ENDPOINT|OPENAI_BASE_URL)(\s*[=:]\s*)(['\"]?)(https?://[^\s'\"]+)\3",
                            r"\1\2\3http://127.0.0.1:8787\3",
                            line,
                        )
                    new_lines.append(line)
                after = "\n".join(new_lines) + ("\n" if before.endswith("\n") else "")

            if category == "INSECURE_FILE_MODE":
                a_mode = 0o600

            planned_edits[str(file_target)] = {
                "existed": True,
                "before": before,
                "after": after,
                "before_mode": b_mode,
                "after_mode": a_mode,
            }

        for f in selected_findings:
            fpath = Path(f["file_path"])
            if f["category"] == "GITIGNORE_MISSING" and not fpath.is_dir():
                existed = fpath.is_file()
                before = fpath.read_text(encoding="utf-8") if existed else ""
                after = (before.rstrip() + "\n.env\n.env.*\n").lstrip("\n")
                planned_edits[str(fpath)] = {
                    "existed": existed,
                    "before": before,
                    "after": after,
                    "before_mode": stat.S_IMODE(fpath.stat().st_mode) if existed else 0o644,
                    "after_mode": 0o644,
                }
            elif f["category"] == "ENV_CONFIG_DRIFT":
                for af in f.get("affected_files") or []:
                    _apply_secret_or_mode_edit(Path(af), "ENV_CONFIG_DRIFT")
            elif fpath.is_file():
                _apply_secret_or_mode_edit(fpath, f["category"])

        diffs: list[dict[str, Any]] = []
        for path_str, edit in planned_edits.items():
            unified = "".join(
                difflib.unified_diff(
                    redact_diff_text(edit["before"]).splitlines(keepends=True),
                    redact_diff_text(edit["after"]).splitlines(keepends=True),
                    fromfile=f"a/{Path(path_str).name} ({oct(edit['before_mode'])})",
                    tofile=f"b/{Path(path_str).name} ({oct(edit['after_mode'])})",
                )
            )
            if not unified and edit["before_mode"] != edit["after_mode"]:
                unified = f"chmod {oct(edit['before_mode'])} -> {oct(edit['after_mode'])} {path_str}\n"
            diffs.append(
                {
                    "file_path": path_str,
                    "mode_change": f"{oct(edit['before_mode'])} -> {oct(edit['after_mode'])}",
                    "unified_diff": unified,
                }
            )

        if preview_only or not planned_edits:
            return {
                "status": "preview_ready",
                "preview_only": True,
                "RemediableCount": len(planned_edits),
                "diffs": diffs,
            }

        # Create immutable Git-like Vault Commit BEFORE touching any file
        version_meta = self._commit_vault_snapshot(planned_edits, commit_label=commit_label, scope=scope)

        # Apply surgical atomic writes + chmod
        for path_str, edit in planned_edits.items():
            target = Path(path_str)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".fg-harden.")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(edit["after"])
                try:
                    os.chmod(tmp_name, int(edit["after_mode"]))
                except OSError:
                    pass
                os.replace(tmp_name, target)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)

        return {
            "status": "hardened",
            "preview_only": False,
            "version": version_meta,
            "diffs": diffs,
        }

    def _commit_vault_snapshot(self, planned_edits: dict[str, dict[str, Any]], commit_label: str, scope: str) -> dict[str, Any]:
        existing = self.list_versions()
        next_num = len(existing) + 1
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        version_id = f"v{next_num}-{ts}"
        ver_dir = self.vault_root / version_id
        ver_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(ver_dir, 0o700)
        except OSError:
            pass

        files_entries: list[dict[str, Any]] = []
        for path_str, edit in planned_edits.items():
            raw_before = edit["before"].encode("utf-8")
            b64_plain = base64.b64encode(raw_before).decode("ascii") if edit["existed"] else None
            files_entries.append(
                {
                    "file_path": path_str,
                    "existed": bool(edit["existed"]),
                    "before_mode": int(edit["before_mode"]),
                    "sha256": _sha256_bytes(raw_before),
                    "content_b64": self.cipher.encrypt(b64_plain) if b64_plain is not None else None,
                }
            )

        manifest = {
            "version_id": version_id,
            "version_tag": f"v{next_num}",
            "label": commit_label,
            "scope": scope,
            "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "files_count": len(files_entries),
            "files": files_entries,
        }
        mf_path = ver_dir / "vault_commit.json"
        mf_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(mf_path, 0o600)
        except OSError:
            pass
        return {k: v for k, v in manifest.items() if k != "files"} | {
            "tracked_files": [f["file_path"] for f in files_entries]
        }

    def list_versions(self) -> list[dict[str, Any]]:
        if not self.vault_root.exists():
            return []
        out: list[dict[str, Any]] = []
        for mf in sorted(self.vault_root.glob("*/vault_commit.json"), reverse=True):
            try:
                data = json.loads(mf.read_text(encoding="utf-8"))
                out.append(
                    {
                        "version_id": data["version_id"],
                        "version_tag": data["version_tag"],
                        "label": data["label"],
                        "scope": data.get("scope", "sandbox"),
                        "created_at": data["created_at"],
                        "files_count": data["files_count"],
                        "tracked_files": [f["file_path"] for f in data.get("files", [])],
                    }
                )
            except Exception:
                continue
        return out

    def _allowed_restore_roots(self) -> list[Path]:
        """Rollback may only write/remove files under the user's home directory (plus FG's own demo sandbox and
        any operator-declared `FG_VAULT_EXTRA_ROOTS` (os.pathsep-separated absolute dirs))."""
        roots: list[Path] = []
        try:
            roots.append(Path.home().resolve())
        except Exception:
            pass
        roots.append((self.vault_root.parent / "local-scan-sandbox").resolve())
        for extra in os.environ.get("FG_VAULT_EXTRA_ROOTS", "").split(os.pathsep):
            if extra.strip() and os.path.isabs(extra.strip()):
                roots.append(Path(extra.strip()).resolve())
        return roots

    def _resolve_safe_restore_target(self, raw_path: str) -> Path:
        """Validates a manifest-recorded path: absolute, no symlink at the leaf, parent resolved inside an allowed root."""
        p = Path(str(raw_path))
        if not p.is_absolute() or ".." in p.parts:
            raise PermissionError(f"Vault rollback refused: non-absolute or traversal path '{raw_path}'")
        parent_resolved = p.parent.resolve()
        target = parent_resolved / p.name
        if not any(_is_within(target, root) for root in self._allowed_restore_roots()):
            raise PermissionError(f"Vault rollback refused: '{raw_path}' is outside the allowed home/sandbox roots")
        if target.is_symlink() or p.is_symlink():
            raise PermissionError(f"Vault rollback refused: '{raw_path}' is a symlink (never followed for writes)")
        if target.exists() and not target.is_file():
            raise PermissionError(f"Vault rollback refused: '{raw_path}' is not a regular file")
        return target

    def _resolve_version_manifest(self, version_id: str) -> Path:
        vid = str(version_id or "").strip()
        vault_real = self.vault_root.resolve()
        if VAULT_VERSION_ID_RE.fullmatch(vid):
            mf = (self.vault_root / vid / "vault_commit.json").resolve()
            if not _is_within(mf, vault_real) or mf.parent.parent != vault_real:
                raise PermissionError("Vault rollback refused: version path escapes the vault root")
            if not mf.is_file():
                raise FileNotFoundError(f"Vault version '{vid}' not found")
            return mf
        if VAULT_VERSION_TAG_RE.fullmatch(vid):
            for mf in sorted(self.vault_root.glob("*/vault_commit.json"), reverse=True):
                mf_real = mf.resolve()
                if mf.is_symlink() or mf.parent.is_symlink() or not _is_within(mf_real, vault_real):
                    continue
                if not VAULT_VERSION_ID_RE.fullmatch(mf.parent.name):
                    continue
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if data.get("version_tag") == vid and data.get("version_id") == mf.parent.name:
                    return mf_real
            raise FileNotFoundError(f"Vault version '{vid}' not found")
        raise ValueError("Invalid vault version id: expected 'v<N>-<YYYYMMDD>T<HHMMSS>Z' or short tag 'v<N>'")

    def rollback_version(
        self,
        version_id: str,
        file_path: str | None = None,
        allow_legacy_plaintext: bool = False,
    ) -> dict[str, Any]:
        """Restores files recorded in a vault manifest.

        Hardening: strict version-id regex + resolved path must stay under vault_root; only manifest-recorded files
        are touched; targets must stay under the user's home (or FG sandbox / FG_VAULT_EXTRA_ROOTS); symlinks are
        never followed for writes or removals; legacy non-encrypted blobs are refused unless allow_legacy_plaintext.
        """
        target_mf = self._resolve_version_manifest(version_id)
        manifest = json.loads(target_mf.read_text(encoding="utf-8"))
        if manifest.get("version_id") != target_mf.parent.name:
            raise PermissionError("Vault rollback refused: manifest version_id does not match its directory")
        entries = [e for e in manifest.get("files", []) if isinstance(e, dict) and e.get("file_path")]
        if file_path and not any(e["file_path"] == file_path for e in entries):
            raise FileNotFoundError(f"File '{file_path}' is not recorded in vault version '{manifest.get('version_id')}'")

        # Validate EVERYTHING before touching any file (all-or-nothing preflight).
        plan: list[tuple[dict[str, Any], Path]] = []
        for entry in entries:
            if file_path and entry["file_path"] != file_path:
                continue
            safe_target = self._resolve_safe_restore_target(str(entry["file_path"]))
            if entry.get("existed") and entry.get("content_b64") is not None:
                blob_str = str(entry["content_b64"])
                # An existing-but-empty file encrypts to "" (EnvelopeCipher.encrypt("") == ""), which is not legacy plaintext.
                if blob_str and not blob_str.startswith(ENC_PREFIX) and not allow_legacy_plaintext:
                    raise PermissionError(
                        f"Vault rollback refused: legacy non-encrypted blob for '{entry['file_path']}' "
                        "(pass allow_legacy_plaintext=True to restore it explicitly)"
                    )
            plan.append((entry, safe_target))

        restored: list[str] = []
        removed: list[str] = []

        for entry, p in plan:
            if entry["existed"] and entry.get("content_b64") is not None:
                stored_blob = str(entry["content_b64"])
                b64_str = self.cipher.decrypt(stored_blob) if stored_blob.startswith(ENC_PREFIX) else stored_blob
                raw = base64.b64decode(b64_str)
                if _sha256_bytes(raw) != entry["sha256"]:
                    raise RuntimeError(f"SHA-256 integrity check failed for {p}")
                p.parent.mkdir(parents=True, exist_ok=True)
                if p.is_symlink():
                    raise PermissionError(f"Vault rollback refused: '{p}' became a symlink")
                fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=".fg-restore.")
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(raw)
                    try:
                        os.chmod(tmp_name, int(entry["before_mode"]))
                    except OSError:
                        pass
                    os.replace(tmp_name, p)
                finally:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
                restored.append(str(p))
            elif p.exists() and p.is_file() and not p.is_symlink():
                p.unlink()
                removed.append(str(p))

        return {
            "status": "rolled_back",
            "version_id": manifest["version_id"],
            "version_tag": manifest["version_tag"],
            "restored_files": restored,
            "removed_files": removed,
        }
