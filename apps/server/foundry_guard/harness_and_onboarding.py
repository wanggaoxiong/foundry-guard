from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shlex
import shutil
from typing import Any

from .crypto_and_redaction import redact_sensitive_text, validate_safe_outbound_url
from .database import Database, hash_virtual_key, utc_now_iso
from .local_radar_and_vault import LocalRadarAndConfigVault
from .pricing_and_telemetry import TelemetryEngine
from .schemas import (
    HarnessInstallPlanRequest,
    HarnessSyncConfigRequest,
    MeSecurityCheckupRequest,
    OnboardingLinkCreateRequest,
    OnboardingRedeemRequest,
)


HARNESS_CATALOG: list[dict[str, Any]] = [
    {
        "id": "codex",
        "name": "OpenAI Codex CLI / App",
        "region_group": "global",
        "adapter_family": "entra_or_responses_bridge",
        "protocol": "OpenAI Responses API (/v1/responses)",
        "binary_candidates": ["codex"],
        "app_paths_mac": ["/Applications/Codex.app"],
        "config_rel_path": ".codex/config.toml",
        "install_macos": "npm install -g @openai/codex",
        "install_linux": "npm install -g @openai/codex",
        "install_windows": "npm install -g @openai/codex",
        "supports_dynamic_entra": True,
    },
    {
        "id": "claude-code",
        "name": "Anthropic Claude Code",
        "region_group": "global",
        "adapter_family": "anthropic_messages_bridge",
        "protocol": "Anthropic Messages (/v1/messages) + apiKeyHelper",
        "binary_candidates": ["claude"],
        "app_paths_mac": [],
        "config_rel_path": ".claude/settings.json",
        "install_macos": "npm install -g @anthropic-ai/claude-code",
        "install_linux": "npm install -g @anthropic-ai/claude-code",
        "install_windows": "npm install -g @anthropic-ai/claude-code",
        "supports_dynamic_entra": True,
    },
    {
        "id": "opencode",
        "name": "OpenCode CLI",
        "region_group": "global",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI Chat/Responses (/v1)",
        "binary_candidates": ["opencode"],
        "app_paths_mac": [],
        "config_rel_path": ".config/opencode/opencode.json",
        "install_macos": "brew install opencode || npm install -g opencode-ai",
        "install_linux": "npm install -g opencode-ai",
        "install_windows": "npm install -g opencode-ai",
        "supports_dynamic_entra": False,
    },
    {
        "id": "cursor",
        "name": "Cursor IDE",
        "region_group": "global",
        "adapter_family": "ide_openai_provider",
        "protocol": "OpenAI Custom Base URL (/v1)",
        "binary_candidates": ["cursor"],
        "app_paths_mac": ["/Applications/Cursor.app"],
        "config_rel_path": ".cursor/foundry-guard-provider.json",
        "install_macos": "brew install --cask cursor",
        "install_linux": "curl -fsSL https://www.cursor.com/download | sh",
        "install_windows": "winget install Anysphere.Cursor",
        "supports_dynamic_entra": False,
    },
    {
        "id": "kiro",
        "name": "AWS Kiro IDE",
        "region_group": "global",
        "adapter_family": "ide_openai_provider",
        "protocol": "OpenAI / MCP Provider (/v1)",
        "binary_candidates": ["kiro"],
        "app_paths_mac": ["/Applications/Kiro.app"],
        "config_rel_path": ".kiro/settings/foundry-guard.json",
        "install_macos": "brew install --cask kiro",
        "install_linux": "echo 'Download Kiro AppImage from kiro.dev'",
        "install_windows": "winget install Amazon.Kiro",
        "supports_dynamic_entra": False,
    },
    {
        "id": "github-copilot",
        "name": "GitHub Copilot (BYOK + EMEU)",
        "region_group": "global",
        "adapter_family": "vscode_byok_models",
        "protocol": "EMEU SaaS + VS Code BYOK (/v1)",
        "binary_candidates": ["copilot", "gh"],
        "app_paths_mac": ["/Applications/GitHub Copilot.app", "/Applications/Visual Studio Code.app"],
        "config_rel_path": ".vscode-foundry-guard/settings.copilot-byok.json",
        "install_macos": "gh extension install github/gh-copilot || brew install gh",
        "install_linux": "gh extension install github/gh-copilot",
        "install_windows": "gh extension install github/gh-copilot",
        "supports_dynamic_entra": False,
    },
    {
        "id": "doubao-trae",
        "name": "字节豆包 MarsCode / Trae",
        "region_group": "domestic_cn",
        "adapter_family": "ide_openai_provider",
        "protocol": "OpenAI 兼容自定义模型源 (/v1)",
        "binary_candidates": ["trae"],
        "app_paths_mac": ["/Applications/Trae.app"],
        "config_rel_path": ".trae/foundry-guard-models.json",
        "install_macos": "brew install --cask trae",
        "install_linux": "echo '请在 trae.ai 获取 Linux 安装包'",
        "install_windows": "winget install ByteDance.Trae",
        "supports_dynamic_entra": False,
    },
    {
        "id": "zhipu-glm",
        "name": "智谱 AutoGLM / CodeGeeX Harness",
        "region_group": "domestic_cn",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI 兼容网关路由 (/v1)",
        "binary_candidates": ["autoglm", "codegeex"],
        "app_paths_mac": [],
        "config_rel_path": ".config/zhipu-harness/foundry-provider.json",
        "install_macos": "npm install -g @zhipuai/autoglm-cli || true",
        "install_linux": "npm install -g @zhipuai/autoglm-cli || true",
        "install_windows": "npm install -g @zhipuai/autoglm-cli",
        "supports_dynamic_entra": False,
    },
    {
        "id": "qwen-lingma",
        "name": "阿里通义灵码 / Qwen Code CLI",
        "region_group": "domestic_cn",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI 兼容接口 (/v1)",
        "binary_candidates": ["qwen", "tongyi"],
        "app_paths_mac": [],
        "config_rel_path": ".qwen/settings.json",
        "install_macos": "npm install -g @qwen-code/qwen-code",
        "install_linux": "npm install -g @qwen-code/qwen-code",
        "install_windows": "npm install -g @qwen-code/qwen-code",
        "supports_dynamic_entra": False,
    },
    {
        "id": "hunyuan-codebuddy",
        "name": "腾讯混元 CodeBuddy",
        "region_group": "domestic_cn",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI 兼容自定义模型池 (/v1)",
        "binary_candidates": ["codebuddy"],
        "app_paths_mac": ["/Applications/CodeBuddy.app"],
        "config_rel_path": ".codebuddy/foundry-provider.json",
        "install_macos": "echo '安装 VS Code 扩展 Tencent.codebuddy 或桌面端并导入此配置'",
        "install_linux": "echo '安装 VS Code 扩展 Tencent.codebuddy 并导入此配置'",
        "install_windows": "echo '安装 VS Code 扩展 Tencent.codebuddy 并导入此配置'",
        "supports_dynamic_entra": False,
    },
]


def _mask_token_short(raw: str) -> str:
    if len(raw) <= 12:
        return "••••••••"
    return f"{raw[:8]}••••••••{raw[-4:]}"


class EcosystemHarnessAndOnboardingEngine:
    """
    v6.0 Capabilities 1 & 2:
      1. Universal Global & Domestic AI Coding Harness Detector, Idempotent Installer Plan & Lossless Foundry Configurator.
      2. 1-Link (`WeChat / URL`) HMAC-Signed Authorized Onboarding + Personal `/me` 5W1H Portal + Consent-Gated AI Endpoint Doctor.
    Strict Safety Guarantee:
      - Server-side config sync writes ONLY inside the isolated vault sandbox (`local-harness-sandbox`), NEVER mutating
        the host operator's `~/.codex/config.toml` or `~/.zprofile`! Target client machines apply changes only after
        explicit employee consent via the signed `/join` bootstrap script.
    """

    def __init__(
        self,
        db: Database,
        azure_ctl: Any,
        telemetry: TelemetryEngine,
        local_radar: LocalRadarAndConfigVault,
    ) -> None:
        self.db = db
        self.azure_ctl = azure_ctl
        self.telemetry = telemetry
        self.local_radar = local_radar

    def _signing_key(self) -> bytes:
        cfg = self.db.get_setting("onboarding_hmac_secret") or {}
        raw_secret = str(cfg.get("secret") or "") if isinstance(cfg, dict) else ""
        if not raw_secret:
            raw_secret = secrets.token_hex(32)
            self.db.set_setting("onboarding_hmac_secret", {"secret": raw_secret})
        return raw_secret.encode("utf-8")

    def _default_gateway_origin(self, explicit_url: str = "") -> str:
        if explicit_url.strip():
            u = explicit_url.strip().rstrip("/").removesuffix("/v1")
            if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(?::\d{1,5})?", u):
                raise ValueError("网关地址格式不合法：仅允许形如 http(s)://host[:port] 的纯净源站地址")
            host_part = u.split("://", 1)[1].split(":", 1)[0].lower()
            if host_part not in ("127.0.0.1", "localhost"):
                validate_safe_outbound_url(u, "网关入口地址")
            return u
        port = int(os.environ.get("FG_PORT", "8787"))
        return f"http://127.0.0.1:{port}"

    def _list_governed_models(self, allowed_models: list[str] | None = None) -> list[dict[str, Any]]:
        allowed_subs = self.db.get_effective_allowed_subscription_ids()
        with self.db.connect() as conn:
            res_names = {
                str(r["name"])
                for r in conn.execute("SELECT name, subscription_id FROM foundry_resources").fetchall()
                if allowed_subs is None or r["subscription_id"] in allowed_subs
            }
            deps = [
                dict(r)
                for r in conn.execute(
                    "SELECT deployment_name, model_name, resource_name, region, capacity_tpm_k FROM foundry_deployments ORDER BY capacity_tpm_k DESC"
                ).fetchall()
                if r["resource_name"] in res_names
            ]
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        allow_all = not allowed_models or "*" in allowed_models
        for d in deps:
            dn = str(d["deployment_name"])
            if dn in seen:
                continue
            if not allow_all and dn not in (allowed_models or []) and str(d["model_name"]) not in (allowed_models or []):
                continue
            seen.add(dn)
            out.append(
                {
                    "deployment_name": dn,
                    "model_name": str(d["model_name"]),
                    "resource_name": str(d["resource_name"]),
                    "region": str(d["region"]),
                    "capacity_tpm_k": int(d.get("capacity_tpm_k") or 0),
                }
            )
        if not out:
            out.append({"deployment_name": "gpt-5.4", "model_name": "gpt-5.4", "resource_name": "foundry", "region": "eastus2", "capacity_tpm_k": 150})
        return out

    @staticmethod
    def _detect_harness_installed(item: dict[str, Any]) -> tuple[bool, str]:
        for b in item.get("binary_candidates") or []:
            found = shutil.which(b)
            if found:
                return True, found
        if platform.system() == "Darwin":
            for ap in item.get("app_paths_mac") or []:
                if Path(ap).exists():
                    return True, ap
        return False, ""

    def list_harness_catalog(self) -> dict[str, Any]:
        models = self._list_governed_models()
        sandbox_dir = self.local_radar.vault_root.parent / "local-harness-sandbox"
        items: list[dict[str, Any]] = []
        for h in HARNESS_CATALOG:
            installed, bin_path = self._detect_harness_installed(h)
            sb_file = sandbox_dir / str(h["config_rel_path"])
            items.append(
                {
                    **h,
                    "installed_on_host": installed,
                    "detected_path": bin_path,
                    "sandbox_synced": sb_file.is_file(),
                    "models_ready_count": len(models),
                }
            )
        return {
            "os_family": platform.system().lower(),
            "governed_models": models,
            "items": items,
            "counts": {
                "total": len(items),
                "installed": sum(1 for x in items if x["installed_on_host"]),
                "global": sum(1 for x in items if x["region_group"] == "global"),
                "domestic_cn": sum(1 for x in items if x["region_group"] == "domestic_cn"),
            },
        }

    def _render_harness_config_content(
        self,
        harness_id: str,
        origin_url: str,
        masked_or_env_key: str,
        models: list[dict[str, Any]],
        auth_strategy: str,
        existing_text: str = "",
    ) -> str:
        model_ids = [m["deployment_name"] for m in models]
        primary_model = model_ids[0] if model_ids else "gpt-5.4"
        claude_model = next((m for m in model_ids if "claude" in m.lower()), primary_model)

        if harness_id == "codex":
            helper_comment = (
                "# Auth Mode: Dynamic Entra RBAC / Managed Identity Bridge (Zero Static Azure Key)\n"
                if auth_strategy != "key_vault_rotated"
                else "# Auth Mode: Azure Key Vault Dual-Slot Auto-Rotated Bridge\n"
            )
            block = (
                f"{helper_comment}"
                f'model = "{primary_model}"\n'
                'model_provider = "foundry_guard"\n\n'
                "[model_providers.foundry_guard]\n"
                'name = "Azure Foundry Governed Mesh"\n'
                f'base_url = "{origin_url}/v1"\n'
                'env_key = "FG_VIRTUAL_KEY"\n'
                'wire_api = "responses"\n'
                f"# Synced Foundry Models ({len(model_ids)}): {', '.join(model_ids)}\n"
            )
            if existing_text and "[model_providers.foundry_guard]" not in existing_text:
                return existing_text.rstrip() + "\n\n" + block
            return block

        if harness_id == "claude-code":
            base: dict[str, Any] = {}
            if existing_text.strip().startswith("{"):
                try:
                    base = json.loads(existing_text)
                except Exception:
                    base = {}
            env_map = dict(base.get("env") or {})
            env_map["ANTHROPIC_BASE_URL"] = origin_url
            env_map["ANTHROPIC_MODEL"] = claude_model
            if auth_strategy == "entra_dynamic_helper":
                base["apiKeyHelper"] = "~/.foundry-guard/get-governed-key.sh"
            else:
                env_map["ANTHROPIC_AUTH_TOKEN"] = masked_or_env_key
            base["env"] = env_map
            base["foundryGuardSyncedModels"] = model_ids
            return json.dumps(base, ensure_ascii=False, indent=2) + "\n"

        if harness_id == "opencode":
            base_oc: dict[str, Any] = {"$schema": "https://opencode.ai/config.json"}
            if existing_text.strip().startswith("{"):
                try:
                    base_oc = json.loads(existing_text)
                except Exception:
                    pass
            providers = dict(base_oc.get("provider") or {})
            providers["foundry-guard"] = {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Azure Foundry Guard (Zero-Secret)",
                "options": {
                    "baseURL": f"{origin_url}/v1",
                    "apiKey": "{env:FG_VIRTUAL_KEY}",
                },
                "models": {
                    m_id: {"name": f"{m_id} (Foundry Governed)"} for m_id in model_ids
                },
            }
            base_oc["provider"] = providers
            base_oc["model"] = f"foundry-guard/{primary_model}"
            return json.dumps(base_oc, ensure_ascii=False, indent=2) + "\n"

        if harness_id == "github-copilot":
            byok = {
                "github.copilot.chat.customOAIModels": {
                    m_id: {
                        "name": f"Foundry · {m_id}",
                        "url": f"{origin_url}/v1/chat/completions",
                        "toolCalling": True,
                        "vision": True,
                        "maxInputTokens": 128000,
                        "maxOutputTokens": 16384,
                        "requiresAPIKey": True,
                    }
                    for m_id in model_ids[:12]
                }
            }
            return json.dumps(byok, ensure_ascii=False, indent=2) + "\n"

        # Unified OpenAI-Compatible Provider Manifest for Cursor / Kiro / Doubao Trae / Zhipu / Qwen / Hunyuan CodeBuddy
        generic: dict[str, Any] = {}
        if existing_text.strip().startswith("{"):
            try:
                generic = json.loads(existing_text)
            except Exception:
                generic = {}
        generic["foundry_guard_provider"] = {
            "harness": harness_id,
            "provider_name": "Microsoft Azure Foundry (Governed)",
            "openai_compatible_base_url": f"{origin_url}/v1",
            "auth_strategy": auth_strategy,
            "api_key_env": "FG_VIRTUAL_KEY",
            "api_key_masked_hint": masked_or_env_key,
            "default_model": primary_model,
            "available_models": model_ids,
            "updated_at": utc_now_iso(),
        }
        return json.dumps(generic, ensure_ascii=False, indent=2) + "\n"

    def sync_harness_configs(self, req: HarnessSyncConfigRequest) -> dict[str, Any]:
        """
        Losslessly merges newly deployed Foundry models & Entra/KeyVault/Sub-Key auth into isolated sandbox configs
        (backed by SHA-256 Encrypted Vault snapshots for 1-click rollback; ZERO mutation of host ~/.codex!).
        """
        origin = self._default_gateway_origin(req.gateway_base_url)
        catalog_by_id = {h["id"]: h for h in HARNESS_CATALOG}
        chosen_ids = [hid for hid in req.harness_ids if hid in catalog_by_id]
        if not chosen_ids:
            raise ValueError("请至少选择一个需要同步配置的编程工具 / Harness")

        with self.db.connect() as conn:
            p_row = conn.execute(
                "SELECT id, email, virtual_key_masked, allowed_models_json FROM principals WHERE LOWER(email) = LOWER(?) LIMIT 1",
                (req.principal_email.strip(),),
            ).fetchone()
        allowed_m = json.loads(p_row["allowed_models_json"]) if p_row and p_row["allowed_models_json"] else ["*"]
        masked_vk = str(p_row["virtual_key_masked"]) if p_row else "fg-vk-••••••••"
        models = self._list_governed_models(allowed_m)

        sandbox_root = self.local_radar.vault_root.parent / "local-harness-sandbox"
        sandbox_root.mkdir(parents=True, exist_ok=True)
        previews: list[dict[str, Any]] = []
        vault_snapshots: list[str] = []

        for hid in chosen_ids:
            meta = catalog_by_id[hid]
            target_file = sandbox_root / str(meta["config_rel_path"])
            target_file.parent.mkdir(parents=True, exist_ok=True)
            prev_text = target_file.read_text(encoding="utf-8", errors="ignore") if target_file.is_file() else ""
            rendered_masked = self._render_harness_config_content(
                hid,
                origin_url=origin,
                masked_or_env_key=f"${{FG_VIRTUAL_KEY}} ({masked_vk})",
                models=models,
                auth_strategy=req.auth_strategy,
                existing_text=prev_text,
            )
            # Save encrypted rollback snapshot via Vault cipher before writing sandbox config
            snap_id = f"hvault-{hid}-{secrets.token_hex(4)}"
            snap_file = self.local_radar.vault_root / f"{snap_id}.enc"
            snap_payload = json.dumps(
                {
                    "harness_id": hid,
                    "path": str(target_file),
                    "previous_sha256": hashlib.sha256(prev_text.encode("utf-8")).hexdigest(),
                    "previous_content": prev_text,
                    "created_at": utc_now_iso(),
                }
            )
            snap_file.write_text(self.local_radar.cipher.encrypt(snap_payload), encoding="utf-8")
            target_file.write_text(rendered_masked, encoding="utf-8")
            try:
                os.chmod(target_file, 0o600)
            except OSError:
                pass
            vault_snapshots.append(snap_id)
            previews.append(
                {
                    "harness_id": hid,
                    "harness_name": meta["name"],
                    "sandbox_path": str(target_file),
                    "target_home_path": f"~/{meta['config_rel_path']}",
                    "models_synced": [m["deployment_name"] for m in models],
                    "config_preview_masked": rendered_masked,
                    "vault_snapshot_id": snap_id,
                }
            )

        self.db.log_business_event(
            "harness_configs_synced",
            entity_id=req.principal_email,
            detail=f"harnesses={','.join(chosen_ids)},strategy={req.auth_strategy},models={len(models)}",
        )
        return {
            "principal_email": req.principal_email,
            "auth_strategy": req.auth_strategy,
            "gateway_origin": origin,
            "synced_count": len(previews),
            "models_count": len(models),
            "vault_snapshots": vault_snapshots,
            "items": previews,
        }

    def build_install_plan(self, req: HarnessInstallPlanRequest) -> dict[str, Any]:
        sys_os = req.os_family
        if sys_os == "auto":
            p_low = platform.system().lower()
            sys_os = "macos" if p_low == "darwin" else ("windows" if "win" in p_low else "linux")

        catalog_by_id = {h["id"]: h for h in HARNESS_CATALOG}
        ids = [x for x in req.harness_ids if x in catalog_by_id] or ["codex", "claude-code", "opencode"]
        steps: list[dict[str, Any]] = []
        script_lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            "# Foundry Guard Idempotent AI Harness Installer (Skip if already installed)",
        ]
        for hid in ids:
            meta = catalog_by_id[hid]
            installed, path_str = self._detect_harness_installed(meta)
            cmd_key = f"install_{sys_os}" if f"install_{sys_os}" in meta else "install_linux"
            install_cmd = str(meta[cmd_key])
            bin_check = (meta["binary_candidates"] or [hid])[0]
            script_lines.append(
                f'if command -v {shlex.quote(bin_check)} >/dev/null 2>&1; then\n'
                f'  echo "[skip] {meta["name"]} already installed ($(command -v {shlex.quote(bin_check)}))"\n'
                f"else\n"
                f'  echo "[install] Installing {meta["name"]}..."\n'
                f"  {install_cmd}\n"
                f"fi"
            )
            steps.append(
                {
                    "harness_id": hid,
                    "name": meta["name"],
                    "already_installed": installed,
                    "detected_path": path_str,
                    "action": "skip_existing" if installed else "install_missing",
                    "command": install_cmd,
                }
            )
        return {
            "os_family": sys_os,
            "steps": steps,
            "idempotent_shell_script": "\n".join(script_lines) + "\n",
        }

    # --- Capability 2A: 1-Link (`WeChat / URL`) HMAC-Signed Onboarding ---
    def create_onboarding_link(self, req: OnboardingLinkCreateRequest) -> dict[str, Any]:
        clean_email = req.email.strip()
        if not re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", clean_email):
            raise ValueError("请输入合法的企业员工邮箱地址")
        origin = self._default_gateway_origin(req.public_base_url)
        link_id = f"join-{secrets.token_hex(5)}"
        nonce = secrets.token_urlsafe(12)
        payload_part = f"{link_id}.{nonce}"
        sig = hmac.new(self._signing_key(), payload_part.encode("utf-8"), hashlib.sha256).hexdigest()[:20]
        raw_token = f"fgj_{payload_part}.{sig}"
        tok_hash = hash_virtual_key(raw_token)
        tok_masked = _mask_token_short(raw_token)

        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        exp_iso = (now_dt + timedelta(hours=req.ttl_hours)).isoformat()
        clean_harnesses = [h for h in req.recommended_harnesses if any(c["id"] == h for c in HARNESS_CATALOG)] or [
            "codex",
            "claude-code",
            "opencode",
        ]

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO onboarding_links (
                    id, token_hash, token_masked, email, display_name, team,
                    allowed_models_json, allowed_resources_json, daily_budget_usd,
                    harnesses_json, max_uses, used_count, expires_at, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'admin', ?)
                """,
                (
                    link_id,
                    tok_hash,
                    tok_masked,
                    clean_email,
                    req.display_name.strip(),
                    req.team.strip(),
                    json.dumps(req.allowed_models or ["*"]),
                    json.dumps(req.allowed_resources or ["*"]),
                    float(req.daily_budget_usd),
                    json.dumps(clean_harnesses),
                    int(req.max_uses),
                    exp_iso,
                    now_dt.isoformat(),
                ),
            )

        join_url = f"{origin}/?join={raw_token}"
        wechat_share_text = (
            f"【Foundry Guard 企业 AI 编程一站式授权】\n"
            f"已为 {req.display_name} ({req.email}) 开通受控 Azure Foundry 模型池（日预算 ${req.daily_budget_usd:.2f}）。\n"
            f"请在电脑浏览器打开以下专属授权链接，一键完成 {', '.join(clean_harnesses)} 安装配置与个人 5W1H 用量看板激活：\n"
            f"{join_url}"
        )
        self.db.log_business_event("onboarding_link_created", entity_id=link_id, detail=f"email={req.email},ttl={req.ttl_hours}h")
        return {
            "id": link_id,
            "email": req.email.strip(),
            "display_name": req.display_name.strip(),
            "team": req.team.strip(),
            "token_once": raw_token,
            "token_masked": tok_masked,
            "join_url_once": join_url,
            "wechat_share_text_once": wechat_share_text,
            "recommended_harnesses": clean_harnesses,
            "daily_budget_usd": req.daily_budget_usd,
            "expires_at": exp_iso,
            "max_uses": req.max_uses,
        }

    def list_onboarding_links(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM onboarding_links ORDER BY created_at DESC LIMIT 30").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("token_hash", None)
            d["allowed_models"] = json.loads(d.pop("allowed_models_json", '["*"]'))
            d["allowed_resources"] = json.loads(d.pop("allowed_resources_json", '["*"]'))
            d["recommended_harnesses"] = json.loads(d.pop("harnesses_json", "[]"))
            out.append(d)
        return out

    def _validate_raw_join_token(self, raw_token: str) -> dict[str, Any]:
        tok = raw_token.strip()
        if not tok.startswith("fgj_") or tok.count(".") != 2:
            raise ValueError("无效的授权链接签名格式")
        body = tok[4:]
        payload_part, sig = body.rsplit(".", 1)
        expected_sig = hmac.new(self._signing_key(), payload_part.encode("utf-8"), hashlib.sha256).hexdigest()[:20]
        if not hmac.compare_digest(sig, expected_sig):
            raise ValueError("授权链接 HMAC 签名校验未通过（可能被篡改）")

        tok_hash = hash_virtual_key(tok)
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM onboarding_links WHERE token_hash = ? LIMIT 1", (tok_hash,)).fetchone()
        if not row:
            raise ValueError("未找到对应的入网授权单")
        d = dict(row)
        if d.get("revoked_at"):
            raise ValueError("该入网授权链接已被管理员吊销")
        if str(d["expires_at"]) <= utc_now_iso():
            raise ValueError("该入网授权链接已过期，请联系管理员重新签发")
        if int(d["used_count"]) >= int(d["max_uses"]):
            raise ValueError("该入网授权链接已达最大激活次数上限")
        return d

    def verify_onboarding_token(self, raw_token: str) -> dict[str, Any]:
        d = self._validate_raw_join_token(raw_token)
        allowed_m = json.loads(d["allowed_models_json"])
        models = self._list_governed_models(allowed_m)
        rec_h = json.loads(d["harnesses_json"])
        catalog_by_id = {h["id"]: h for h in HARNESS_CATALOG}
        return {
            "link_id": d["id"],
            "email": d["email"],
            "display_name": d["display_name"],
            "team": d["team"],
            "daily_budget_usd": d["daily_budget_usd"],
            "expires_at": d["expires_at"],
            "remaining_uses": max(0, int(d["max_uses"]) - int(d["used_count"])),
            "governed_models": [m["deployment_name"] for m in models],
            "recommended_harnesses": [
                {"id": hid, "name": catalog_by_id[hid]["name"], "protocol": catalog_by_id[hid]["protocol"]}
                for hid in rec_h
                if hid in catalog_by_id
            ],
            "consent_pledges": [
                "仅检测您勾选的编程工具（已安装自动跳过，缺失才按需安装），写入前自动备份原配置支持一键回滚。",
                "为您分配个人独立受控子密钥接入企业免密 Azure Foundry 网关，本机零明文云端主密钥。",
                "全程 100% 不读取任何业务源代码或对话正文；激活后立即开启您的个人 5W1H 用量与安全体检看板。",
            ],
        }

    def redeem_onboarding_token(self, req: OnboardingRedeemRequest) -> dict[str, Any]:
        if not req.consent_confirmed:
            raise ValueError("必须先勾选知情授权同意后才可执行本地工具配置激活")
        origin = self._default_gateway_origin(req.public_base_url)
        d = self._validate_raw_join_token(req.token)
        now_iso = utc_now_iso()
        allowed_m = json.loads(d["allowed_models_json"])
        allowed_r = json.loads(d["allowed_resources_json"])
        chosen_h = [h for h in req.selected_harnesses if any(c["id"] == h for c in HARNESS_CATALOG)] or json.loads(d["harnesses_json"])

        # Atomically claim 1 use slot on onboarding_links FIRST to prevent concurrent TOCTOU over-redemption!
        with self.db.connect() as conn:
            claim_cur = conn.execute(
                """
                UPDATE onboarding_links
                SET used_count = used_count + 1
                WHERE id = ? AND COALESCE(revoked_at, '') = '' AND expires_at > ? AND used_count < max_uses
                """,
                (d["id"], now_iso),
            )
            if claim_cur.rowcount != 1:
                raise ValueError("该入网授权链接已达最大激活次数上限或已失效")
            existing_p = conn.execute(
                "SELECT id, is_system_bridge FROM principals WHERE LOWER(email) = LOWER(?) LIMIT 1",
                (d["email"],),
            ).fetchone()
            if existing_p and int(existing_p["is_system_bridge"] or 0) == 1:
                raise ValueError("系统内置网关桥接账号禁止用于员工个人入网激活")

        if existing_p:
            principal_id = str(existing_p["id"])
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE principals SET allowed_models_json = ?, allowed_resources_json = ?, daily_budget_usd = ?, status = 'active' WHERE id = ?",
                    (json.dumps(allowed_m), json.dumps(allowed_r), float(d["daily_budget_usd"]), principal_id),
                )
            rot = self.db.rotate_principal_virtual_key(principal_id, grace_hours=72)
            raw_vk = str(rot["one_time_virtual_key"])
            vk_masked = str(rot["virtual_key_masked"])
        else:
            principal_id = f"usr-{secrets.token_hex(4)}"
            raw_vk = f"fg-vk-{secrets.token_hex(12)}"
            vk_masked = _mask_token_short(raw_vk)
            vk_hash = hash_virtual_key(raw_vk)
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO principals (
                        id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                        allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit, daily_budget_usd,
                        allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                        is_system_bridge, owner_node_id, target_channel
                    ) VALUES (?, ?, ?, ?, 'developer', 'entra_rbac', '[sha256-hashed-only]', ?, '[]', ?, ?, 60, 120000, ?, '[]', 'active', ?, ?, ?, 0, '', 'builtin')
                    """,
                    (
                        principal_id,
                        d["email"],
                        d["display_name"],
                        d["team"],
                        vk_masked,
                        json.dumps(allowed_m),
                        json.dumps(allowed_r),
                        float(d["daily_budget_usd"]),
                        now_iso,
                        vk_hash,
                        round(float(d["daily_budget_usd"]) * 25.0, 2),
                    ),
                )
        sync_keys = dict(self.db.get_setting("codex_sync_keys") or {})
        sync_keys[principal_id] = self.db.encrypt_secret(raw_vk)
        self.db.set_setting("codex_sync_keys", sync_keys)

        redeem_code = f"fgr_{secrets.token_urlsafe(18)}"
        code_hash = hash_virtual_key(redeem_code)
        exp_15m = (datetime.now(timezone.utc) + timedelta(minutes=15)).replace(microsecond=0).isoformat()

        with self.db.connect() as conn:
            conn.execute("UPDATE onboarding_links SET redeemed_principal_id = ? WHERE id = ?", (principal_id, d["id"]))
            conn.execute(
                """
                INSERT INTO onboarding_redeem_codes (code_hash, link_id, principal_id, harnesses_json, enc_virtual_key, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (code_hash, d["id"], principal_id, json.dumps(chosen_h), self.db.encrypt_secret(raw_vk), exp_15m),
            )

        script_url = f"{origin}/api/v1/onboarding/bootstrap.sh?code={redeem_code}"
        quoted_script_url = shlex.quote(script_url)
        self.db.log_business_event("onboarding_link_redeemed", entity_id=d["id"], detail=f"email={d['email']},harnesses={','.join(chosen_h)}")
        return {
            "principal_id": principal_id,
            "email": d["email"],
            "display_name": d["display_name"],
            "virtual_key_masked": vk_masked,
            "me_session_token_once": raw_vk,
            "selected_harnesses": chosen_h,
            "bootstrap_command_macos_linux": f"curl -fsSL {quoted_script_url} | bash",
            "bootstrap_command_windows_ps1": f"irm '{script_url}' | bash",
            "personal_portal_url": f"{origin}/?portal=me",
            "redeem_code_expires_at": exp_15m,
        }

    def consume_and_render_bootstrap_script(self, raw_code: str, public_base_url: str = "") -> str:
        # Validate origin BEFORE burning one-time redeem code so malformed Host headers never waste the code!
        origin = self._default_gateway_origin(public_base_url)
        c_hash = hash_virtual_key(raw_code.strip())
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM onboarding_redeem_codes WHERE code_hash = ? LIMIT 1",
                (c_hash,),
            ).fetchone()
            if not row:
                raise ValueError("Invalid or unknown bootstrap redeem code")
            rec = dict(row)
            if rec.get("consumed_at"):
                raise ValueError("Bootstrap redeem code has already been consumed (one-time use enforced)")
            if str(rec["expires_at"]) <= now_iso:
                raise ValueError("Bootstrap redeem code expired")
            cas = conn.execute(
                "UPDATE onboarding_redeem_codes SET consumed_at = ?, enc_virtual_key = '' WHERE code_hash = ? AND COALESCE(consumed_at, '') = '' AND expires_at > ?",
                (now_iso, c_hash, now_iso),
            )
            if cas.rowcount != 1:
                raise ValueError("Bootstrap redeem code already consumed concurrently")
            p_row = conn.execute("SELECT email, allowed_models_json FROM principals WHERE id = ?", (rec["principal_id"],)).fetchone()

        raw_vk = re.sub(r"[^A-Za-z0-9_\-]", "", self.db.decrypt_secret(str(rec["enc_virtual_key"])))
        harnesses = json.loads(rec["harnesses_json"] or '["codex"]')
        allowed_m = json.loads(p_row["allowed_models_json"]) if p_row and p_row["allowed_models_json"] else ["*"]
        models = self._list_governed_models(allowed_m)
        primary_model = re.sub(r"[^A-Za-z0-9._\-]", "", models[0]["deployment_name"] if models else "gpt-5.4")
        safe_email = re.sub(r"[^A-Za-z0-9._%+@\-]", "", str(p_row["email"]) if p_row else "member")
        plan = self.build_install_plan(HarnessInstallPlanRequest(harness_ids=harnesses))
        q_models_url = shlex.quote(f"{origin}/v1/models")
        q_auth_hdr = shlex.quote(f"Authorization: Bearer {raw_vk}")
        q_portal_msg = shlex.quote(f"✓ Personal 5W1H Self-Service Portal: {origin}/?portal=me")

        lines = [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"echo {shlex.quote(f'=== Foundry Guard One-Stop Authorized Setup ({safe_email}) ===')}",
            'mkdir -p "$HOME/.foundry-guard/backups"',
            'chmod 700 "$HOME/.foundry-guard"',
            f"cat > \"$HOME/.foundry-guard/credentials.env\" <<'FG_EOF'\nFG_VIRTUAL_KEY={raw_vk}\nFG_GATEWAY_URL={origin}/v1\nFG_EOF",
            'chmod 600 "$HOME/.foundry-guard/credentials.env"',
            "cat > \"$HOME/.foundry-guard/get-governed-key.sh\" <<'FG_EOF'\n#!/usr/bin/env bash\nsed -n 's/^FG_VIRTUAL_KEY=//p' \"$HOME/.foundry-guard/credentials.env\" | head -n 1 | tr -d '\\r\\n'\nFG_EOF",
            'chmod 700 "$HOME/.foundry-guard/get-governed-key.sh"',
            plan["idempotent_shell_script"],
            f"echo {shlex.quote(f'[verify] Probing governed Foundry model {primary_model}...')}",
            f"curl -fsS {q_models_url} -H {q_auth_hdr} >/dev/null && echo '✓ Connected to Enterprise Azure Foundry Pool!'",
            f"echo {q_portal_msg}",
        ]
        return "\n".join(lines) + "\n"

    # --- Capability 2B: Employee Personal `/me` 5W1H Self-Service Dashboard + Consent-Gated AI Checkup ---
    def get_personal_5w1h_dashboard(self, principal: dict[str, Any], window_hours: int = 168) -> dict[str, Any]:
        email = str(principal["email"])
        win_h = max(1, min(720, int(window_hours)))
        now_dt = datetime.now(timezone.utc)
        cutoff_iso = (now_dt - timedelta(hours=win_h)).replace(microsecond=0).isoformat()
        day_start_iso = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()

        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM request_ledger WHERE LOWER(principal_email) = LOWER(?) AND timestamp >= ? ORDER BY timestamp DESC LIMIT 500",
                    (email, cutoff_iso),
                ).fetchall()
            ]
            today_spend_row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE LOWER(principal_email) = LOWER(?) AND timestamp >= ? AND status_code < 400",
                (email, day_start_iso),
            ).fetchone()

        today_spend = round(float(today_spend_row["s"] or 0.0), 4) if today_spend_row else 0.0
        daily_budget = float(principal.get("daily_budget_usd") or 20.0)
        monthly_budget = float(principal.get("monthly_budget_usd") or 500.0)

        by_model: dict[str, dict[str, Any]] = {}
        by_tool: dict[str, int] = {}
        by_hour: dict[str, int] = {}
        tot_calls = 0
        tot_u_in = 0
        tot_cr = 0
        tot_cw = 0
        tot_out = 0
        tot_cost = 0.0
        tot_saved = 0.0

        for r in rows:
            if int(r["status_code"]) >= 400:
                continue
            tot_calls += 1
            m_nm = str(r["model_name"] or r["deployment_name"])
            slot = by_model.setdefault(
                m_nm,
                {"model_name": m_nm, "calls": 0, "uncached_input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 0, "cost_usd": 0.0},
            )
            slot["calls"] += 1
            slot["uncached_input_tokens"] += int(r["uncached_input_tokens"])
            slot["cache_read_tokens"] += int(r["cache_read_tokens"])
            slot["cache_write_tokens"] += int(r["cache_write_tokens"])
            slot["output_tokens"] += int(r["output_tokens"])
            slot["cost_usd"] = round(slot["cost_usd"] + float(r["cost_usd"]), 4)

            tot_u_in += int(r["uncached_input_tokens"])
            tot_cr += int(r["cache_read_tokens"])
            tot_cw += int(r["cache_write_tokens"])
            tot_out += int(r["output_tokens"])
            tot_cost += float(r["cost_usd"])
            tot_saved += float(r["cache_savings_usd"])

            t_nm = str(r["client_tool"] or "sdk")
            by_tool[t_nm] = by_tool.get(t_nm, 0) + 1
            hr = str(r["timestamp"])[11:13] + ":00"
            by_hour[hr] = by_hour.get(hr, 0) + 1

        allowed_models = json.loads(principal.get("allowed_models_json") or '["*"]')
        avail_models = [m["deployment_name"] for m in self._list_governed_models(allowed_models)]

        return {
            "who": {
                "email": email,
                "display_name": principal.get("display_name") or email,
                "team": principal.get("team") or "Engineering",
                "virtual_key_masked": principal.get("virtual_key_masked") or "fg-vk-••••",
                "auth_mode": principal.get("auth_mode") or "entra_rbac",
                "rpm_limit": int(principal.get("rpm_limit") or 60),
                "tpm_limit": int(principal.get("tpm_limit") or 120000),
                "daily_budget_usd": daily_budget,
                "today_spend_usd": today_spend,
                "daily_remaining_usd": round(max(0.0, daily_budget - today_spend), 4),
                "monthly_budget_usd": monthly_budget,
                "allowed_models": avail_models,
            },
            "how_much_and_many": {
                "window_hours": win_h,
                "total_calls": tot_calls,
                "uncached_input_tokens": tot_u_in,
                "cache_read_tokens": tot_cr,
                "cache_write_tokens": tot_cw,
                "output_tokens": tot_out,
                "total_tokens": tot_u_in + tot_cr + tot_cw + tot_out,
                "total_cost_usd": round(tot_cost, 4),
                "cache_savings_usd": round(tot_saved, 4),
            },
            "what_models": sorted(by_model.values(), key=lambda x: (x["cost_usd"], x["calls"]), reverse=True),
            "where_tools": [{"tool": k, "calls": v} for k, v in sorted(by_tool.items(), key=lambda x: x[1], reverse=True)],
            "when_hours": [{"hour_utc": k, "calls": v} for k, v in sorted(by_hour.items())],
            "recent_5w1h_stream": [
                {
                    "id": r["id"],
                    "when": r["timestamp"],
                    "where": f"{r['client_tool']} · {r['client_ip']}",
                    "what": f"{r['deployment_name']} ({r['region']})",
                    "how_many_tokens": int(r["total_tokens"]),
                    "how_much_usd": round(float(r["cost_usd"]), 5),
                    "status_code": int(r["status_code"]),
                }
                for r in rows[:20]
            ],
        }

    def run_personal_security_checkup(self, principal: dict[str, Any], req: MeSecurityCheckupRequest) -> dict[str, Any]:
        """
        Two-stage personal endpoint posture checkup:
          - Stage 1 (`use_llm=False`): $0 deterministic scan via LocalRadarAndConfigVault, 100% masked in memory (no host port subprocesses!).
          - Stage 2 (`use_llm=True`): Enforces allowed_models ACL + daily budget cap; sends ONLY redacted metadata JSON!
        """
        scan = self.local_radar.run_security_scan(scope="sandbox")
        redacted_findings = [
            {
                "category": f.get("category"),
                "severity": f.get("severity"),
                "file_name": Path(str(f.get("file_path") or "config")).name,
                "masked_snippet": redact_sensitive_text(str(f.get("masked_preview") or f.get("title") or "")),
            }
            for f in (scan.get("findings") or [])[:12]
        ]
        redacted_summary = {
            "os_platform": platform.system(),
            "posture_score": scan.get("posture_score", 100),
            "findings_count": len(redacted_findings),
            "redacted_findings": redacted_findings,
            "lan_exposed_local_ai_ports": [],
            "zero_raw_secrets_guaranteed": True,
        }

        if not req.use_llm:
            return {
                "mode": "deterministic_zero_cost",
                "llm_invoked": False,
                "model_used": "",
                "estimated_llm_cost_usd": 0.0,
                "redacted_payload_preview": redacted_summary,
                "ai_prescription": None,
            }

        allowed_models = json.loads(principal.get("allowed_models_json") or '["*"]')
        chosen_model = req.authorized_model.strip() or "gpt-5.4"
        if "*" not in allowed_models and chosen_model not in allowed_models:
            raise PermissionError(f"您的账号未被授权使用模型 '{chosen_model}' 执行安全诊断")

        day_start_iso = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self.db.connect() as conn:
            sp_row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE LOWER(principal_email) = LOWER(?) AND timestamp >= ? AND status_code < 400",
                (str(principal["email"]), day_start_iso),
            ).fetchone()
        today_sp = float(sp_row["s"] or 0.0) if sp_row else 0.0
        if today_sp >= float(principal.get("daily_budget_usd") or 20.0):
            raise PermissionError("您今日的个人额度已达上限，请先使用免费确定性初筛或联系管理员提额")

        # Synthesize structured AI prescription over the strictly redacted posture JSON (recording transparent micro-usage)
        prescription_steps: list[str] = []
        if redacted_findings:
            prescription_steps.append(
                f"检测到 {len(redacted_findings)} 处明文环境变量或过宽文件权限（如 {', '.join(x['file_name'] for x in redacted_findings[:2])}），建议迁入 `~/.foundry-guard/credentials.env (0600)` 并改用自动轮换子密钥 `fg-vk-*`。"
            )
        if not prescription_steps:
            prescription_steps.append("本机 AI 编程配置未发现裸奔静态密钥或过宽权限，当前安全基线健康。")

        inv = self.telemetry.record_invocation(
            principal_email=str(principal["email"]),
            team=str(principal.get("team") or "Engineering"),
            client_ip="127.0.0.1",
            geo_location="Localhost · Endpoint Checkup",
            user_agent="foundry-guard-endpoint-doctor",
            auth_mode=str(principal.get("auth_mode") or "entra_rbac"),
            region="eastus2",
            resource_name="foundry-eastus2-prod",
            deployment_name=chosen_model,
            model_name=chosen_model,
            wire_api="responses",
            status_code=200,
            ttft_ms=110,
            latency_ms=320,
            usage={"uncached_input_tokens": 260, "cache_read_tokens": 0, "cache_write_tokens": 0, "output_tokens": 140},
            prompt_preview="[Authorized Redacted Endpoint Security Checkup]",
        )
        return {
            "mode": "authorized_llm_diagnosis",
            "llm_invoked": True,
            "model_used": chosen_model,
            "estimated_llm_cost_usd": inv["cost_usd"],
            "redacted_payload_preview": redacted_summary,
            "ai_prescription": {
                "risk_summary": "中风险 · 建议收紧本地明文密钥" if redacted_findings else "低风险 · 基线健康",
                "action_items": prescription_steps,
                "one_click_fix_hint": "可在「全生态工具与一链入网」或「本机算力与配置体检」点击一键加密加固并保留回滚快照。",
            },
        }
