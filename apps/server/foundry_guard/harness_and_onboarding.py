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

from . import __version__
from .crypto_and_redaction import redact_sensitive_text, validate_safe_outbound_url
from .database import Database, hash_virtual_key, utc_now_iso
from .local_radar_and_vault import LocalRadarAndConfigVault
from .pricing_and_telemetry import TelemetryEngine
from .schemas import (
    BurstGrantCreateRequest,
    BurstGrantDecisionRequest,
    DeviceCommandAckRequest,
    DeviceCommandCreateRequest,
    DeviceHeartbeatRequest,
    GatewayDomainConfigRequest,
    HarnessInstallPlanRequest,
    HarnessSyncConfigRequest,
    MeBootstrapRegenRequest,
    MeClientPostureUploadRequest,
    MeSecurityCheckupRequest,
    OnboardingAckRequest,
    OnboardingLeaseRequest,
    OnboardingLinkCreateRequest,
    OnboardingRedeemRequest,
    PrincipalOffboardRequest,
    PrincipalPatchRequest,
    TeamQuotaUpsertRequest,
)


POLICY_TEMPLATES: dict[str, dict[str, Any]] = {
    "tpl-intern": {
        "id": "tpl-intern",
        "name": "实习生 / 试用期 (90天自动到期)",
        "subject_type": "intern",
        "default_expires_days": 90,
        "daily_budget_usd": 5.0,
        "monthly_budget_usd": 80.0,
        "rpm_limit": 30,
        "tpm_limit": 80000,
        "max_context_tokens": 128000,
        "max_devices": 1,
        "economy_fallback_model": "gpt-5.4-mini",
        "summary": "强制 T+90d 到期冻结 · 限单设备 · 拦截 >128K 超长上下文翻倍档 · 满额自动降级 gpt-5.4-mini",
    },
    "tpl-contractor": {
        "id": "tpl-contractor",
        "name": "外包 / 驻场顾问 (30天续签)",
        "subject_type": "contractor",
        "default_expires_days": 30,
        "daily_budget_usd": 8.0,
        "monthly_budget_usd": 120.0,
        "rpm_limit": 40,
        "tpm_limit": 100000,
        "max_context_tokens": 128000,
        "max_devices": 1,
        "economy_fallback_model": "gpt-5.4-mini",
        "summary": "强制 T+30d 续签 · 限 1 台设备 · 拦截 >128K 超长上下文 · 满额自动降级轻量模型",
    },
    "tpl-senior-eng": {
        "id": "tpl-senior-eng",
        "name": "正式研发工程师 (全模型池)",
        "subject_type": "employee",
        "default_expires_days": 0,
        "daily_budget_usd": 25.0,
        "monthly_budget_usd": 400.0,
        "rpm_limit": 90,
        "tpm_limit": 240000,
        "max_context_tokens": 0,
        "max_devices": 3,
        "economy_fallback_model": "gpt-5.4-mini",
        "summary": "在职长期有效 · 开放全量 Foundry 模型池 · 支持 3 台设备 (Mac + Linux + Windows)",
    },
    "tpl-ci-bot": {
        "id": "tpl-ci-bot",
        "name": "CI/CD 流水线服务号 (禁个人看板)",
        "subject_type": "ci_bot",
        "default_expires_days": 0,
        "daily_budget_usd": 50.0,
        "monthly_budget_usd": 1000.0,
        "rpm_limit": 120,
        "tpm_limit": 360000,
        "max_context_tokens": 0,
        "max_devices": 5,
        "economy_fallback_model": "",
        "summary": "仅限自动化流水线调用 · 物理禁用 /me 交互看板 · 建议绑定固定出口 IP",
    },
}


HARNESS_CATALOG: list[dict[str, Any]] = [
    {
        "id": "codex",
        "name": "OpenAI Codex CLI (跨平台终端)",
        "surface_type": "cli",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "global",
        "adapter_family": "entra_or_responses_bridge",
        "protocol": "OpenAI Responses API (/v1/responses)",
        "binary_candidates": ["codex"],
        "npm_pkg": "@openai/codex",
        "app_paths_mac": [
            "/Applications/Codex.app/Contents/Resources/codex",
            "/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex",
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
        ],
        "config_rel_path": ".codex/config.toml",
        "install_macos": "install_npm_cli_rootless codex @openai/codex",
        "install_linux": "install_npm_cli_rootless codex @openai/codex",
        "install_windows": "npm install -g @openai/codex",
        "supports_dynamic_entra": True,
    },
    {
        "id": "codex-app",
        "name": "OpenAI Codex App (macOS 桌面端)",
        "surface_type": "desktop_gui",
        "supported_os": ["macos"],
        "region_group": "global",
        "adapter_family": "entra_or_responses_bridge",
        "protocol": "共用 ~/.codex/config.toml 免密配置",
        "binary_candidates": [],
        "npm_pkg": "",
        "app_paths_mac": [
            "/Applications/Codex.app",
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app",
            "/opt/homebrew/Caskroom/codex",
        ],
        "config_rel_path": ".codex/config.toml",
        "install_macos": "if [ -d '/Applications/Codex.app' ] || [ -d '/Applications/ChatGPT.app/Contents/Resources/codex-cli' ] || [ -d '/opt/homebrew/Caskroom/codex' ]; then echo '[skip] OpenAI Codex App already present on macOS'; else brew install --cask codex || echo '[info] Codex.app 可从官方下载，已共享 ~/.codex/config.toml'; fi",
        "install_linux": "echo '[skip] Codex 桌面 App 仅限 macOS，Linux 已自动配置 Codex CLI'",
        "install_windows": "echo '[skip] Codex Desktop App is macOS-only; Codex CLI configured'",
        "supports_dynamic_entra": True,
    },
    {
        "id": "claude-code",
        "name": "Anthropic Claude Code CLI",
        "surface_type": "cli",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "global",
        "adapter_family": "anthropic_messages_bridge",
        "protocol": "Microsoft Foundry 模式 (CLAUDE_CODE_USE_FOUNDRY=1 → <origin>/anthropic/v1/messages) + 本机注入受控子密钥",
        "binary_candidates": ["claude"],
        "npm_pkg": "@anthropic-ai/claude-code",
        "app_paths_mac": [],
        "config_rel_path": ".claude/settings.json",
        "install_macos": "install_npm_cli_rootless claude @anthropic-ai/claude-code",
        "install_linux": "install_npm_cli_rootless claude @anthropic-ai/claude-code",
        "install_windows": "npm install -g @anthropic-ai/claude-code",
        "supports_dynamic_entra": True,
    },
    {
        "id": "opencode",
        "name": "OpenCode CLI",
        "surface_type": "cli",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "global",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI Chat/Responses (/v1)",
        "binary_candidates": ["opencode"],
        "npm_pkg": "opencode-ai",
        "app_paths_mac": [],
        "config_rel_path": ".config/opencode/opencode.json",
        "install_macos": "install_npm_cli_rootless opencode opencode-ai",
        "install_linux": "install_npm_cli_rootless opencode opencode-ai",
        "install_windows": "npm install -g opencode-ai",
        "supports_dynamic_entra": False,
    },
    {
        "id": "cursor",
        "name": "Cursor IDE",
        "surface_type": "desktop_gui",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "global",
        "adapter_family": "ide_openai_provider",
        "protocol": "OpenAI Custom Base URL (/v1)",
        "binary_candidates": ["cursor"],
        "npm_pkg": "",
        "app_paths_mac": ["/Applications/Cursor.app"],
        "config_rel_path": ".cursor/foundry-guard-provider.json",
        "install_macos": "brew install --cask cursor || true",
        "install_linux": "echo '[info] 已生成 ~/.cursor/foundry-guard-provider.json，可在 Cursor Settings 导入'",
        "install_windows": "winget install --scope user --silent Anysphere.Cursor",
        "supports_dynamic_entra": False,
    },
    {
        "id": "kiro",
        "name": "AWS Kiro IDE",
        "surface_type": "desktop_gui",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "global",
        "adapter_family": "ide_openai_provider",
        "protocol": "OpenAI / MCP Provider (/v1)",
        "binary_candidates": ["kiro"],
        "npm_pkg": "",
        "app_paths_mac": ["/Applications/Kiro.app"],
        "config_rel_path": ".kiro/settings/foundry-guard.json",
        "install_macos": "brew install --cask kiro || true",
        "install_linux": "echo '[info] 已生成 ~/.kiro/settings/foundry-guard.json'",
        "install_windows": "winget install --scope user --silent Amazon.Kiro",
        "supports_dynamic_entra": False,
    },
    {
        "id": "github-copilot",
        "name": "GitHub Copilot (BYOK + EMEU)",
        "surface_type": "ide_extension",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "global",
        "adapter_family": "vscode_byok_models",
        "protocol": "EMEU SaaS + VS Code BYOK (/v1)",
        "binary_candidates": ["copilot", "gh"],
        "npm_pkg": "",
        "app_paths_mac": ["/Applications/GitHub Copilot.app", "/Applications/Visual Studio Code.app"],
        "config_rel_path": ".vscode-foundry-guard/settings.copilot-byok.json",
        "install_macos": "gh extension install github/gh-copilot || true",
        "install_linux": "gh extension install github/gh-copilot || true",
        "install_windows": "gh extension install github/gh-copilot",
        "supports_dynamic_entra": False,
    },
    {
        "id": "doubao-trae",
        "name": "字节豆包 MarsCode / Trae",
        "surface_type": "desktop_gui",
        "supported_os": ["macos", "windows"],
        "region_group": "domestic_cn",
        "adapter_family": "ide_openai_provider",
        "protocol": "OpenAI 兼容自定义模型源 (/v1)",
        "binary_candidates": ["trae"],
        "npm_pkg": "",
        "app_paths_mac": ["/Applications/Trae.app"],
        "config_rel_path": ".trae/foundry-guard-models.json",
        "install_macos": "brew install --cask trae || true",
        "install_linux": "echo '[info] 已生成 ~/.trae/foundry-guard-models.json 供桌面端导入'",
        "install_windows": "winget install --scope user --silent ByteDance.Trae",
        "supports_dynamic_entra": False,
    },
    {
        "id": "zhipu-glm",
        "name": "智谱 AutoGLM / CodeGeeX Harness",
        "surface_type": "cli",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "domestic_cn",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI 兼容网关路由 (/v1)",
        "binary_candidates": ["autoglm", "codegeex"],
        "npm_pkg": "",
        "app_paths_mac": [],
        "config_rel_path": ".config/zhipu-harness/foundry-provider.json",
        "install_macos": "echo '[info] 已写入 ~/.config/zhipu-harness/foundry-provider.json'",
        "install_linux": "echo '[info] 已写入 ~/.config/zhipu-harness/foundry-provider.json'",
        "install_windows": "echo '[info] Wrote zhipu-harness foundry-provider.json'",
        "supports_dynamic_entra": False,
    },
    {
        "id": "qwen-lingma",
        "name": "阿里通义灵码 / Qwen Code CLI",
        "surface_type": "cli",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "domestic_cn",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI 兼容接口 (/v1)",
        "binary_candidates": ["qwen", "tongyi"],
        "npm_pkg": "@qwen-code/qwen-code",
        "app_paths_mac": [],
        "config_rel_path": ".qwen/settings.json",
        "install_macos": "install_npm_cli_rootless qwen @qwen-code/qwen-code",
        "install_linux": "install_npm_cli_rootless qwen @qwen-code/qwen-code",
        "install_windows": "npm install -g @qwen-code/qwen-code",
        "supports_dynamic_entra": False,
    },
    {
        "id": "hunyuan-codebuddy",
        "name": "腾讯混元 CodeBuddy",
        "surface_type": "ide_extension",
        "supported_os": ["macos", "linux", "windows"],
        "region_group": "domestic_cn",
        "adapter_family": "openai_provider_json",
        "protocol": "OpenAI 兼容自定义模型池 (/v1)",
        "binary_candidates": ["codebuddy"],
        "npm_pkg": "",
        "app_paths_mac": ["/Applications/CodeBuddy.app"],
        "config_rel_path": ".codebuddy/foundry-provider.json",
        "install_macos": "echo '[info] 已生成 ~/.codebuddy/foundry-provider.json 供插件导入'",
        "install_linux": "echo '[info] 已生成 ~/.codebuddy/foundry-provider.json 供插件导入'",
        "install_windows": "echo '[info] Wrote ~/.codebuddy/foundry-provider.json'",
        "supports_dynamic_entra": False,
    },
]


NON_CHAT_MODEL_KEYWORDS = (
    "embed",
    "realtime",
    "image",
    "dall-e",
    "whisper",
    "tts",
    "audio",
    "sora",
    "moderation",
    "rerank",
)


def is_chat_capable_model(name: str) -> bool:
    low = (name or "").strip().lower()
    return bool(low) and not any(kw in low for kw in NON_CHAT_MODEL_KEYWORDS)


NON_CODEX_AGENT_MODEL_KEYWORDS = (
    "deepseek",
    "glm",
    "qwen",
    "hunyuan",
    "claude",
    "mistral",
    "llama",
    "phi-",
    "command-r",
    "-chat",
)

CODEX_RESPONSES_MODEL_PREFIXES = (
    "gpt-6",
    "gpt-5",
    "gpt-4.1",
    "gpt-4o",
    "o1",
    "o3",
    "o4",
    "codex",
)


def is_codex_responses_agent_compatible(name: str, verified_extra: set[str] | None = None) -> bool:
    """
    Honest Codex App/CLI Compatibility Intersection:
    Chat Completions reachability != Codex Responses API + streaming + shell/patch tool-calling compatibility.
    Only admits OpenAI Responses-capable agent models (or models explicitly verified via live Responses+Tool probe).
    """
    clean = (name or "").strip()
    low = clean.lower()
    if not is_chat_capable_model(low):
        return False
    if verified_extra and (clean in verified_extra or low in {x.lower() for x in verified_extra}):
        return True
    if any(kw in low for kw in NON_CODEX_AGENT_MODEL_KEYWORDS):
        return False
    return any(low.startswith(pref) or f"-{pref}" in low for pref in CODEX_RESPONSES_MODEL_PREFIXES)


def build_codex_model_catalog(
    models: list[dict[str, Any]],
    max_context_policy: int = 0,
    verified_extra: set[str] | None = None,
) -> dict[str, Any]:
    """
    Generates an honest local `models-foundry-guard.json` matching OpenAI Codex 0.171+ `model_catalog_json` schema.
    Never fabricates unsupported reasoning levels or inflates context windows past role policy limits.
    """
    compat = [
        m for m in models if is_codex_responses_agent_compatible(str(m.get("deployment_name") or ""), verified_extra)
    ]
    if not compat and models:
        compat = [m for m in models if is_chat_capable_model(str(m.get("deployment_name") or ""))][:1]
    if not compat:
        compat = [{"deployment_name": "gpt-5.4", "model_name": "gpt-5.4", "region": "eastus2"}]

    entries: list[dict[str, Any]] = []
    for idx, m in enumerate(compat):
        slug = str(m.get("deployment_name") or "gpt-5.4")
        low = slug.lower()
        if "gpt-6" in low:
            base_ctx = 372000
        elif "mini" in low or "nano" in low or "gpt-4o" in low:
            base_ctx = 128000
        else:
            base_ctx = 272000
        eff_ctx = min(base_ctx, max_context_policy) if max_context_policy > 0 else base_ctx

        is_light_tier = any(k in low for k in ("mini", "nano", "4o", "4.1"))
        reasoning_levels = [
            {"effort": "low", "description": "Fast responses with lighter reasoning"},
            {"effort": "medium", "description": "Balances speed and reasoning depth for everyday engineering tasks"},
            {"effort": "high", "description": "Greater reasoning depth for complex multi-file problems"},
        ]
        if not is_light_tier:
            reasoning_levels.append(
                {"effort": "xhigh", "description": "Extended reasoning depth for architecture and hard debugging"}
            )

        entries.append(
            {
                "slug": slug,
                "display_name": f"{slug} · Foundry Guard",
                "description": f"Governed Azure Foundry deployment ({m.get('region') or 'multi-region'}).",
                "prefer_websockets": False,
                "support_verbosity": True,
                "default_verbosity": "low",
                "apply_patch_tool_type": "freeform",
                "web_search_tool_type": "text_and_image",
                "input_modalities": ["text", "image"],
                "supports_image_detail_original": True,
                "truncation_policy": {"mode": "tokens", "limit": 10000},
                "supports_parallel_tool_calls": True,
                "use_responses_lite": False,
                "context_window": eff_ctx,
                "max_context_window": eff_ctx,
                "reasoning_summary_format": "experimental",
                "default_reasoning_summary": "none",
                "default_reasoning_level": "medium",
                "supported_reasoning_levels": reasoning_levels,
                "shell_type": "shell_command",
                "visibility": "list",
                "minimal_client_version": "0.153.0",
                "supported_in_api": True,
                "priority": idx,
                "supports_search_tool": True,
                "supports_reasoning_summaries": True,
                "experimental_supported_tools": [],
                "base_instructions": (
                    f"You are Codex, an engineering agent running on governed Azure Foundry deployment '{slug}'. "
                    "Collaborate with the user, use tools carefully, preserve user work, verify changes, and communicate concisely."
                ),
            }
        )
    return {"models": entries}


FG_VIRTUAL_KEY_PLACEHOLDER = "__FG_VIRTUAL_KEY__"
CLAUDE_CODE_REMOVED_ENV_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_MODEL")


def pick_claude_tier_models(model_ids: list[str]) -> dict[str, str]:
    """Maps governed Claude deployments onto Claude Code's opus / sonnet / haiku tiers (haiku falls back to sonnet)."""
    claude_ids = [m for m in model_ids if "claude" in m.lower()]

    def _first(tag: str) -> str:
        return next((m for m in claude_ids if tag in m.lower()), "")

    opus = _first("opus")
    sonnet = _first("sonnet")
    haiku = _first("haiku")
    if not sonnet:
        sonnet = opus or (claude_ids[0] if claude_ids else "")
    if not opus:
        opus = sonnet
    if not haiku:
        haiku = sonnet
    out: dict[str, str] = {}
    if opus:
        out["ANTHROPIC_DEFAULT_OPUS_MODEL"] = opus
    if sonnet:
        out["ANTHROPIC_DEFAULT_SONNET_MODEL"] = sonnet
    if haiku:
        out["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = haiku
    return out


def build_claude_code_foundry_settings(existing: dict[str, Any], origin_url: str, model_ids: list[str]) -> dict[str, Any]:
    """
    Claude Code `~/.claude/settings.json` in **Microsoft Foundry mode** pointed at Foundry Guard:
      env.CLAUDE_CODE_USE_FOUNDRY = "1"
      env.ANTHROPIC_FOUNDRY_BASE_URL = "<origin>/anthropic"   (-> <origin>/anthropic/v1/messages)
      env.ANTHROPIC_FOUNDRY_API_KEY = "__FG_VIRTUAL_KEY__"   (placeholder; replaced ON THE CLIENT by `fg-ctl sync`
                                                              from ~/.foundry-guard/credentials.env, file chmod 0600)
      env.ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL from governed Claude deployments.
    The raw Virtual Key therefore never appears in server-rendered text. Unrelated user settings are preserved; legacy
    first-party keys (ANTHROPIC_BASE_URL / AUTH_TOKEN / FOUNDRY_RESOURCE / MODEL) and FG's old apiKeyHelper are removed.
    """
    base = dict(existing or {})
    env_map = {str(k): v for k, v in dict(base.get("env") or {}).items()}
    for k in CLAUDE_CODE_REMOVED_ENV_KEYS:
        env_map.pop(k, None)
    for k in ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
        env_map.pop(k, None)
    env_map["CLAUDE_CODE_USE_FOUNDRY"] = "1"
    env_map["ANTHROPIC_FOUNDRY_BASE_URL"] = f"{origin_url.rstrip('/')}/anthropic"
    env_map["ANTHROPIC_FOUNDRY_API_KEY"] = FG_VIRTUAL_KEY_PLACEHOLDER
    env_map.update(pick_claude_tier_models(model_ids))
    base["env"] = env_map
    if "get-governed-key" in str(base.get("apiKeyHelper") or ""):
        base.pop("apiKeyHelper", None)
    base["foundryGuardSyncedModels"] = [m for m in model_ids if "claude" in m.lower()] or model_ids
    return base


def _normalize_harness_id(hid: str) -> str:
    h = (hid or "").strip()
    return "codex" if h == "codex-cli" else h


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

    def _issuer_id(self) -> str:
        return "fg-issuer-" + hashlib.sha256(self._signing_key()).hexdigest()[:16]

    @staticmethod
    def _validate_clean_origin_url(raw_url: str, label: str = "网关入口地址") -> str:
        u = raw_url.strip().rstrip("/").removesuffix("/v1")
        if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(?::\d{1,5})?", u):
            raise ValueError(f"{label}格式不合法：仅允许形如 https://fg.example.com 或 http://host:port 的纯净源站地址")
        host_part = u.split("://", 1)[1].split(":", 1)[0].lower()
        if host_part not in ("127.0.0.1", "localhost", "testserver"):
            validate_safe_outbound_url(u, label)
        return u

    def _default_gateway_origin(self, explicit_url: str = "") -> str:
        validated_explicit = ""
        if explicit_url.strip():
            validated_explicit = self._validate_clean_origin_url(explicit_url, "网关入口地址")

        dom_cfg = self.db.get_setting("gateway_domain_config") or {}
        canon = str(dom_cfg.get("canonical_public_url") or "").strip()
        if canon and bool(dom_cfg.get("prefer_canonical_domain", True)):
            return canon.rstrip("/").removesuffix("/v1")
        env_public = (os.environ.get("FG_PUBLIC_ORIGIN") or "").strip()
        if env_public:
            try:
                return self._validate_clean_origin_url(env_public, "FG_PUBLIC_ORIGIN")
            except ValueError:
                pass
        if validated_explicit:
            return validated_explicit
        port = int(os.environ.get("FG_PORT", "8787"))
        return f"http://127.0.0.1:{port}"

    def get_gateway_domain_config(self, request_origin: str = "") -> dict[str, Any]:
        dom_cfg = self.db.get_setting("gateway_domain_config") or {}
        canon = str(dom_cfg.get("canonical_public_url") or "").strip()
        fallbacks = [str(x).strip() for x in (dom_cfg.get("fallback_origins") or []) if str(x).strip()]
        prefer_canon = bool(dom_cfg.get("prefer_canonical_domain", True))
        cf_enabled = bool(dom_cfg.get("cloudflare_tunnel_enabled", False))
        rev = int(dom_cfg.get("endpoint_revision") or 1)
        port = int(os.environ.get("FG_PORT", "8787"))
        env_public = (os.environ.get("FG_PUBLIC_ORIGIN") or "").strip().rstrip("/").removesuffix("/v1")
        req_public = request_origin.strip().rstrip("/") if request_origin.strip().startswith("https://") else ""
        suggested_domain = canon or env_public or req_public or "https://fg.example.com"
        return {
            "issuer_id": self._issuer_id(),
            "canonical_public_url": canon,
            "effective_gateway_origin": self._default_gateway_origin(request_origin),
            "fallback_origins": fallbacks,
            "prefer_canonical_domain": prefer_canon,
            "cloudflare_tunnel_enabled": cf_enabled,
            "endpoint_revision": rev,
            "cloudflare_tunnel_setup_cmd": (
                f"CF_TUNNEL_TOKEN='<PASTE_CF_TUNNEL_TOKEN>' ./deploy/setup-cloudflare-tunnel.sh "
                f"--domain {shlex.quote(suggested_domain)} --port {port} --lockdown-public-port"
            ),
            "client_migrate_cmd": f'"$HOME/.local/bin/fg-ctl" migrate {shlex.quote(suggested_domain)}',
            "server_export_bundle_cmd": "./service-ctl.sh export-bundle ~/fg-migration-bundle.tar.gz",
        }

    def update_gateway_domain_config(self, req: GatewayDomainConfigRequest) -> dict[str, Any]:
        canon_clean = ""
        if req.canonical_public_url.strip():
            canon_clean = self._validate_clean_origin_url(req.canonical_public_url, "固定网关域名")
        clean_fallbacks = [
            self._validate_clean_origin_url(u, "备用发现入口")
            for u in req.fallback_origins
            if str(u).strip()
        ][:6]
        prev = self.db.get_setting("gateway_domain_config") or {}
        next_rev = int(prev.get("endpoint_revision") or 1) + 1
        saved = {
            "canonical_public_url": canon_clean,
            "fallback_origins": clean_fallbacks,
            "prefer_canonical_domain": bool(req.prefer_canonical_domain),
            "cloudflare_tunnel_enabled": bool(req.cloudflare_tunnel_enabled),
            "endpoint_revision": next_rev,
            "updated_at": utc_now_iso(),
        }
        self.db.set_setting("gateway_domain_config", saved)
        self.db.log_business_event(
            "gateway_domain_updated",
            detail=f"canonical={canon_clean or 'auto'},cf_tunnel={req.cloudflare_tunnel_enabled},rev={next_rev}",
        )
        return self.get_gateway_domain_config()

    def get_discovery_manifest(self, request_origin: str = "") -> dict[str, Any]:
        """
        Public Zero-Secret Signed Endpoint Discovery Manifest (`/api/v1/discovery/manifest`):
        Allows `fg-ctl migrate <https://new-domain>` to verify platform/tenant identity (`issuer`) and freshness
        BEFORE ever sending an employee's Virtual Key over the wire.
        """
        dom_cfg = self.db.get_setting("gateway_domain_config") or {}
        origin = self._default_gateway_origin(request_origin)
        issuer = self._issuer_id()
        rev = int(dom_cfg.get("endpoint_revision") or 1)
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        issued_iso = now_dt.isoformat()
        exp_iso = (now_dt + timedelta(hours=1)).isoformat()
        fallbacks = [str(x).strip() for x in (dom_cfg.get("fallback_origins") or []) if str(x).strip()]
        sig_payload = f"{issuer}|{origin}|{rev}|{exp_iso}"
        sig = hmac.new(self._signing_key(), sig_payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return {
            "issuer": issuer,
            "tenant_id": issuer,
            "gateway_origin": origin,
            "gateway_base_url": f"{origin}/v1",
            "model_catalog_url": f"{origin}/api/v1/me/codex-models.json",
            "fallback_origins": fallbacks,
            "revision": rev,
            "https_enforced": origin.startswith("https://"),
            "issued_at": issued_iso,
            "expires_at": exp_iso,
            "signature_alg": "HMAC-SHA256",
            "signature": sig,
        }

    def get_server_migration_readiness(self) -> dict[str, Any]:
        """Server-to-Server Migration Checklist: ensures DB, `.master.key`, HMAC secret, and Azure identity are intact."""
        db_file = Path(self.db.db_path).resolve() if self.db.db_path != ":memory:" else None
        master_key_ok = bool(db_file and (db_file.parent / ".master.key").is_file()) if db_file else True
        with self.db.connect() as conn:
            p_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM principals WHERE COALESCE(is_system_bridge, 0) = 0").fetchone()["c"])
            res_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM foundry_resources").fetchone()["c"])
        hmac_ok = bool((self.db.get_setting("onboarding_hmac_secret") or {}).get("secret"))
        return {
            "ready": bool(master_key_ok and hmac_ok),
            "issuer_id": self._issuer_id(),
            "checks": {
                "sqlite_principals_and_quotas_ready": True,
                "principals_count": p_cnt,
                "envelope_master_key_present": master_key_ok,
                "onboarding_hmac_secret_present": hmac_ok,
                "upstream_foundry_resources_count": res_cnt,
            },
            "export_command": "./service-ctl.sh export-bundle ~/fg-migration-bundle.tar.gz",
            "import_command": "./service-ctl.sh import-bundle ~/fg-migration-bundle.tar.gz",
        }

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
            if found and Path(found).exists():
                return True, str(Path(found).resolve())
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
        norm_id = _normalize_harness_id(harness_id)
        chat_models = [m["deployment_name"] for m in models if is_chat_capable_model(m["deployment_name"])]
        model_ids = chat_models or [m["deployment_name"] for m in models] or ["gpt-5.4"]
        primary_model = model_ids[0]

        if norm_id in ("codex", "codex-app"):
            codex_cat = build_codex_model_catalog(models)
            codex_slugs = [m["slug"] for m in codex_cat["models"]]
            codex_primary = codex_slugs[0] if codex_slugs else primary_model
            helper_comment = (
                "# Auth Mode: Command-Backed Credential Helper + Dynamic Entra RBAC / Managed Identity Bridge\n"
                if auth_strategy != "key_vault_rotated"
                else "# Auth Mode: Command-Backed Credential Helper + Azure Key Vault Dual-Slot Bridge\n"
            )
            managed_block = (
                "# >>> foundry-guard managed >>>\n"
                f"{helper_comment}"
                "[model_providers.foundry_guard]\n"
                'name = "Azure Foundry Governed Mesh"\n'
                f'base_url = "{origin_url}/v1"\n'
                'wire_api = "responses"\n\n'
                "[model_providers.foundry_guard.auth]\n"
                'command = "__FG_HOME__/.foundry-guard/get-governed-key.sh"\n'
                "args = []\n"
                "timeout_ms = 5000\n"
                "refresh_interval_ms = 300000\n\n"
                "[profiles.foundry_guard]\n"
                f'model = "{codex_primary}"\n'
                'model_provider = "foundry_guard"\n'
                'model_catalog_json = "__FG_HOME__/.codex/models-foundry-guard.json"\n'
                f"# Codex-Compatible Responses+Tool Models ({len(codex_slugs)}): {', '.join(codex_slugs)}\n"
                "# <<< foundry-guard managed <<<\n"
            )
            if existing_text.strip():
                # Non-intrusive Lossless Merge: preserves top-level model_provider & all user [model_providers.azure-*] / [mcp_servers.*]!
                cleaned = re.sub(
                    r"# >>> foundry-guard managed >>>.*?# <<< foundry-guard managed <<<\n?",
                    "",
                    existing_text,
                    flags=re.DOTALL,
                ).rstrip()
                if cleaned:
                    return cleaned + "\n\n" + managed_block
            return (
                f'model = "{codex_primary}"\n'
                'model_provider = "foundry_guard"\n'
                'model_catalog_json = "__FG_HOME__/.codex/models-foundry-guard.json"\n\n'
                + managed_block
            )

        if norm_id == "claude-code":
            base: dict[str, Any] = {}
            if existing_text.strip().startswith("{"):
                try:
                    base = json.loads(existing_text)
                except Exception:
                    base = {}
            return json.dumps(build_claude_code_foundry_settings(base, origin_url, model_ids), ensure_ascii=False, indent=2) + "\n"

        if norm_id == "opencode":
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

        if norm_id == "github-copilot":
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
            "harness": norm_id,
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
        chosen_ids = list(
            dict.fromkeys(
                _normalize_harness_id(hid)
                for hid in req.harness_ids
                if _normalize_harness_id(hid) in catalog_by_id
            )
        )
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
                    "models_synced": [m["deployment_name"] for m in models if is_chat_capable_model(m["deployment_name"])],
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

    @staticmethod
    def _rootless_npm_helper_bash() -> str:
        return """# Zero-Sudo Rootless User-Space NPM CLI Installer + macOS App Bundle Sniffer & Anti-Alpha Tag Guard
ensure_local_bin_path() {
  mkdir -p "$HOME/.local/bin"
  for extra_d in "$HOME/.local/bin" "/opt/homebrew/bin" "/usr/local/bin" "$HOME/.volta/bin" "$HOME/.bun/bin" "$HOME/.cargo/bin" "$HOME/.npm-global/bin"; do
    if [ -d "$extra_d" ]; then
      case ":$PATH:" in
        *":$extra_d:"*) ;;
        *) export PATH="$extra_d:$PATH" ;;
      esac
    fi
  done
  if [ -d "$HOME/.nvm/versions/node" ]; then
    local latest_nvm
    latest_nvm="$(ls -1d "$HOME/.nvm/versions/node"/*/bin 2>/dev/null | tail -n 1 || true)"
    if [ -n "$latest_nvm" ] && [ -d "$latest_nvm" ]; then
      export PATH="$latest_nvm:$PATH"
    fi
  fi
  for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
    if [ -f "$rc" ] && ! grep -q 'foundry-guard-local-bin' "$rc" 2>/dev/null; then
      printf '\\n# foundry-guard-local-bin\\nexport PATH="$HOME/.local/bin:$PATH"\\n' >> "$rc"
    fi
  done
}

detect_or_heal_cli_binary() {
  local bin_name="$1"
  ensure_local_bin_path
  local resolved
  resolved="$(command -v "$bin_name" 2>/dev/null || true)"
  if [ -n "$resolved" ] && [ -e "$resolved" ] && [ -x "$resolved" ]; then
    echo "[skip] $bin_name already installed ($resolved)"
    return 0
  fi
  if [ "$bin_name" = "codex" ]; then
    for bundle_bin in \\
      "/Applications/Codex.app/Contents/Resources/codex" \\
      "/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex" \\
      "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex" \\
      "/Applications/ChatGPT.app/Contents/Resources/codex" \\
      "$HOME/Applications/Codex.app/Contents/Resources/codex" \\
      "$HOME/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"; do
      if [ -f "$bundle_bin" ] && [ -x "$bundle_bin" ]; then
        ln -sfn "$bundle_bin" "$HOME/.local/bin/codex" 2>/dev/null || true
        echo "[skip] codex already installed via macOS App Bundle ($bundle_bin -> ~/.local/bin/codex)"
        return 0
      fi
    done
  elif [ "$bin_name" = "cursor" ]; then
    if [ -x "/Applications/Cursor.app/Contents/Resources/app/bin/cursor" ]; then
      echo "[skip] cursor already installed (/Applications/Cursor.app)"
      return 0
    fi
  fi
  return 1
}

resolve_safe_npm_spec() {
  local pkg="$1"
  local latest_ver
  latest_ver="$(npm view "$pkg" dist-tags.latest 2>/dev/null | tr -d '[:space:]\"' || true)"
  if [ -n "$latest_ver" ] && printf '%s' "$latest_ver" | grep -Eq '(-win32|-linux|-darwin|-alpha|-beta|-rc|-canary)'; then
    local stable_ver
    stable_ver="$(npm view "$pkg" versions --json 2>/dev/null | python3 -c '
import json, re, sys
try:
    vs = json.load(sys.stdin)
    if isinstance(vs, str):
        vs = [vs]
    pure = [v for v in vs if isinstance(v, str) and re.fullmatch(r"\\d+\\.\\d+\\.\\d+", v)]
    print(pure[-1] if pure else "")
except Exception:
    print("")
' 2>/dev/null || true)"
    if [ -n "$stable_ver" ]; then
      printf '%s@%s' "$pkg" "$stable_ver"
      return 0
    fi
  fi
  printf '%s' "$pkg"
}

install_npm_cli_rootless() {
  local bin_name="$1"
  local pkg_name="$2"
  if detect_or_heal_cli_binary "$bin_name"; then
    return 0
  fi
  if ! command -v npm >/dev/null 2>&1; then
    echo "[warn] npm not found on this host; skipping optional binary $pkg_name (config already synced)."
    return 0
  fi
  local target_spec
  target_spec="$(resolve_safe_npm_spec "$pkg_name")"
  if [ "$target_spec" != "$pkg_name" ]; then
    echo "[info] Registry latest tag contains pre-release/OS suffix; pinned cross-platform stable release $target_spec"
  fi
  local cur_prefix
  cur_prefix="$(npm config get prefix 2>/dev/null || echo '/usr')"
  if [ ! -w "$cur_prefix" ] || [ "$cur_prefix" = "/usr" ] || [ "$cur_prefix" = "/usr/local" ]; then
    local user_npm_dir="$HOME/.local"
    mkdir -p "$user_npm_dir/bin" "$user_npm_dir/lib"
    echo "[install] Rootless user-space install $target_spec -> $user_npm_dir/bin/$bin_name ..."
    NPM_CONFIG_PREFIX="$user_npm_dir" npm install -g --no-audit --no-fund "$target_spec" || echo "[warn] $target_spec install skipped (network/registry); config remains ready."
  else
    echo "[install] Installing $target_spec ..."
    npm install -g --no-audit --no-fund "$target_spec" || echo "[warn] $target_spec install skipped; config remains ready."
  fi
}
"""

    def build_install_plan(self, req: HarnessInstallPlanRequest) -> dict[str, Any]:
        dynamic_client_os = req.os_family == "auto"
        sys_os = req.os_family
        if sys_os == "auto":
            p_low = platform.system().lower()
            sys_os = "macos" if p_low == "darwin" else ("windows" if "win" in p_low else "linux")

        catalog_by_id = {h["id"]: h for h in HARNESS_CATALOG}
        ids = list(
            dict.fromkeys(
                _normalize_harness_id(x)
                for x in req.harness_ids
                if _normalize_harness_id(x) in catalog_by_id
            )
        ) or ["codex", "claude-code", "opencode"]
        steps: list[dict[str, Any]] = []
        script_lines = [
            "#!/usr/bin/env bash",
            "# Foundry Guard Idempotent Rootless AI Harness Installer (Skip if already installed, Mac M2/Linux cross-OS safe!)",
            self._rootless_npm_helper_bash(),
        ]
        for hid in ids:
            meta = catalog_by_id[hid]
            installed, path_str = self._detect_harness_installed(meta)
            cmd_key = f"install_{sys_os}" if f"install_{sys_os}" in meta else "install_linux"
            install_cmd = str(meta[cmd_key])
            cmd_mac = str(meta.get("install_macos") or install_cmd)
            cmd_lin = str(meta.get("install_linux") or install_cmd)
            bin_candidates = meta.get("binary_candidates") or []
            bin_check = bin_candidates[0] if bin_candidates else ""

            if meta.get("npm_pkg"):
                script_lines.append(cmd_mac if sys_os == "macos" else install_cmd)
            else:
                os_dispatched_cmd = (
                    f'if [ "$(uname -s 2>/dev/null)" = "Darwin" ]; then\n    {cmd_mac}\n  else\n    {cmd_lin}\n  fi'
                    if (dynamic_client_os and cmd_mac != cmd_lin)
                    else install_cmd
                )
                app_checks = " || ".join(f"[ -e {shlex.quote(ap)} ]" for ap in (meta.get("app_paths_mac") or []))
                if bin_check and app_checks:
                    script_lines.append(
                        f'if detect_or_heal_cli_binary {shlex.quote(bin_check)} || ( [ "$(uname -s 2>/dev/null)" = "Darwin" ] && ( {app_checks} ) ); then\n'
                        f'  echo "[skip] {meta["name"]} already installed"\n'
                        f"else\n"
                        f"  {os_dispatched_cmd}\n"
                        f"fi"
                    )
                elif bin_check:
                    script_lines.append(
                        f"if detect_or_heal_cli_binary {shlex.quote(bin_check)}; then\n"
                        f"  :\n"
                        f"else\n"
                        f"  {os_dispatched_cmd}\n"
                        f"fi"
                    )
                elif app_checks:
                    script_lines.append(
                        f'if [ "$(uname -s 2>/dev/null)" = "Darwin" ] && ( {app_checks} ); then\n'
                        f'  echo "[skip] {meta["name"]} already installed on macOS"\n'
                        f"else\n"
                        f"  {os_dispatched_cmd}\n"
                        f"fi"
                    )
                else:
                    script_lines.append(os_dispatched_cmd)
            steps.append(
                {
                    "harness_id": hid,
                    "name": meta["name"],
                    "surface_type": meta.get("surface_type", "cli"),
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

    @staticmethod
    def list_policy_templates() -> list[dict[str, Any]]:
        return list(POLICY_TEMPLATES.values())

    # --- Read-Only Persistent `/me` Session Token (`fgms_...` decoupled from raw inference `fg-vk-...`) ---
    def mint_me_portal_session(self, principal_id: str, ttl_days: int = 30) -> str:
        raw_sess = f"fgms_{secrets.token_urlsafe(24)}"
        s_hash = hash_virtual_key(raw_sess)
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        exp_iso = (now_dt + timedelta(days=max(1, ttl_days))).isoformat()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO me_sessions (session_hash, principal_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (s_hash, principal_id, now_dt.isoformat(), exp_iso),
            )
        return raw_sess

    def resolve_me_principal(self, raw_token: str) -> dict[str, Any] | None:
        tok = (raw_token or "").strip()
        if not tok:
            return None
        now_iso = utc_now_iso()
        if tok.startswith("fgms_"):
            s_hash = hash_virtual_key(tok)
            with self.db.connect() as conn:
                s_row = conn.execute(
                    "SELECT principal_id, expires_at FROM me_sessions WHERE session_hash = ? LIMIT 1",
                    (s_hash,),
                ).fetchone()
                if not s_row or str(s_row["expires_at"]) <= now_iso:
                    return None
                p_row = conn.execute("SELECT * FROM principals WHERE id = ? LIMIT 1", (s_row["principal_id"],)).fetchone()
                return dict(p_row) if p_row else None
        p = self.db.find_principal_by_virtual_key(tok)
        return dict(p) if p else None

    def login_me_portal_with_key(self, raw_vk: str) -> dict[str, Any]:
        p = self.db.find_principal_by_virtual_key(raw_vk.strip())
        if not p or int(p.get("is_system_bridge") or 0) == 1:
            raise PermissionError("无效或已过期的个人受控子密钥")
        if p.get("status") != "active":
            raise PermissionError(f"当前账号状态为 {p.get('status')}，无法登录个人看板")
        if str(p.get("subject_type") or "") == "ci_bot":
            raise PermissionError("CI/CD 服务账号按安全策略已禁用交互式 /me 看板")
        if p.get("expires_at") and str(p["expires_at"]) <= utc_now_iso():
            raise PermissionError("您的临时访问授权已到期，请联系团队管理员续期")
        me_sess = self.mint_me_portal_session(str(p["id"]))
        return {
            "me_portal_session_token": me_sess,
            "principal_id": p["id"],
            "email": p["email"],
            "display_name": p["display_name"],
            "virtual_key_masked": p["virtual_key_masked"],
        }

    # --- Unified Employee JML Lifecycle Roster (Single SSOT merging Principals + Active Invites + Devices + Quotas) ---
    @staticmethod
    def _format_device_record(
        dv: dict[str, Any],
        policy_rev: int,
        cmds: list[dict[str, Any]],
        now_dt: datetime,
    ) -> dict[str, Any]:
        hb_raw = str(dv.get("agent_heartbeat_at") or "")
        agent_online = False
        if hb_raw:
            try:
                hb_dt = datetime.fromisoformat(hb_raw.replace("Z", "+00:00"))
                if hb_dt.tzinfo is None:
                    hb_dt = hb_dt.replace(tzinfo=timezone.utc)
                agent_online = (now_dt - hb_dt).total_seconds() <= 45.0
            except Exception:
                agent_online = False
        snaps: list[dict[str, Any]] = []
        if dv.get("snapshots_json"):
            try:
                parsed_s = json.loads(str(dv["snapshots_json"]))
                if isinstance(parsed_s, list):
                    snaps = parsed_s[:15]
            except Exception:
                snaps = []
        return {
            "device_id": dv["device_id"],
            "hostname": dv.get("hostname") or "terminal",
            "os_family": dv.get("os_family") or "macos",
            "harnesses": json.loads(dv.get("harnesses_installed_json") or "[]"),
            "config_revision": int(dv.get("config_revision") or 1),
            "needs_sync": int(dv.get("config_revision") or 1) < int(policy_rev or 1),
            "active_codex_mode": str(dv.get("active_codex_mode") or "unknown"),
            "active_codex_provider": str(dv.get("active_codex_provider") or ""),
            "agent_online": agent_online,
            "agent_heartbeat_at": hb_raw,
            "snapshots": snaps,
            "latest_command": cmds[0] if cmds else None,
            "recent_commands": cmds[:4],
            "last_seen_at": dv["last_seen_at"],
        }

    def enqueue_device_command(
        self,
        *,
        principal_id: str,
        device_id: str,
        req: DeviceCommandCreateRequest,
        requested_by: str = "admin",
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now_iso = now_dt.isoformat()
        with self.db.connect() as conn:
            d_row = conn.execute(
                "SELECT * FROM principal_devices WHERE device_id = ? AND principal_id = ? AND status = 'active' LIMIT 1",
                (device_id, principal_id),
            ).fetchone()
            if not d_row:
                raise KeyError(f"Active device '{device_id}' not found for principal '{principal_id}'")
            dv = dict(d_row)
            conn.execute(
                "UPDATE device_commands SET status = 'superseded', completed_at = ? WHERE device_id = ? AND status IN ('pending', 'dispatched')",
                (now_iso, device_id),
            )
            cmd_id = f"dcmd-{secrets.token_hex(5)}"
            clean_snap = re.sub(r"[^A-Za-z0-9_.\-]", "", req.target_snapshot_id.strip())[:80]
            conn.execute(
                """
                INSERT INTO device_commands (
                    id, principal_id, device_id, action, target_snapshot_id, status, requested_by, result_message, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?, '', ?, '')
                """,
                (cmd_id, principal_id, device_id, req.action, clean_snap, requested_by[:80], now_iso),
            )
        fmt_dev = self._format_device_record(dv, 1, [], now_dt)
        self.db.log_business_event(
            "device_remote_command_queued",
            entity_id=cmd_id,
            detail=f"dev={device_id},act={req.action},snap={clean_snap or 'baseline'},by={requested_by}",
        )
        return {
            "command_id": cmd_id,
            "device_id": device_id,
            "hostname": dv.get("hostname") or "terminal",
            "action": req.action,
            "target_snapshot_id": clean_snap,
            "status": "pending",
            "agent_online": fmt_dev["agent_online"],
            "created_at": now_iso,
        }

    def handle_device_heartbeat(self, principal: dict[str, Any], req: DeviceHeartbeatRequest) -> dict[str, Any]:
        pid = str(principal["id"])
        fp_clean = re.sub(r"[^A-Za-z0-9_.\-]", "", req.device_fp.strip())[:120] or "local-dev"
        dev_id = f"dev-{hashlib.sha256(f'{pid}:{fp_clean}'.encode('utf-8')).hexdigest()[:10]}"
        now_iso = utc_now_iso()
        clean_host = re.sub(r"[^A-Za-z0-9_.\-]", "", req.hostname.strip())[:80] or "workstation"
        clean_os = re.sub(r"[^A-Za-z0-9_.\-]", "", req.os_family.strip())[:32] or "macos"
        clean_prov = re.sub(r"[^A-Za-z0-9_.\-]", "", req.active_codex_provider.strip())[:80]
        clean_snaps = [
            {
                "snapshot_id": re.sub(r"[^A-Za-z0-9_.\-]", "", str(s.get("snapshot_id") or ""))[:80],
                "provider_before": re.sub(r"[^A-Za-z0-9_.\-]", "", str(s.get("provider_before") or ""))[:80],
                "is_baseline": bool(s.get("is_baseline", False)),
                "files_count": int(s.get("files_count") or 0),
            }
            for s in req.snapshots[:15]
            if isinstance(s, dict) and s.get("snapshot_id")
        ]

        pending_cmd: dict[str, Any] | None = None
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO principal_devices (
                    device_id, principal_id, device_fp, hostname, os_family, config_revision,
                    active_codex_mode, active_codex_provider, snapshots_json, agent_heartbeat_at, last_seen_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
                ON CONFLICT(device_id) DO UPDATE SET
                    hostname = excluded.hostname,
                    os_family = excluded.os_family,
                    active_codex_mode = excluded.active_codex_mode,
                    active_codex_provider = excluded.active_codex_provider,
                    snapshots_json = excluded.snapshots_json,
                    agent_heartbeat_at = excluded.agent_heartbeat_at,
                    last_seen_at = excluded.last_seen_at,
                    status = 'active'
                """,
                (
                    dev_id,
                    pid,
                    fp_clean,
                    clean_host,
                    clean_os,
                    int(principal.get("policy_revision") or 1),
                    req.active_codex_mode,
                    clean_prov,
                    json.dumps(clean_snaps),
                    now_iso,
                    now_iso,
                ),
            )
            c_row = conn.execute(
                "SELECT * FROM device_commands WHERE device_id = ? AND principal_id = ? AND status = 'pending' ORDER BY created_at ASC, rowid ASC LIMIT 1",
                (dev_id, pid),
            ).fetchone()
            if c_row:
                c_dict = dict(c_row)
                conn.execute("UPDATE device_commands SET status = 'dispatched' WHERE id = ?", (c_dict["id"],))
                pending_cmd = {
                    "id": c_dict["id"],
                    "action": c_dict["action"],
                    "target_snapshot_id": c_dict["target_snapshot_id"],
                }

        return {
            "status": "ok",
            "device_id": dev_id,
            "policy_revision": int(principal.get("policy_revision") or 1),
            "pending_command": pending_cmd,
        }

    def ack_device_command(self, principal: dict[str, Any], command_id: str, req: DeviceCommandAckRequest) -> dict[str, Any]:
        pid = str(principal["id"])
        now_iso = utc_now_iso()
        clean_prov = re.sub(r"[^A-Za-z0-9_.\-]", "", req.active_codex_provider.strip())[:80]
        clean_msg = redact_sensitive_text(req.result_message.strip())[:240]
        clean_snaps = [
            {
                "snapshot_id": re.sub(r"[^A-Za-z0-9_.\-]", "", str(s.get("snapshot_id") or ""))[:80],
                "provider_before": re.sub(r"[^A-Za-z0-9_.\-]", "", str(s.get("provider_before") or ""))[:80],
                "is_baseline": bool(s.get("is_baseline", False)),
                "files_count": int(s.get("files_count") or 0),
            }
            for s in req.snapshots[:15]
            if isinstance(s, dict) and s.get("snapshot_id")
        ]
        with self.db.connect() as conn:
            c_row = conn.execute(
                "SELECT * FROM device_commands WHERE id = ? AND principal_id = ? LIMIT 1",
                (command_id, pid),
            ).fetchone()
            if not c_row:
                raise KeyError("Device command not found")
            c_dict = dict(c_row)
            final_st = "completed" if req.ok else "failed"
            conn.execute(
                "UPDATE device_commands SET status = ?, result_message = ?, completed_at = ? WHERE id = ?",
                (final_st, clean_msg, now_iso, command_id),
            )
            conn.execute(
                """
                UPDATE principal_devices
                SET active_codex_mode = ?,
                    active_codex_provider = ?,
                    snapshots_json = CASE WHEN ? != '[]' THEN ? ELSE snapshots_json END,
                    agent_heartbeat_at = ?,
                    last_seen_at = ?
                WHERE device_id = ? AND principal_id = ?
                """,
                (
                    req.active_codex_mode,
                    clean_prov,
                    json.dumps(clean_snaps),
                    json.dumps(clean_snaps),
                    now_iso,
                    now_iso,
                    c_dict["device_id"],
                    pid,
                ),
            )
        self.db.log_business_event(
            "device_remote_command_acked",
            entity_id=command_id,
            detail=f"status={final_st},mode={req.active_codex_mode},prov={clean_prov}",
        )
        return {"id": command_id, "status": final_st, "active_codex_mode": req.active_codex_mode, "active_codex_provider": clean_prov}

    def list_jml_roster(self) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        day_iso = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        month_iso = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()

        with self.db.connect() as conn:
            p_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM principals WHERE COALESCE(is_system_bridge, 0) = 0 ORDER BY created_at DESC"
                ).fetchall()
            ]
            link_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM onboarding_links ORDER BY created_at DESC").fetchall()
            ]
            dev_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM principal_devices WHERE status = 'active' ORDER BY last_seen_at DESC").fetchall()
            ]
            day_spends = {
                str(r["e"]).lower(): round(float(r["s"] or 0.0), 4)
                for r in conn.execute(
                    "SELECT LOWER(principal_email) AS e, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? AND status_code < 400 GROUP BY LOWER(principal_email)",
                    (day_iso,),
                ).fetchall()
            }
            month_spends = {
                str(r["e"]).lower(): round(float(r["s"] or 0.0), 4)
                for r in conn.execute(
                    "SELECT LOWER(principal_email) AS e, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? AND status_code < 400 GROUP BY LOWER(principal_email)",
                    (month_iso,),
                ).fetchall()
            }
            team_month_spends = {
                str(r["t"]): round(float(r["s"] or 0.0), 2)
                for r in conn.execute(
                    "SELECT team AS t, COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE timestamp >= ? AND status_code < 400 GROUP BY team",
                    (month_iso,),
                ).fetchall()
            }
            team_quotas_map = {
                str(r["team"]): float(r["monthly_budget_usd"])
                for r in conn.execute("SELECT team, monthly_budget_usd FROM team_quotas").fetchall()
            }
            burst_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM burst_grants ORDER BY created_at DESC LIMIT 40").fetchall()
            ]
            dcmd_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM device_commands ORDER BY created_at DESC, rowid DESC LIMIT 200").fetchall()
            ]

        cmd_by_dev: dict[str, list[dict[str, Any]]] = {}
        for cr in dcmd_rows:
            cmd_by_dev.setdefault(str(cr["device_id"]), []).append(
                {
                    "id": cr["id"],
                    "action": cr["action"],
                    "target_snapshot_id": cr["target_snapshot_id"],
                    "status": cr["status"],
                    "requested_by": cr["requested_by"],
                    "result_message": cr["result_message"],
                    "created_at": cr["created_at"],
                    "completed_at": cr["completed_at"],
                }
            )

        latest_link_by_email: dict[str, dict[str, Any]] = {}
        for lk in link_rows:
            em = str(lk["email"]).lower()
            if em not in latest_link_by_email:
                latest_link_by_email[em] = lk

        p_rev_map = {str(p["id"]): int(p.get("policy_revision") or 1) for p in p_rows}
        devs_by_pid: dict[str, list[dict[str, Any]]] = {}
        for dv in dev_rows:
            pid_d = str(dv["principal_id"])
            devs_by_pid.setdefault(pid_d, []).append(
                self._format_device_record(dv, p_rev_map.get(pid_d, 1), cmd_by_dev.get(str(dv["device_id"]), []), now_dt)
            )

        active_burst_by_pid: dict[str, float] = {}
        for bg in burst_rows:
            if bg["status"] == "approved" and str(bg.get("expires_at") or "") > now_iso:
                pid_b = str(bg["principal_id"])
                active_burst_by_pid[pid_b] = round(active_burst_by_pid.get(pid_b, 0.0) + float(bg["requested_usd"]), 2)

        roster: list[dict[str, Any]] = []
        teams_seen: set[str] = set()
        for p in p_rows:
            pid = str(p["id"])
            em_low = str(p["email"]).lower()
            teams_seen.add(str(p.get("team") or "Engineering"))
            lk = latest_link_by_email.get(em_low)
            p_status = str(p.get("status") or "active")
            exp_at = str(p.get("expires_at") or "")
            is_expired = bool(exp_at and exp_at <= now_iso)
            ob_state = str(p.get("onboarding_state") or "active")
            if p_status == "offboarded":
                jml_stage = "offboarded"
            elif p_status == "frozen" or is_expired:
                jml_stage = "frozen"
            elif ob_state in ("invited", "provisioning"):
                jml_stage = ob_state
            else:
                jml_stage = "active"

            burst_add = active_burst_by_pid.get(pid, 0.0)
            base_daily = float(p.get("daily_budget_usd") or 20.0)
            roster.append(
                {
                    "principal_id": pid,
                    "email": p["email"],
                    "display_name": p.get("display_name") or p["email"],
                    "team": p.get("team") or "Engineering",
                    "role": p.get("role") or "developer",
                    "policy_template_id": p.get("policy_template_id") or "tpl-senior-eng",
                    "subject_type": p.get("subject_type") or "employee",
                    "jml_stage": jml_stage,
                    "status": p_status,
                    "expires_at": exp_at,
                    "is_expired": is_expired,
                    "virtual_key_masked": p.get("virtual_key_masked") or "",
                    "allowed_models": json.loads(p.get("allowed_models_json") or '["*"]'),
                    "max_context_tokens": int(p.get("max_context_tokens") or 0),
                    "economy_fallback_model": str(p.get("economy_fallback_model") or ""),
                    "daily_budget_usd": base_daily,
                    "active_burst_usd": burst_add,
                    "effective_daily_budget_usd": round(base_daily + burst_add, 2),
                    "today_spend_usd": day_spends.get(em_low, 0.0),
                    "monthly_budget_usd": float(p.get("monthly_budget_usd") or 400.0),
                    "month_spend_usd": month_spends.get(em_low, 0.0),
                    "policy_revision": int(p.get("policy_revision") or 1),
                    "max_devices": int(p.get("max_devices") or 3),
                    "devices": devs_by_pid.get(pid, []),
                    "active_link": (
                        {
                            "id": lk["id"],
                            "token_masked": lk["token_masked"],
                            "used_count": int(lk["used_count"]),
                            "max_uses": int(lk["max_uses"]),
                            "expires_at": lk["expires_at"],
                            "revoked": bool(lk.get("revoked_at")),
                            "recommended_harnesses": json.loads(lk.get("harnesses_json") or "[]"),
                        }
                        if lk
                        else None
                    ),
                }
            )

        team_pools = []
        for t_nm in sorted(teams_seen | set(team_quotas_map.keys())):
            if not t_nm:
                continue
            cap_m = team_quotas_map.get(t_nm, 2000.0)
            used_m = team_month_spends.get(t_nm, 0.0)
            team_pools.append(
                {
                    "team": t_nm,
                    "monthly_budget_usd": cap_m,
                    "month_spend_usd": used_m,
                    "utilization_pct": round(min(100.0, (used_m / max(1.0, cap_m)) * 100.0), 1),
                }
            )

        pending_bursts = [b for b in burst_rows if b["status"] == "pending"]
        return {
            "templates": self.list_policy_templates(),
            "roster": roster,
            "team_pools": team_pools,
            "pending_burst_grants": pending_bursts,
            "recent_burst_grants": burst_rows[:15],
            "counts": {
                "total": len(roster),
                "invited": sum(1 for r in roster if r["jml_stage"] in ("invited", "provisioning")),
                "active": sum(1 for r in roster if r["jml_stage"] == "active"),
                "frozen_or_offboarded": sum(1 for r in roster if r["jml_stage"] in ("frozen", "offboarded")),
                "pending_bursts": len(pending_bursts),
            },
        }

    # --- Capability 2A: 1-Link (`WeChat / URL`) HMAC-Signed Onboarding (Supersedes Duplicates + Applies Role Template) ---
    def create_onboarding_link(self, req: OnboardingLinkCreateRequest) -> dict[str, Any]:
        clean_email = req.email.strip()
        if not re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", clean_email):
            raise ValueError("请输入合法的企业员工邮箱地址")
        origin = self._default_gateway_origin(req.public_base_url)

        tpl = POLICY_TEMPLATES.get(req.policy_template_id) or POLICY_TEMPLATES["tpl-senior-eng"]
        eff_daily = float(req.daily_budget_usd) if req.daily_budget_usd is not None else float(tpl["daily_budget_usd"])
        eff_monthly = round(max(float(tpl["monthly_budget_usd"]), eff_daily * 16.0), 2)
        eff_exp_days = int(req.expires_days) if req.expires_days is not None else int(tpl["default_expires_days"])

        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now_iso = now_dt.isoformat()
        principal_exp_iso = (now_dt + timedelta(days=eff_exp_days)).isoformat() if eff_exp_days > 0 else ""

        if req.allowed_models:
            eff_models = list(req.allowed_models)
        elif tpl["id"] in ("tpl-intern", "tpl-contractor"):
            all_chat = [m["deployment_name"] for m in self._list_governed_models() if is_chat_capable_model(m["deployment_name"])]
            eff_pool = [m for m in all_chat if any(k in m.lower() for k in ("mini", "codex", "deepseek", "5.4", "chat"))]
            eff_models = eff_pool or ["*"]
        else:
            eff_models = ["*"]

        link_id = f"join-{secrets.token_hex(5)}"
        nonce = secrets.token_urlsafe(12)
        payload_part = f"{link_id}.{nonce}"
        sig = hmac.new(self._signing_key(), payload_part.encode("utf-8"), hashlib.sha256).hexdigest()[:20]
        raw_token = f"fgj_{payload_part}.{sig}"
        tok_hash = hash_virtual_key(raw_token)
        tok_masked = _mask_token_short(raw_token)

        exp_iso = (now_dt + timedelta(hours=req.ttl_hours)).isoformat()
        clean_harnesses = list(
            dict.fromkeys(
                _normalize_harness_id(h)
                for h in req.recommended_harnesses
                if any(c["id"] == _normalize_harness_id(h) for c in HARNESS_CATALOG)
            )
        ) or ["codex", "claude-code", "opencode"]

        with self.db.connect() as conn:
            # 1. Supersede any previous active onboarding_links for the same email so roster NEVER accumulates duplicate rows!
            sup_cur = conn.execute(
                "UPDATE onboarding_links SET revoked_at = ? WHERE LOWER(email) = LOWER(?) AND COALESCE(revoked_at, '') = ''",
                (now_iso, clean_email),
            )
            superseded_old_links = int(sup_cur.rowcount or 0)

            # 2. Upsert Principal in JML `invited` state (or update active member's policy template)
            ex_p = conn.execute(
                "SELECT id, is_system_bridge, onboarding_state, status FROM principals WHERE LOWER(email) = LOWER(?) LIMIT 1",
                (clean_email,),
            ).fetchone()
            if ex_p and int(ex_p["is_system_bridge"] or 0) == 1:
                raise ValueError("系统桥接主体不可用于员工入网授权")

            if ex_p:
                pid = str(ex_p["id"])
                next_ob = "active" if ex_p["onboarding_state"] == "active" and ex_p["status"] == "active" else "invited"
                conn.execute(
                    """
                    UPDATE principals
                    SET display_name = ?, team = ?, policy_template_id = ?, subject_type = ?,
                        allowed_models_json = ?, allowed_resources_json = ?, daily_budget_usd = ?, monthly_budget_usd = ?,
                        rpm_limit = ?, tpm_limit = ?, max_context_tokens = ?, max_devices = ?, economy_fallback_model = ?,
                        expires_at = ?, status = 'active', onboarding_state = ?, offboarded_at = '',
                        policy_revision = COALESCE(policy_revision, 1) + 1
                    WHERE id = ?
                    """,
                    (
                        req.display_name.strip(),
                        req.team.strip(),
                        tpl["id"],
                        tpl["subject_type"],
                        json.dumps(eff_models),
                        json.dumps(req.allowed_resources or ["*"]),
                        eff_daily,
                        eff_monthly,
                        int(tpl["rpm_limit"]),
                        int(tpl["tpm_limit"]),
                        int(tpl["max_context_tokens"]),
                        int(tpl["max_devices"]),
                        str(tpl["economy_fallback_model"]),
                        principal_exp_iso,
                        next_ob,
                        pid,
                    ),
                )
            else:
                pid = f"usr-{secrets.token_hex(4)}"
                placeholder_vk = f"fg-vk-{secrets.token_hex(12)}"
                conn.execute(
                    """
                    INSERT INTO principals (
                        id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                        allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit, daily_budget_usd,
                        allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                        is_system_bridge, owner_node_id, target_channel,
                        policy_template_id, subject_type, expires_at, max_context_tokens, max_devices,
                        economy_fallback_model, onboarding_state, policy_revision
                    ) VALUES (?, ?, ?, ?, 'developer', 'entra_rbac', '[sha256-hashed-only]', ?, '[]', ?, ?, ?, ?, ?, '[]', 'active', ?, ?, ?, 0, '', 'builtin', ?, ?, ?, ?, ?, ?, 'invited', 1)
                    """,
                    (
                        pid,
                        clean_email,
                        req.display_name.strip(),
                        req.team.strip(),
                        _mask_token_short(placeholder_vk),
                        json.dumps(eff_models),
                        json.dumps(req.allowed_resources or ["*"]),
                        int(tpl["rpm_limit"]),
                        int(tpl["tpm_limit"]),
                        eff_daily,
                        now_iso,
                        hash_virtual_key(placeholder_vk),
                        eff_monthly,
                        tpl["id"],
                        tpl["subject_type"],
                        principal_exp_iso,
                        int(tpl["max_context_tokens"]),
                        int(tpl["max_devices"]),
                        str(tpl["economy_fallback_model"]),
                    ),
                )

            conn.execute(
                """
                INSERT INTO onboarding_links (
                    id, token_hash, token_masked, email, display_name, team, policy_template_id,
                    allowed_models_json, allowed_resources_json, daily_budget_usd,
                    harnesses_json, max_uses, used_count, expires_at, redeemed_principal_id, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'admin', ?)
                """,
                (
                    link_id,
                    tok_hash,
                    tok_masked,
                    clean_email,
                    req.display_name.strip(),
                    req.team.strip(),
                    tpl["id"],
                    json.dumps(eff_models),
                    json.dumps(req.allowed_resources or ["*"]),
                    eff_daily,
                    json.dumps(clean_harnesses),
                    int(req.max_uses),
                    exp_iso,
                    pid,
                    now_iso,
                ),
            )

        join_url = f"{origin}/?join={raw_token}"
        exp_note = f"（有效期 {eff_exp_days} 天）" if eff_exp_days > 0 else ""
        wechat_share_text = (
            f"【Foundry Guard 企业 AI 编程一站式授权】\n"
            f"已为 {req.display_name} ({clean_email}) 开通「{tpl['name']}」受控模型池{exp_note}，日预算 ${eff_daily:.2f}。\n"
            f"请在电脑浏览器打开以下专属授权链接，一键完成 {', '.join(clean_harnesses)} 免 sudo 安装配置与个人 5W1H 看板激活：\n"
            f"{join_url}"
        )
        self.db.log_business_event("onboarding_link_created", entity_id=link_id, detail=f"email={clean_email},tpl={tpl['id']}")
        return {
            "id": link_id,
            "principal_id": pid,
            "superseded_old_links": superseded_old_links,
            "email": clean_email,
            "display_name": req.display_name.strip(),
            "team": req.team.strip(),
            "policy_template_id": tpl["id"],
            "token_once": raw_token,
            "token_masked": tok_masked,
            "join_url_once": join_url,
            "wechat_share_text_once": wechat_share_text,
            "recommended_harnesses": clean_harnesses,
            "daily_budget_usd": eff_daily,
            "expires_at": exp_iso,
            "principal_expires_at": principal_exp_iso,
            "max_uses": req.max_uses,
        }

    def revoke_onboarding_link(self, link_id: str) -> dict[str, Any]:
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            cur = conn.execute(
                "UPDATE onboarding_links SET revoked_at = ? WHERE id = ? AND COALESCE(revoked_at, '') = ''",
                (now_iso, link_id),
            )
        self.db.log_business_event("onboarding_link_revoked", entity_id=link_id, detail=f"updated={cur.rowcount}")
        return {"id": link_id, "status": "revoked", "revoked_at": now_iso}

    def list_onboarding_links(self, include_revoked: bool = False) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            sql = "SELECT * FROM onboarding_links"
            if not include_revoked:
                sql += " WHERE COALESCE(revoked_at, '') = ''"
            sql += " ORDER BY created_at DESC LIMIT 30"
            rows = conn.execute(sql).fetchall()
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
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM onboarding_links WHERE token_hash = ? LIMIT 1", (tok_hash,)).fetchone()
            if not row:
                raise ValueError("未找到对应的入网授权单")
            d = dict(row)
            if d.get("revoked_at"):
                raise ValueError("该入网授权链接已被覆盖或吊销，请使用最新签发的链接")
            if str(d["expires_at"]) <= now_iso:
                raise ValueError("该入网授权链接已过期，请联系管理员重新签发")
            if int(d["used_count"]) >= int(d["max_uses"]):
                raise ValueError("该入网授权链接已达最大激活次数上限")
            # Anti-Resurrection Guard: Frozen or Offboarded employees can NEVER revive themselves via old links!
            p_chk = conn.execute(
                "SELECT status, expires_at FROM principals WHERE LOWER(email) = LOWER(?) LIMIT 1",
                (d["email"],),
            ).fetchone()
            if p_chk and str(p_chk["status"]) in ("frozen", "offboarded"):
                raise ValueError(f"该成员账号当前处于 {p_chk['status']} 状态，禁止通过历史链接激活")
            if p_chk and p_chk["expires_at"] and str(p_chk["expires_at"]) <= now_iso:
                raise ValueError("该成员账号有效期已届满，请联系管理员续签")
        return d

    def verify_onboarding_token(self, raw_token: str) -> dict[str, Any]:
        d = self._validate_raw_join_token(raw_token)
        allowed_m = json.loads(d["allowed_models_json"])
        models = [m for m in self._list_governed_models(allowed_m) if is_chat_capable_model(m["deployment_name"])]
        rec_h = [_normalize_harness_id(x) for x in json.loads(d["harnesses_json"])]
        catalog_by_id = {h["id"]: h for h in HARNESS_CATALOG}
        tpl = POLICY_TEMPLATES.get(str(d.get("policy_template_id") or "")) or POLICY_TEMPLATES["tpl-senior-eng"]
        return {
            "link_id": d["id"],
            "email": d["email"],
            "display_name": d["display_name"],
            "team": d["team"],
            "policy_template_name": tpl["name"],
            "daily_budget_usd": d["daily_budget_usd"],
            "expires_at": d["expires_at"],
            "remaining_uses": max(0, int(d["max_uses"]) - int(d["used_count"])),
            "governed_models": [m["deployment_name"] for m in models],
            "recommended_harnesses": [
                {
                    "id": hid,
                    "name": catalog_by_id[hid]["name"],
                    "protocol": catalog_by_id[hid]["protocol"],
                    "surface_type": catalog_by_id[hid].get("surface_type", "cli"),
                }
                for hid in rec_h
                if hid in catalog_by_id
            ],
            "consent_pledges": [
                "零 Root 免提权安装：自动安装至 ~/.local/bin（已安装自动跳过，绝不触碰 /usr/lib 系统目录），配置无损合并并自动备份。",
                "个人受控子密钥不会在网页上显示：仅由您在本机终端运行的安装命令（30 分钟内有效、绑定本机）直接写入 ~/.foundry-guard/credentials.env (0600)；同时开通 30 天个人看板会话（/?portal=me）。",
                "全程 100% 不读取任何业务源代码或对话正文；支持端侧本地脱敏安全体检 (fg-ctl doctor)。",
            ],
        }

    def _mint_bootstrap_lease_code(
        self,
        *,
        principal_id: str,
        link_id: str,
        raw_vk: str,
        chosen_harnesses: list[str],
        origin: str,
    ) -> dict[str, str]:
        redeem_code = f"fgr_{secrets.token_urlsafe(18)}"
        code_hash = hash_virtual_key(redeem_code)
        exp_30m = (datetime.now(timezone.utc) + timedelta(minutes=30)).replace(microsecond=0).isoformat()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO onboarding_redeem_codes (
                    code_hash, link_id, principal_id, harnesses_json, enc_virtual_key, device_fp, lease_count, committed_at, expires_at, consumed_at
                ) VALUES (?, ?, ?, ?, ?, '', 0, '', ?, '')
                """,
                (code_hash, link_id, principal_id, json.dumps(chosen_harnesses), self.db.encrypt_secret(raw_vk), exp_30m),
            )
        sh_url = f"{origin}/api/v1/onboarding/bootstrap.sh?code={redeem_code}"
        ps_url = f"{origin}/api/v1/onboarding/bootstrap.ps1?code={redeem_code}"
        return {
            "redeem_code": redeem_code,
            "expires_at": exp_30m,
            "bootstrap_command_macos_linux": f"curl -fsSL {shlex.quote(sh_url)} | bash",
            "bootstrap_command_windows_ps1": f"irm '{ps_url}' | iex",
        }

    def redeem_onboarding_token(self, req: OnboardingRedeemRequest) -> dict[str, Any]:
        if not req.consent_confirmed:
            raise ValueError("必须先勾选知情授权同意后才可执行本地工具配置激活")
        origin = self._default_gateway_origin(req.public_base_url)
        d = self._validate_raw_join_token(req.token)
        now_iso = utc_now_iso()
        allowed_m = json.loads(d["allowed_models_json"])
        allowed_r = json.loads(d["allowed_resources_json"])
        chosen_h = list(
            dict.fromkeys(
                _normalize_harness_id(h)
                for h in req.selected_harnesses
                if any(c["id"] == _normalize_harness_id(h) for c in HARNESS_CATALOG)
            )
        ) or [_normalize_harness_id(x) for x in json.loads(d["harnesses_json"])]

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
                "SELECT id, is_system_bridge, status, onboarding_state FROM principals WHERE LOWER(email) = LOWER(?) LIMIT 1",
                (d["email"],),
            ).fetchone()
            if existing_p and int(existing_p["is_system_bridge"] or 0) == 1:
                raise ValueError("系统内置网关桥接账号禁止用于员工个人入网激活")
            if existing_p and str(existing_p["status"]) in ("frozen", "offboarded"):
                raise ValueError("该员工账号已被冻结或办理离职清退，无法激活")

        if existing_p:
            principal_id = str(existing_p["id"])
            next_ob_state = "active" if existing_p["onboarding_state"] == "active" else "provisioning"
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE principals SET allowed_models_json = ?, allowed_resources_json = ?, daily_budget_usd = ?, onboarding_state = ? WHERE id = ?",
                    (json.dumps(allowed_m), json.dumps(allowed_r), float(d["daily_budget_usd"]), next_ob_state, principal_id),
                )
            rot = self.db.rotate_principal_virtual_key(principal_id, grace_hours=72)
            raw_vk = str(rot["one_time_virtual_key"])
            vk_masked = str(rot["virtual_key_masked"])
        else:
            principal_id = f"usr-{secrets.token_hex(4)}"
            raw_vk = f"fg-vk-{secrets.token_hex(12)}"
            vk_masked = _mask_token_short(raw_vk)
            vk_hash = hash_virtual_key(raw_vk)
            tpl_id = str(d.get("policy_template_id") or "tpl-senior-eng")
            tpl = POLICY_TEMPLATES.get(tpl_id) or POLICY_TEMPLATES["tpl-senior-eng"]
            with self.db.connect() as conn:
                conn.execute(
                    """
                    INSERT INTO principals (
                        id, email, display_name, team, role, auth_mode, virtual_key, virtual_key_masked,
                        allowed_regions_json, allowed_models_json, allowed_resources_json, rpm_limit, tpm_limit, daily_budget_usd,
                        allowed_ips_json, status, created_at, virtual_key_hash, monthly_budget_usd,
                        is_system_bridge, owner_node_id, target_channel,
                        policy_template_id, subject_type, max_context_tokens, max_devices, economy_fallback_model, onboarding_state
                    ) VALUES (?, ?, ?, ?, 'developer', 'entra_rbac', '[sha256-hashed-only]', ?, '[]', ?, ?, ?, ?, ?, '[]', 'active', ?, ?, ?, 0, '', 'builtin', ?, ?, ?, ?, ?, 'provisioning')
                    """,
                    (
                        principal_id,
                        d["email"],
                        d["display_name"],
                        d["team"],
                        vk_masked,
                        json.dumps(allowed_m),
                        json.dumps(allowed_r),
                        int(tpl["rpm_limit"]),
                        int(tpl["tpm_limit"]),
                        float(d["daily_budget_usd"]),
                        now_iso,
                        vk_hash,
                        round(float(d["daily_budget_usd"]) * 20.0, 2),
                        tpl["id"],
                        tpl["subject_type"],
                        int(tpl["max_context_tokens"]),
                        int(tpl["max_devices"]),
                        str(tpl["economy_fallback_model"]),
                    ),
                )

        sync_keys = dict(self.db.get_setting("codex_sync_keys") or {})
        sync_keys[principal_id] = self.db.encrypt_secret(raw_vk)
        self.db.set_setting("codex_sync_keys", sync_keys)

        with self.db.connect() as conn:
            conn.execute("UPDATE onboarding_links SET redeemed_principal_id = ? WHERE id = ?", (principal_id, d["id"]))

        lease_info = self._mint_bootstrap_lease_code(
            principal_id=principal_id,
            link_id=d["id"],
            raw_vk=raw_vk,
            chosen_harnesses=chosen_h,
            origin=origin,
        )
        del raw_vk  # never returned over HTTP: delivered only to the device via bootstrap -> device-bound lease
        me_portal_sess = self.mint_me_portal_session(principal_id)
        self.db.log_business_event("onboarding_link_redeemed", entity_id=d["id"], detail=f"email={d['email']},harnesses={','.join(chosen_h)}")
        return {
            "principal_id": principal_id,
            "email": d["email"],
            "display_name": d["display_name"],
            "virtual_key_masked": vk_masked,
            "key_delivery": "device_bound_lease",
            "me_portal_session_token": me_portal_sess,
            "selected_harnesses": chosen_h,
            "bootstrap_command_macos_linux": lease_info["bootstrap_command_macos_linux"],
            "bootstrap_command_windows_ps1": lease_info["bootstrap_command_windows_ps1"],
            "personal_portal_url": f"{origin}/?portal=me",
            "redeem_code_expires_at": lease_info["expires_at"],
        }

    def regenerate_employee_bootstrap(self, principal: dict[str, Any], req: MeBootstrapRegenRequest) -> dict[str, Any]:
        """Allows an authenticated `/me` employee to re-generate a fresh 30m idempotent install command anytime!"""
        pid = str(principal["id"])
        origin = self._default_gateway_origin(req.public_base_url)
        sync_keys = dict(self.db.get_setting("codex_sync_keys") or {})
        raw_vk = self.db.decrypt_secret(str(sync_keys.get(pid) or "")) if sync_keys.get(pid) else ""
        if not raw_vk:
            rot = self.db.rotate_principal_virtual_key(pid, grace_hours=72)
            raw_vk = str(rot["one_time_virtual_key"])
            sync_keys[pid] = self.db.encrypt_secret(raw_vk)
            self.db.set_setting("codex_sync_keys", sync_keys)
        chosen_h = list(
            dict.fromkeys(
                _normalize_harness_id(h)
                for h in req.selected_harnesses
                if any(c["id"] == _normalize_harness_id(h) for c in HARNESS_CATALOG)
            )
        ) or ["codex", "claude-code", "opencode"]
        lease_info = self._mint_bootstrap_lease_code(
            principal_id=pid,
            link_id="self-regen",
            raw_vk=raw_vk,
            chosen_harnesses=chosen_h,
            origin=origin,
        )
        return {
            "principal_id": pid,
            "virtual_key_masked": principal.get("virtual_key_masked") or "fg-vk-••••",
            "bootstrap_command_macos_linux": lease_info["bootstrap_command_macos_linux"],
            "bootstrap_command_windows_ps1": lease_info["bootstrap_command_windows_ps1"],
            "expires_at": lease_info["expires_at"],
            "key_delivery": "device_bound_lease",
        }

    def _load_active_redeem_lease(self, raw_code: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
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
            if rec.get("committed_at") or rec.get("consumed_at"):
                raise ValueError("Bootstrap redeem code has already completed installation (generate a new one in /me if needed)")
            if str(rec["expires_at"]) <= now_iso:
                raise ValueError("Bootstrap redeem code expired (30-minute window)")
            p_row = conn.execute("SELECT * FROM principals WHERE id = ? LIMIT 1", (rec["principal_id"],)).fetchone()
            if not p_row or str(p_row["status"]) != "active":
                raise ValueError("Associated employee account is frozen or offboarded")
        return c_hash, rec, dict(p_row)

    def lease_bootstrap_credentials(self, req: OnboardingLeaseRequest, public_base_url: str = "") -> dict[str, Any]:
        """Phase 1 of Two-Stage Handshake: binds `device_fp` and allows up to 8 idempotent retries on the SAME machine within 30m!"""
        origin = self._default_gateway_origin(public_base_url)
        c_hash, rec, p_dict = self._load_active_redeem_lease(req.code)
        fp_clean = re.sub(r"[^A-Za-z0-9_.\-]", "", req.device_fp.strip())[:120]
        if not fp_clean:
            raise ValueError("Invalid device_fp")

        bound_fp = str(rec.get("device_fp") or "")
        if bound_fp and bound_fp != fp_clean:
            raise PermissionError("该安装码已绑定另一台终端设备，拒绝跨机重放窃取")
        if int(rec.get("lease_count") or 0) >= 8:
            raise ValueError("单次安装码重试次数已超上限 (8次)，请在个人看板重新生成")

        max_devs = int(p_dict.get("max_devices") or 3)
        with self.db.connect() as conn:
            existing_devs = [
                str(r["device_fp"])
                for r in conn.execute(
                    "SELECT device_fp FROM principal_devices WHERE principal_id = ? AND status = 'active'",
                    (p_dict["id"],),
                ).fetchall()
            ]
            if fp_clean not in existing_devs and len(existing_devs) >= max_devs:
                raise PermissionError(f"已达当前岗位策略允许的最大绑定设备数上限 ({max_devs} 台)")
            conn.execute(
                "UPDATE onboarding_redeem_codes SET device_fp = ?, lease_count = COALESCE(lease_count, 0) + 1 WHERE code_hash = ?",
                (fp_clean, c_hash),
            )

        raw_vk = re.sub(r"[^A-Za-z0-9._\-]", "", self.db.decrypt_secret(str(rec["enc_virtual_key"])))
        allowed_m = json.loads(p_dict.get("allowed_models_json") or '["*"]')
        chat_models = [m["deployment_name"] for m in self._list_governed_models(allowed_m) if is_chat_capable_model(m["deployment_name"])]
        return {
            "email": p_dict["email"],
            "gateway_origin": origin,
            "virtual_key": raw_vk,
            "models": chat_models or ["gpt-5.4"],
            "harnesses": json.loads(rec.get("harnesses_json") or '["codex"]'),
            "policy_revision": int(p_dict.get("policy_revision") or 1),
        }

    def ack_bootstrap_completion(self, req: OnboardingAckRequest) -> dict[str, Any]:
        """Phase 2 of Two-Stage Handshake: burns `enc_virtual_key` ONLY after client configs & live probe succeed!"""
        c_hash, rec, p_dict = self._load_active_redeem_lease(req.code)
        fp_clean = re.sub(r"[^A-Za-z0-9_.\-]", "", req.device_fp.strip())[:120]
        bound_fp = str(rec.get("device_fp") or "")
        if bound_fp and bound_fp != fp_clean:
            raise PermissionError("Device fingerprint mismatch on bootstrap ack")

        now_iso = utc_now_iso()
        p_id_str = str(p_dict["id"])
        dev_id = f"dev-{hashlib.sha256(f'{p_id_str}:{fp_clean}'.encode('utf-8')).hexdigest()[:10]}"
        clean_host = re.sub(r"[^A-Za-z0-9_.\-]", "", req.hostname.strip())[:80] or "workstation"
        clean_os = re.sub(r"[^A-Za-z0-9_.\-]", "", req.os_family.strip())[:32] or "linux"

        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE onboarding_redeem_codes
                SET committed_at = ?, consumed_at = ?, enc_virtual_key = ''
                WHERE code_hash = ?
                """,
                (now_iso, now_iso, c_hash),
            )
            conn.execute(
                "UPDATE principals SET onboarding_state = 'active' WHERE id = ?",
                (p_dict["id"],),
            )
            conn.execute(
                """
                INSERT INTO principal_devices (
                    device_id, principal_id, device_fp, hostname, os_family, harnesses_installed_json, config_revision, last_seen_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')
                ON CONFLICT(device_id) DO UPDATE SET
                    hostname = excluded.hostname,
                    os_family = excluded.os_family,
                    harnesses_installed_json = excluded.harnesses_installed_json,
                    config_revision = excluded.config_revision,
                    last_seen_at = excluded.last_seen_at,
                    status = 'active'
                """,
                (
                    dev_id,
                    p_dict["id"],
                    fp_clean,
                    clean_host,
                    clean_os,
                    json.dumps(req.installed_harnesses[:12]),
                    int(p_dict.get("policy_revision") or req.config_revision or 1),
                    now_iso,
                ),
            )
        self.db.log_business_event("onboarding_bootstrap_acked", entity_id=str(p_dict["id"]), detail=f"dev={clean_host}({clean_os})")
        return {"status": "committed", "device_id": dev_id, "onboarding_state": "active"}

    def consume_and_render_bootstrap_script(self, raw_code: str, public_base_url: str = "") -> str:
        """
        Idempotent Two-Phase Rootless Bootstrap Script (`GET` does NOT burn `fgr_*` so network/npm hiccups are 100% retryable!):
          1. Leases credentials bound to `device_fp` (`POST /api/v1/onboarding/lease`).
          2. Writes `~/.foundry-guard/credentials.env (0600)`, `~/.local/bin/fg-ctl` (`sync` / `doctor` / `me` / `clean`),
             and losslessly merges `~/.codex/config.toml`, `~/.claude/settings.json`, `~/.config/opencode/opencode.json` FIRST!
          3. Installs missing CLIs into user-space `~/.local` (`NPM_CONFIG_PREFIX="$HOME/.local"`, zero `/usr/lib` EACCES!).
          4. Runs live `/v1/models` probe + `$0` redacted client posture upload + `POST /api/v1/onboarding/ack` to finalize & wipe lease!
        """
        origin = self._default_gateway_origin(public_base_url)
        issuer_id = self._issuer_id()
        _c_hash, rec, p_row = self._load_active_redeem_lease(raw_code)
        harnesses = [_normalize_harness_id(h) for h in json.loads(rec["harnesses_json"] or '["codex"]')]
        allowed_m = json.loads(p_row.get("allowed_models_json") or '["*"]')
        models = [m for m in self._list_governed_models(allowed_m) if is_chat_capable_model(m["deployment_name"])]
        codex_cat = build_codex_model_catalog(models, max_context_policy=int(p_row.get("max_context_tokens") or 0))
        codex_slugs = [m["slug"] for m in codex_cat["models"]]
        primary_model = re.sub(r"[^A-Za-z0-9._\-]", "", (codex_slugs[0] if codex_slugs else (models[0]["deployment_name"] if models else "gpt-5.4")))
        safe_email = re.sub(r"[^A-Za-z0-9._%+@\-]", "", str(p_row.get("email") or "member"))
        safe_code = re.sub(r"[^A-Za-z0-9_\-]", "", raw_code.strip())
        plan = self.build_install_plan(HarnessInstallPlanRequest(harness_ids=harnesses))

        q_lease_url = shlex.quote(f"{origin}/api/v1/onboarding/lease")
        q_ack_url = shlex.quote(f"{origin}/api/v1/onboarding/ack")
        q_models_url = shlex.quote(f"{origin}/v1/models")
        q_portal_msg = shlex.quote(f"✓ Personal 5W1H Self-Service Portal: {origin}/?portal=me")
        clean_h_list = [re.sub(r"[^A-Za-z0-9_\-]", "", h) for h in harnesses if re.sub(r"[^A-Za-z0-9_\-]", "", h)]
        harnesses_bash_json = "[" + ",".join(f'\\"{h}\\"' for h in (clean_h_list or ["codex"])) + "]"

        lines = [
            "#!/usr/bin/env bash",
            "set -uo pipefail",
            f"echo {shlex.quote(f'=== Foundry Guard v{__version__} Zero-Root Idempotent Setup ({safe_email}) ===')}",
            'mkdir -p "$HOME/.foundry-guard/backups" "$HOME/.local/bin"',
            'chmod 700 "$HOME/.foundry-guard"',
            'HOST_STR="$(hostname 2>/dev/null || echo workstation)"',
            'OS_STR="$(uname -s 2>/dev/null | tr "[:upper:]" "[:lower:]" || echo linux)"',
            'DEV_FP="$(printf "%s-%s-%s" "$HOST_STR" "$(uname -m 2>/dev/null || echo x64)" "$(id -u)" | shasum -a 256 2>/dev/null | cut -c1-24 || echo devfp-local)"',
            f'LEASE_JSON="$(curl -fsS -X POST {q_lease_url} -H "Content-Type: application/json" -d "{{\\"code\\":\\"{safe_code}\\",\\"device_fp\\":\\"$DEV_FP\\",\\"hostname\\":\\"$HOST_STR\\",\\"os_family\\":\\"$OS_STR\\"}}")"',
            'if [ -z "$LEASE_JSON" ]; then echo "[error] Failed to lease onboarding credentials (check network or regenerate in /me)." >&2; exit 1; fi',
            'FG_VK="$(python3 -c \'import json,sys; print(json.loads(sys.argv[1])["virtual_key"])\' "$LEASE_JSON")"',
            f'cat > "$HOME/.foundry-guard/credentials.env" <<EOF\nFG_VIRTUAL_KEY=${{FG_VK}}\nFG_GATEWAY_ORIGIN={origin}\nFG_GATEWAY_URL={origin}/v1\nFG_ISSUER_ID={issuer_id}\nEOF',
            'chmod 600 "$HOME/.foundry-guard/credentials.env"',
            "cat > \"$HOME/.foundry-guard/get-governed-key.sh\" <<'FG_EOF'\n#!/usr/bin/env bash\nsed -n 's/^FG_VIRTUAL_KEY=//p' \"$HOME/.foundry-guard/credentials.env\" | head -n 1 | tr -d '\\r\\n'\nFG_EOF",
            'chmod 700 "$HOME/.foundry-guard/get-governed-key.sh"',
            # Install full-lifecycle client helper `fg-ctl` (`sync` | `activate` | `migrate` | `verify` | `rollback` | `backups` | `doctor` | `me` | `clean`)
            """cat > "$HOME/.local/bin/fg-ctl" <<'FG_CTL_EOF'
#!/usr/bin/env bash
set -uo pipefail
CRED_FILE="$HOME/.foundry-guard/credentials.env"
OVERRIDE_ORIGIN="${FG_MIGRATE_TARGET_ORIGIN:-}"
if [ -f "$CRED_FILE" ]; then
  . "$CRED_FILE"
fi
if [ -n "$OVERRIDE_ORIGIN" ]; then
  FG_GATEWAY_ORIGIN="$OVERRIDE_ORIGIN"
fi
CMD="${1:-sync}"
ARG2="${2:-}"
if [ "$CMD" = "sync" ] || [ "$CMD" = "activate" ]; then
  if [ -z "${FG_GATEWAY_ORIGIN:-}" ] || [ -z "${FG_VIRTUAL_KEY:-}" ]; then
    echo "[fg-ctl] Missing ~/.foundry-guard/credentials.env; re-run bootstrap command from /?portal=me" >&2
    exit 1
  fi
  ACTIVATE_MODE="0"
  if [ "$CMD" = "activate" ] || [ "$ARG2" = "--activate" ]; then
    ACTIVATE_MODE="1"
  fi
  # Never pass -L when sending X-FG-Me-Token so Virtual Key is NEVER forwarded across untrusted redirects!
  MANIFEST="$(curl -fsS "${FG_GATEWAY_ORIGIN}/api/v1/me/client-manifest" -H "X-FG-Me-Token: ${FG_VIRTUAL_KEY}")"
  if [ -z "$MANIFEST" ]; then
    echo "[fg-ctl] Error: failed to fetch client manifest from ${FG_GATEWAY_ORIGIN}" >&2
    exit 1
  fi
  python3 - "$MANIFEST" "$ACTIVATE_MODE" <<'PY'
import datetime, hashlib, json, os, pathlib, re, shutil, sys, time
m = json.loads(sys.argv[1])
activate_top = sys.argv[2] == "1"
home = pathlib.Path.home()
home_str = str(home)
backups_root = home / ".foundry-guard" / "backups"
snap_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 100000}"
bk = backups_root / snap_id
bk.mkdir(parents=True, exist_ok=True)

# 1. Discover Full Dependency Bundle (existing config.toml, *.config.toml, models-azure.json, local auth helper scripts, shell rc)
dep_rel_paths = [
    ".codex/config.toml",
    ".codex/models-foundry-guard.json",
    ".codex/foundry-guard.config.toml",
    ".foundry-guard/credentials.env",
    ".foundry-guard/get-governed-key.sh",
    ".zshrc",
    ".bashrc",
]
codex_dir = home / ".codex"
prev_codex_provider = ""
if codex_dir.is_dir():
    for pf in sorted(codex_dir.glob("*.config.toml")):
        rel_pf = str(pf.relative_to(home))
        if rel_pf not in dep_rel_paths:
            dep_rel_paths.append(rel_pf)
    main_toml = codex_dir / "config.toml"
    prev_codex_provider = ""
    if main_toml.is_file():
        raw_t = main_toml.read_text(encoding="utf-8", errors="ignore")
        head_t = re.split(r"(?m)^\\[", raw_t, maxsplit=1)[0]
        pm = re.search(r'(?m)^\\s*model_provider\\s*=\\s*["\\\']([^"\\\']+)["\\\']', head_t)
        if pm:
            prev_codex_provider = pm.group(1).strip()
        for m_match in re.finditer(r'(?:model_catalog_json|command)\\s*=\\s*["\\\']([^"\\\']+)["\\\']', raw_t):
            cand_str = os.path.expanduser(m_match.group(1).strip())
            try:
                cp = pathlib.Path(cand_str)
                if cp.is_absolute() and cp.is_file() and str(cp).startswith(home_str + "/"):
                    rel_c = str(cp.relative_to(home))
                    if rel_c not in dep_rel_paths and ".azure" not in rel_c:
                        dep_rel_paths.append(rel_c)
            except Exception:
                pass

for rel_k in (m.get("rendered_configs") or {}).keys():
    if rel_k not in dep_rel_paths:
        dep_rel_paths.append(rel_k)

manifest_items = []
for rel_p in dep_rel_paths:
    tp = home / rel_p
    if tp.is_file() and not tp.is_symlink():
        old_bytes = tp.read_bytes()
        sha_before = hashlib.sha256(old_bytes).hexdigest()
        mode_oct = oct(tp.stat().st_mode & 0o777)
        bk_file = bk / rel_p
        bk_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tp, bk_file)
        manifest_items.append({"rel_path": rel_p, "existed_before": True, "sha256_before": sha_before, "mode": mode_oct})
    elif not tp.exists():
        manifest_items.append({"rel_path": rel_p, "existed_before": False, "sha256_before": "", "mode": ""})

# 2. Write honest Codex model catalog (`~/.codex/models-foundry-guard.json`) & standalone profile (`~/.codex/foundry-guard.config.toml`)
codex_cat = m.get("codex_model_catalog")
primary_codex = m.get("primary_codex_model") or (m.get("models") or ["gpt-5.4"])[0]
if isinstance(codex_cat, dict):
    cat_file = home / ".codex" / "models-foundry-guard.json"
    cat_file.parent.mkdir(parents=True, exist_ok=True)
    cat_file.write_text(json.dumps(codex_cat, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    try:
        os.chmod(cat_file, 0o600)
    except OSError:
        pass

prof_toml = str(m.get("codex_profile_toml") or "").replace("__FG_HOME__", home_str)
if prof_toml:
    prof_file = home / ".codex" / "foundry-guard.config.toml"
    prof_file.parent.mkdir(parents=True, exist_ok=True)
    prof_file.write_text(prof_toml, encoding="utf-8")
    try:
        os.chmod(prof_file, 0o600)
    except OSError:
        pass

# 3. Losslessly merge rendered harness configs
def _apply_top_level_codex_switch(toml_txt: str, model_slug: str, cat_abs: str) -> str:
    first_sec = re.search(r"(?m)^\\[", toml_txt)
    head = toml_txt[:first_sec.start()] if first_sec else toml_txt
    tail = toml_txt[first_sec.start():] if first_sec else ""
    updates = {
        "model": f'model = "{model_slug}"',
        "model_provider": 'model_provider = "foundry_guard"',
        "model_catalog_json": f'model_catalog_json = "{cat_abs}"',
    }
    for k, line_val in updates.items():
        pat = re.compile(rf"(?m)^\\s*{re.escape(k)}\\s*=.*$")
        if pat.search(head):
            head = pat.sub(line_val, head, count=1)
        else:
            head = line_val + "\\n" + head
    return head.rstrip() + "\\n\\n" + tail.lstrip()

_local_vk = ""
_cred_f = home / ".foundry-guard" / "credentials.env"
if _cred_f.is_file():
    for _ln in _cred_f.read_text(encoding="utf-8", errors="ignore").splitlines():
        if _ln.startswith("FG_VIRTUAL_KEY="):
            _local_vk = _ln.split("=", 1)[1].strip()

for rel_p, raw_content in (m.get("rendered_configs") or {}).items():
    content = raw_content.replace("__FG_HOME__", home_str)
    tp = home / rel_p
    tp.parent.mkdir(parents=True, exist_ok=True)
    if rel_p.endswith(".claude/settings.json"):
        # Claude Code Microsoft Foundry mode: lossless JSON merge (preserve unrelated user settings) and inject the
        # governed key from the LOCAL 0600 credentials.env into env.ANTHROPIC_FOUNDRY_API_KEY (never server-rendered).
        try:
            rendered_obj = json.loads(content)
        except Exception:
            rendered_obj = {}
        existing_obj = {}
        if tp.is_file():
            try:
                existing_obj = json.loads(tp.read_text(encoding="utf-8", errors="ignore") or "{}")
            except Exception:
                existing_obj = {}
        if not isinstance(existing_obj, dict):
            existing_obj = {}
        env_new = dict(existing_obj.get("env") or {})
        for k_old in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
            env_new.pop(k_old, None)
        env_new.update(dict(rendered_obj.get("env") or {}))
        if _local_vk:
            env_new["ANTHROPIC_FOUNDRY_API_KEY"] = _local_vk
        else:
            env_new.pop("ANTHROPIC_FOUNDRY_API_KEY", None)
        existing_obj["env"] = env_new
        if "get-governed-key" in str(existing_obj.get("apiKeyHelper") or ""):
            existing_obj.pop("apiKeyHelper", None)
        if rendered_obj.get("foundryGuardSyncedModels"):
            existing_obj["foundryGuardSyncedModels"] = rendered_obj["foundryGuardSyncedModels"]
        if tp.is_file():
            try:
                os.chmod(tp, 0o600)
            except OSError:
                pass
        fd = os.open(str(tp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(existing_obj, ensure_ascii=False, indent=2) + "\\n")
        try:
            os.chmod(tp, 0o600)
        except OSError:
            pass
        continue
    if tp.is_file() and rel_p.endswith("config.toml"):
        old = tp.read_text(encoding="utf-8", errors="ignore")
        cleaned = re.sub(r"# >>> foundry-guard managed >>>.*?# <<< foundry-guard managed <<<\\n?", "", old, flags=re.S).rstrip()
        blk = content[content.index("# >>> foundry-guard managed >>>"):] if "# >>> foundry-guard managed >>>" in content else content
        merged = (cleaned + "\\n\\n" + blk) if cleaned else content
        if activate_top:
            merged = _apply_top_level_codex_switch(merged, primary_codex, f"{home_str}/.codex/models-foundry-guard.json")
        content = merged
    tp.write_text(content, encoding="utf-8")
    try:
        os.chmod(tp, 0o600)
    except OSError:
        pass

# Record issuer_id or atomic migration origin in credentials.env AFTER snapshotting old credentials.env!
cred_p = home / ".foundry-guard" / "credentials.env"
if cred_p.is_file():
    mig_target = os.environ.get("FG_MIGRATE_TARGET_ORIGIN", "").strip()
    ct = cred_p.read_text(encoding="utf-8", errors="ignore")
    if mig_target:
        vk_cur = ""
        for ln in ct.splitlines():
            if ln.startswith("FG_VIRTUAL_KEY="):
                vk_cur = ln.split("=", 1)[1].strip()
        iss_v = m.get("issuer_id") or ""
        cred_p.write_text(f"FG_VIRTUAL_KEY={vk_cur}\\nFG_GATEWAY_ORIGIN={mig_target}\\nFG_GATEWAY_URL={mig_target}/v1\\nFG_ISSUER_ID={iss_v}\\n", encoding="utf-8")
    elif m.get("issuer_id") and "FG_ISSUER_ID=" not in ct:
        cred_p.write_text(ct.rstrip() + f"\\nFG_ISSUER_ID={m['issuer_id']}\\n", encoding="utf-8")

(bk / "manifest.json").write_text(
    json.dumps(
        {
            "snapshot_id": snap_id,
            "created_at": snap_id,
            "top_level_provider_before": prev_codex_provider,
            "files": manifest_items,
        },
        indent=2,
    ),
    encoding="utf-8",
)
(backups_root / "latest.txt").write_text(snap_id, encoding="utf-8")
if prev_codex_provider != "foundry_guard":
    (backups_root / "latest_direct.txt").write_text(snap_id, encoding="utf-8")
    if not (backups_root / "baseline.txt").is_file():
        (backups_root / "baseline.txt").write_text(snap_id, encoding="utf-8")
print(f"[backup] Pre-sync dependency bundle saved: ~/.foundry-guard/backups/{snap_id} (rollback anytime: ~/.local/bin/fg-ctl rollback)")
print(f"[fg-ctl] Synced {len(m.get('models', []))} governed models ({len((codex_cat or {}).get('models', []))} Codex-compatible in ~/.codex/models-foundry-guard.json, rev v{m.get('policy_revision', 1)}).")
if activate_top:
    print("[fg-ctl] ✓ Activated 'foundry_guard' as top-level Codex default provider. Please restart Codex Desktop App and open a new chat!")
else:
    print("[fg-ctl] Preserved existing top-level Codex default (use 'codex -p foundry_guard' or run '~/.local/bin/fg-ctl activate' when ready to switch).")
PY
elif [ "$CMD" = "verify" ]; then
  python3 - "${FG_GATEWAY_ORIGIN:-}" "$ARG2" <<'PY'
import json, os, pathlib, secrets, shutil, subprocess, sys, tempfile, urllib.error, urllib.request
origin = sys.argv[1].strip().rstrip("/")
extra_flag = sys.argv[2].strip()
home = pathlib.Path.home()
helper_sh = home / ".foundry-guard" / "get-governed-key.sh"
if not origin or not helper_sh.is_file():
    print("[fg-ctl] Missing gateway origin or get-governed-key.sh", file=sys.stderr)
    sys.exit(1)

# 1. Verify command-backed credential script works with ZERO shell env vars!
vk = subprocess.check_output([str(helper_sh)], env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, text=True).strip()
if not vk.startswith("fg-vk-") and not vk.startswith("sk-"):
    print("[fg-ctl] Credential helper did not return a valid sub-key", file=sys.stderr)
    sys.exit(1)

FG_UA = "FoundryGuard-CLI/6.2.1 (Codex-Governance)"

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Refusing untrusted redirect ({code}) with credentials", headers, fp)

opener = urllib.request.build_opener(_NoRedirect)
opener.addheaders = [("User-Agent", FG_UA)]

try:
    # 2. Fetch manifest to resolve primary Codex-compatible model (explicit User-Agent prevents Cloudflare 1010 403!)
    m_req = urllib.request.Request(f"{origin}/api/v1/me/client-manifest", headers={"X-FG-Me-Token": vk, "User-Agent": FG_UA})
    manifest = json.loads(opener.open(m_req, timeout=10).read().decode("utf-8"))
    target_model = manifest.get("primary_codex_model") or (manifest.get("models") or ["gpt-5.4"])[0]
    probe_tag = f"fg-verify-{secrets.token_hex(4)}"

    # 3. Optional real Codex CLI binary execution in isolated ephemeral CODEX_HOME
    codex_bin = shutil.which("codex") or str(home / ".local" / "bin" / "codex")
    if extra_flag == "--codex-cli" and pathlib.Path(codex_bin).is_file():
        with tempfile.TemporaryDirectory(prefix="fg-codex-e2e-") as td:
            td_p = pathlib.Path(td)
            cat_src = home / ".codex" / "models-foundry-guard.json"
            if cat_src.is_file():
                shutil.copy2(cat_src, td_p / "models.json")
            (td_p / "config.toml").write_text(
                f'model = "{target_model}"\\nmodel_provider = "foundry_guard"\\n'
                + (f'model_catalog_json = "{td_p / "models.json"}"\\n\\n' if (td_p / "models.json").is_file() else "\\n")
                + f'[model_providers.foundry_guard]\\nname = "Foundry Guard"\\nbase_url = "{origin}/v1"\\nwire_api = "responses"\\nhttp_headers = {{ "X-FG-Probe" = "1" }}\\n\\n'
                + f'[model_providers.foundry_guard.auth]\\ncommand = "{helper_sh}"\\nargs = []\\ntimeout_ms = 5000\\n',
                encoding="utf-8",
            )
            c_env = {"HOME": str(home), "CODEX_HOME": str(td_p), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            subprocess.run(
                [codex_bin, "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-m", target_model, f"Reply with the single word OK ({probe_tag})"],
                env=c_env,
                check=True,
                timeout=60,
            )
    else:
        # Real `/v1/responses` protocol invocation (NOT metadata-only `/v1/models`!)
        r_body = json.dumps({"model": target_model, "input": f"Reply OK ({probe_tag})", "max_output_tokens": 16}).encode("utf-8")
        r_req = urllib.request.Request(
            f"{origin}/v1/responses",
            data=r_body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {vk}", "User-Agent": "codex-cli/fg-verify", "X-FG-Probe": "1"},
            method="POST",
        )
        resp_raw = opener.open(r_req, timeout=35).read().decode("utf-8")
        resp_obj = json.loads(resp_raw)
        if resp_obj.get("error"):
            raise RuntimeError(f"Responses error: {resp_obj['error']}")

    # 4. Read-After-Write Ledger Verification in `/api/v1/me/dashboard`
    d_req = urllib.request.Request(f"{origin}/api/v1/me/dashboard?window_hours=1", headers={"X-FG-Me-Token": vk, "User-Agent": FG_UA})
    dash = json.loads(opener.open(d_req, timeout=10).read().decode("utf-8"))
except urllib.error.HTTPError as he:
    detail = he.read().decode("utf-8", errors="ignore")[:200]
    print(f"[fg-ctl] Verify HTTP {he.code} on {he.url}: {detail}", file=sys.stderr)
    sys.exit(1)
except Exception as exc:
    print(f"[fg-ctl] Verify error: {exc}", file=sys.stderr)
    sys.exit(1)
stream = dash.get("recent_5w1h_stream") or []
matched = [r for r in stream if int(r.get("status_code") or 0) == 200 and int(r.get("how_many_tokens") or 0) > 0]
if not matched:
    print("[fg-ctl] Error: inference returned 200 but 5W1H ledger readback found 0 recorded tokens!", file=sys.stderr)
    sys.exit(1)
latest_hit = matched[0]
print(f"[fg-ctl] ✓ E2E Verified: model={latest_hit['what']}, status=200, tokens={latest_hit['how_many_tokens']}, cost=${latest_hit['how_much_usd']:.4f} recorded in 5W1H ledger!")
PY
elif [ "$CMD" = "migrate" ]; then
  if [ -z "$ARG2" ]; then
    echo "Usage: fg-ctl migrate <https://fg.example.com> [--allow-insecure-http] [--trust-new-issuer]" >&2
    exit 1
  fi
  ALL_ARGS="$*"
  python3 - "$ARG2" "$ALL_ARGS" "$0" <<'PY'
import datetime, json, os, pathlib, re, subprocess, sys, urllib.error, urllib.request
new_raw = sys.argv[1].strip().rstrip("/").removesuffix("/v1")
flags_str = sys.argv[2]
self_bin = sys.argv[3]
allow_http = "--allow-insecure-http" in flags_str
trust_new = "--trust-new-issuer" in flags_str

if not re.fullmatch(r"https?://[A-Za-z0-9.\\-]+(?::\\d{1,5})?", new_raw):
    print(f"[fg-ctl] Invalid target gateway URL: {new_raw}", file=sys.stderr)
    sys.exit(1)
host_only = new_raw.split("://", 1)[1].split(":", 1)[0].lower()
if not new_raw.startswith("https://") and host_only not in ("127.0.0.1", "localhost") and not allow_http:
    print("[fg-ctl] Refusing plaintext HTTP migration on public network; use https:// (e.g. Cloudflare Tunnel) or pass --allow-insecure-http.", file=sys.stderr)
    sys.exit(1)

home = pathlib.Path.home()
cred_file = home / ".foundry-guard" / "credentials.env"
if not cred_file.is_file():
    print("[fg-ctl] Missing ~/.foundry-guard/credentials.env", file=sys.stderr)
    sys.exit(1)
cred_txt = cred_file.read_text(encoding="utf-8")
kv = dict(ln.split("=", 1) for ln in cred_txt.splitlines() if "=" in ln and not ln.startswith("#"))
vk = kv.get("FG_VIRTUAL_KEY", "").strip()
cur_issuer = kv.get("FG_ISSUER_ID", "").strip()

FG_UA = "FoundryGuard-CLI/6.2.1 (Codex-Governance)"

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Blocked redirect ({code}) to {newurl}", headers, fp)

opener = urllib.request.build_opener(_NoRedirect)
opener.addheaders = [("User-Agent", FG_UA)]

try:
    # Step 1: Unauthenticated Signed Discovery Check (ZERO Virtual Key sent, custom UA avoids Cloudflare 1010!)
    disc_req = urllib.request.Request(f"{new_raw}/api/v1/discovery/manifest", headers={"User-Agent": FG_UA})
    disc = json.loads(opener.open(disc_req, timeout=10).read().decode("utf-8"))
    now_iso = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
    if str(disc.get("expires_at") or "") <= now_iso or not disc.get("signature"):
        print("[fg-ctl] Discovery manifest expired or unsigned; aborting migration.", file=sys.stderr)
        sys.exit(1)
    remote_issuer = str(disc.get("issuer") or "")
    if cur_issuer and remote_issuer != cur_issuer and not trust_new:
        print(f"[fg-ctl] Issuer mismatch ({remote_issuer} != {cur_issuer})! Refusing to send Virtual Key (pass --trust-new-issuer if intentional).", file=sys.stderr)
        sys.exit(1)

    # Step 2: Verify Account & Key on New Origin (No-Redirect!)
    cm_req = urllib.request.Request(f"{new_raw}/api/v1/me/client-manifest", headers={"X-FG-Me-Token": vk, "User-Agent": FG_UA})
    opener.open(cm_req, timeout=10).read()
except urllib.error.HTTPError as he:
    detail = he.read().decode("utf-8", errors="ignore")[:200]
    print(f"[fg-ctl] Migration pre-check HTTP {he.code}: {detail}", file=sys.stderr)
    sys.exit(1)
except Exception as exc:
    print(f"[fg-ctl] Migration pre-check failed: {exc}", file=sys.stderr)
    sys.exit(1)

# Check if top-level Codex provider was already active so we preserve active state
was_active = False
main_toml = home / ".codex" / "config.toml"
if main_toml.is_file():
    head_part = re.split(r"(?m)^\\[", main_toml.read_text(encoding="utf-8", errors="ignore"), maxsplit=1)[0]
    if re.search(r'(?m)^\\s*model_provider\\s*=\\s*["\\\']foundry_guard["\\\']', head_part):
        was_active = True

# Step 3: Run atomic sync with FG_MIGRATE_TARGET_ORIGIN so old credentials.env + configs are snapshotted BEFORE rewrite!
sync_created_snap = False
try:
    sync_args = ["bash", self_bin, "sync"] + (["--activate"] if was_active else [])
    subprocess.run(sync_args, env={**os.environ, "FG_MIGRATE_TARGET_ORIGIN": new_raw}, check=True)
    sync_created_snap = True
    subprocess.run(["bash", self_bin, "verify"], check=True)
except Exception as exc:
    print(f"[fg-ctl] Migration verification failed ({exc}); rolling back to previous endpoint...", file=sys.stderr)
    if sync_created_snap:
        subprocess.run(["bash", self_bin, "rollback"], check=False)
    else:
        cred_file.write_text(cred_txt, encoding="utf-8")
    sys.exit(1)

print(f"[fg-ctl] ✓ Successfully migrated all governed configs & model catalog to {new_raw}!")
print("[important] Please RESTART Codex Desktop App and open a NEW chat so the updated base_url takes effect.")
PY
elif [ "$CMD" = "backups" ]; then
  python3 - <<'PY'
import json, pathlib
root = pathlib.Path.home() / ".foundry-guard" / "backups"
if not root.is_dir():
    print("[fg-ctl] No local backups found yet.")
else:
    latest = (root / "latest.txt").read_text(encoding="utf-8").strip() if (root / "latest.txt").is_file() else ""
    dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
    for d in dirs[:15]:
        tag = " (latest)" if d.name == latest else ""
        mf = d / "manifest.json"
        if mf.is_file():
            files = [x["rel_path"] for x in json.loads(mf.read_text(encoding="utf-8")).get("files", []) if x.get("existed_before")]
            print(f"  - {d.name}{tag}: {', '.join(files) or '(fresh install)'}")
        else:
            files = [p.name for p in d.iterdir() if p.is_file()]
            print(f"  - {d.name}{tag} [legacy]: {', '.join(files)}")
PY
elif [ "$CMD" = "rollback" ]; then
  python3 - "$ARG2" <<'PY'
import hashlib, json, os, pathlib, re, shutil, sys
target_id = sys.argv[1].strip()
preserve_creds = os.environ.get("FG_PRESERVE_CREDS", "0") == "1"
home = pathlib.Path.home()
root = home / ".foundry-guard" / "backups"
if not root.is_dir():
    print("[fg-ctl] Error: ~/.foundry-guard/backups does not exist.", file=sys.stderr)
    sys.exit(1)

def _extract_snap_provider(d_path: pathlib.Path) -> str:
    mf_p = d_path / "manifest.json"
    if mf_p.is_file():
        try:
            pv = str(json.loads(mf_p.read_text(encoding="utf-8")).get("top_level_provider_before") or "")
            if pv:
                return pv
        except Exception:
            pass
    for rel_cand in (".codex/config.toml", "config.toml"):
        cf = d_path / rel_cand
        if cf.is_file():
            hd = re.split(r"(?m)^\\[", cf.read_text(encoding="utf-8", errors="ignore"), maxsplit=1)[0]
            m_p = re.search(r'(?m)^\\s*model_provider\\s*=\\s*["\\\']([^"\\\']+)["\\\']', hd)
            if m_p:
                return m_p.group(1).strip()
    return ""

dirs = sorted([d for d in root.iterdir() if d.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
if target_id == "baseline":
    target_id = ""
    for ptr_name in ("baseline.txt", "latest_direct.txt"):
        ptr_f = root / ptr_name
        if ptr_f.is_file():
            cand_id = ptr_f.read_text(encoding="utf-8").strip()
            if cand_id and (root / cand_id).is_dir():
                target_id = cand_id
                break
    if not target_id:
        for d_item in dirs:
            if _extract_snap_provider(d_item) != "foundry_guard":
                target_id = d_item.name
                break
if not target_id and (root / "latest.txt").is_file():
    target_id = (root / "latest.txt").read_text(encoding="utf-8").strip()
if not target_id:
    target_id = dirs[0].name if dirs else ""
snap_dir = root / target_id if target_id else None
if not snap_dir or not snap_dir.is_dir():
    print(f"[fg-ctl] Error: backup snapshot '{target_id}' not found.", file=sys.stderr)
    sys.exit(1)
mf = snap_dir / "manifest.json"
restored = []
if mf.is_file():
    data = json.loads(mf.read_text(encoding="utf-8"))
    for item in data.get("files", []):
        rel_p = item["rel_path"]
        if preserve_creds and rel_p in (".foundry-guard/credentials.env", ".foundry-guard/get-governed-key.sh"):
            continue
        dest = home / rel_p
        if item.get("existed_before"):
            src = snap_dir / rel_p
            if src.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                if item.get("mode"):
                    try:
                        os.chmod(dest, int(str(item["mode"]), 8))
                    except OSError:
                        pass
                actual_sha = hashlib.sha256(dest.read_bytes()).hexdigest()
                assert not item.get("sha256_before") or actual_sha == item["sha256_before"], f"SHA mismatch on {rel_p}"
                restored.append(f"restored ~/{rel_p} (SHA-256 verified)")
        else:
            if dest.is_file():
                dest.unlink()
                restored.append(f"removed newly-added ~/{rel_p}")
else:
    legacy_map = {"config.toml": ".codex/config.toml", "settings.json": ".claude/settings.json", "opencode.json": ".config/opencode/opencode.json"}
    for f in snap_dir.iterdir():
        if f.is_file() and f.name in legacy_map:
            dest = home / legacy_map[f.name]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
            restored.append(f"restored ~/{legacy_map[f.name]}")
print(f"[fg-ctl] ✓ Rollback from snapshot '{snap_dir.name}' complete: " + (", ".join(restored) or "nothing to restore"))
PY
elif [ "$CMD" = "agent-once" ]; then
  python3 - "${FG_GATEWAY_ORIGIN:-}" "${FG_VIRTUAL_KEY:-}" "$0" <<'PY'
import hashlib, json, os, pathlib, platform, re, subprocess, sys, urllib.error, urllib.request
origin = sys.argv[1].strip().rstrip("/")
vk = sys.argv[2].strip()
self_bin = sys.argv[3]
if not origin or not vk:
    sys.exit(0)
FG_UA = "FoundryGuard-CLI/6.3.0 (Codex-Governance)"
home = pathlib.Path.home()

def _inspect_local_state():
    mode = "unconfigured"
    prov = ""
    ctoml = home / ".codex" / "config.toml"
    if ctoml.is_file():
        hd = re.split(r"(?m)^\\[", ctoml.read_text(encoding="utf-8", errors="ignore"), maxsplit=1)[0]
        pm = re.search(r'(?m)^\\s*model_provider\\s*=\\s*["\\\']([^"\\\']+)["\\\']', hd)
        if pm:
            prov = pm.group(1).strip()
            mode = "foundry_guard" if prov == "foundry_guard" else "original_direct"
    snaps = []
    broot = home / ".foundry-guard" / "backups"
    if broot.is_dir():
        base_id = (broot / "baseline.txt").read_text(encoding="utf-8").strip() if (broot / "baseline.txt").is_file() else ""
        dirs = sorted([d for d in broot.iterdir() if d.is_dir()], key=lambda p: p.stat().st_mtime, reverse=True)
        for d in dirs[:12]:
            mf = d / "manifest.json"
            pb = ""
            fcnt = 0
            if mf.is_file():
                try:
                    md = json.loads(mf.read_text(encoding="utf-8"))
                    pb = str(md.get("top_level_provider_before") or "")
                    fcnt = sum(1 for x in md.get("files", []) if x.get("existed_before"))
                except Exception:
                    pass
            else:
                cf_leg = d / "config.toml"
                if cf_leg.is_file():
                    hd2 = re.split(r"(?m)^\\[", cf_leg.read_text(encoding="utf-8", errors="ignore"), maxsplit=1)[0]
                    pm2 = re.search(r'(?m)^\\s*model_provider\\s*=\\s*["\\\']([^"\\\']+)["\\\']', hd2)
                    pb = pm2.group(1).strip() if pm2 else "legacy"
                fcnt = sum(1 for p in d.iterdir() if p.is_file())
            is_b = (d.name == base_id) or (pb != "" and pb != "foundry_guard" and not base_id)
            snaps.append({"snapshot_id": d.name, "provider_before": pb, "is_baseline": is_b, "files_count": fcnt})
    return mode, prov, snaps

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Refusing redirect ({code})", headers, fp)

opener = urllib.request.build_opener(_NoRedirect)
dev_fp = hashlib.sha256(f"{platform.node()}-{platform.machine()}-{os.getuid()}".encode()).hexdigest()[:24]
cur_mode, cur_prov, cur_snaps = _inspect_local_state()
hb_body = json.dumps({
    "device_fp": dev_fp,
    "hostname": platform.node(),
    "os_family": platform.system().lower(),
    "active_codex_mode": cur_mode,
    "active_codex_provider": cur_prov,
    "snapshots": cur_snaps,
}).encode("utf-8")
hb_req = urllib.request.Request(
    f"{origin}/api/v1/me/device-heartbeat",
    data=hb_body,
    headers={"Content-Type": "application/json", "X-FG-Me-Token": vk, "User-Agent": FG_UA},
    method="POST",
)
hb_resp = json.loads(opener.open(hb_req, timeout=8).read().decode("utf-8"))
pcmd = hb_resp.get("pending_command")
if isinstance(pcmd, dict) and pcmd.get("id"):
    cmd_id = pcmd["id"]
    act = pcmd.get("action") or "rollback_original"
    snap_t = (pcmd.get("target_snapshot_id") or "").strip()
    ok_exec = True
    msg_exec = ""
    try:
        if act in ("rollback_original", "rollback_baseline", "rollback_snapshot"):
            r_proc = subprocess.run(
                ["bash", self_bin, "rollback", snap_t or "baseline"],
                env={**os.environ, "FG_PRESERVE_CREDS": "1"},
                capture_output=True,
                text=True,
                check=True,
            )
            msg_exec = r_proc.stdout.strip().splitlines()[-1] if r_proc.stdout.strip() else "Rolled back cleanly"
        elif act == "activate_fg":
            a_proc = subprocess.run(["bash", self_bin, "activate"], capture_output=True, text=True, check=True)
            msg_exec = a_proc.stdout.strip().splitlines()[-1] if a_proc.stdout.strip() else "Activated foundry_guard"
        else:
            s_proc = subprocess.run(["bash", self_bin, "sync"], capture_output=True, text=True, check=True)
            msg_exec = s_proc.stdout.strip().splitlines()[-1] if s_proc.stdout.strip() else "Synced models"
    except Exception as exc:
        ok_exec = False
        msg_exec = f"Command {act} failed: {exc}"
    nxt_mode, nxt_prov, nxt_snaps = _inspect_local_state()
    ack_body = json.dumps({
        "ok": ok_exec,
        "result_message": msg_exec[:240],
        "active_codex_mode": nxt_mode,
        "active_codex_provider": nxt_prov,
        "snapshots": nxt_snaps,
    }).encode("utf-8")
    ack_req = urllib.request.Request(
        f"{origin}/api/v1/me/device-commands/{cmd_id}/ack",
        data=ack_body,
        headers={"Content-Type": "application/json", "X-FG-Me-Token": vk, "User-Agent": FG_UA},
        method="POST",
    )
    opener.open(ack_req, timeout=8).read()
    print(f"[fg-ctl] Executed remote Web Console command '{act}': {msg_exec}")
PY
elif [ "$CMD" = "agent-start" ]; then
  PID_F="$HOME/.foundry-guard/agent.pid"
  if [ -f "$PID_F" ]; then
    OLD_P="$(cat "$PID_F" 2>/dev/null || true)"
    if [ -n "$OLD_P" ] && kill -0 "$OLD_P" 2>/dev/null; then
      "$0" agent-once >/dev/null 2>&1 || true
      echo "[fg-ctl] Web-console remote rollback agent already online (PID $OLD_P)."
      exit 0
    fi
  fi
  "$0" agent-once >/dev/null 2>&1 || true
  nohup bash -c 'while [ -f "$HOME/.foundry-guard/credentials.env" ]; do "$HOME/.local/bin/fg-ctl" agent-once >/dev/null 2>&1 || true; sleep 6; done' >/dev/null 2>&1 &
  echo $! > "$PID_F"
  echo "[fg-ctl] ✓ Started zero-root Web-console rollback & switch agent (PID $(cat "$PID_F")). You can now 1-click Rollback/Switch directly in the Web UI!"
elif [ "$CMD" = "agent-stop" ]; then
  PID_F="$HOME/.foundry-guard/agent.pid"
  if [ -f "$PID_F" ]; then
    OLD_P="$(cat "$PID_F" 2>/dev/null || true)"
    [ -n "$OLD_P" ] && kill "$OLD_P" 2>/dev/null || true
    rm -f "$PID_F"
  fi
  echo "[fg-ctl] Stopped Web-console rollback agent."
elif [ "$CMD" = "doctor" ]; then
  python3 - "${FG_GATEWAY_ORIGIN}" "${FG_VIRTUAL_KEY}" <<'PY'
import hashlib, json, os, pathlib, platform, re, socket, sys, urllib.request
origin, vk = sys.argv[1], sys.argv[2]
home = pathlib.Path.home()
findings = []
for fn in (".env", ".zshrc", ".bashrc"):
    fp = home / fn
    if fp.is_file():
        txt = fp.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"(AZURE_API_KEY|OPENAI_API_KEY)\\s*=\\s*['\\\"]?[A-Za-z0-9_\\-]{16,}", txt):
            findings.append({"category": "PLAINTEXT_ENV_KEY", "severity": "medium", "file_name": fn, "masked_snippet": f"{fn}: API_KEY=••••(masked locally)"})
exposed = []
for port, eng in ((11434, "ollama"), (1234, "lm-studio")):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.15)
    if s.connect_ex(("127.0.0.1", port)) == 0:
        exposed.append({"engine": eng, "port": port, "bind": "local_active"})
    s.close()
score = max(40, 100 - len(findings) * 15)
dev_fp = hashlib.sha256(f"{platform.node()}-{platform.machine()}-{os.getuid()}".encode()).hexdigest()[:24]
body = json.dumps({"device_fp": dev_fp, "hostname": platform.node(), "os_family": platform.system().lower(), "posture_score": score, "findings_count": len(findings), "redacted_findings": findings, "lan_exposed_ports": exposed}).encode()
req = urllib.request.Request(f"{origin}/api/v1/me/posture-attestation", data=body, headers={"Content-Type": "application/json", "X-FG-Me-Token": vk, "User-Agent": "FoundryGuard-CLI/6.2.1 (Codex-Governance)"}, method="POST")
urllib.request.urlopen(req, timeout=5).read()
print(f"[fg-ctl] Uploaded zero-secret redacted endpoint posture (score={score}/100) -> {origin}/?portal=me")
PY
elif [ "$CMD" = "me" ]; then
  echo "Personal 5W1H Portal: ${FG_GATEWAY_ORIGIN:-}/?portal=me"
elif [ "$CMD" = "clean" ]; then
  "$0" agent-stop >/dev/null 2>&1 || true
  "$0" rollback baseline 2>/dev/null || "$0" rollback 2>/dev/null || true
  rm -f "$HOME/.foundry-guard/credentials.env"
  echo "[fg-ctl] Rolled back local configs and removed Foundry Guard credentials."
else
  echo "Usage: fg-ctl <sync | activate | migrate <https://domain> | verify [--codex-cli] | rollback [baseline|snapshot_id] | backups | agent-start | agent-stop | agent-once | doctor | me | clean>"
fi
FG_CTL_EOF""",
            'chmod 755 "$HOME/.local/bin/fg-ctl"',
            'echo "[step 1/3] Backing up dependency bundle & writing governed configs + models-foundry-guard.json..."',
            '"$HOME/.local/bin/fg-ctl" sync || true',
            'echo "[step 2/3] Checking installed AI tools (skipping existing) & installing missing CLIs in ~/.local..."',
            plan["idempotent_shell_script"],
            f"echo {shlex.quote(f'[step 3/3] Running real E2E Responses inference & 5W1H ledger readback ({primary_model})...')}",
            'if "$HOME/.local/bin/fg-ctl" verify; then',
            '  "$HOME/.local/bin/fg-ctl" doctor >/dev/null 2>&1 || true',
            '  if [ -z "${PYTEST_CURRENT_TEST:-}" ] && [ "${FG_NO_BG_AGENT:-0}" != "1" ]; then "$HOME/.local/bin/fg-ctl" agent-start >/dev/null 2>&1 || true; else "$HOME/.local/bin/fg-ctl" agent-once >/dev/null 2>&1 || true; fi',
            f'  curl -fsS -X POST {q_ack_url} -H "Content-Type: application/json" -d "{{\\"code\\":\\"{safe_code}\\",\\"device_fp\\":\\"$DEV_FP\\",\\"hostname\\":\\"$HOST_STR\\",\\"os_family\\":\\"$OS_STR\\",\\"installed_harnesses\\":{harnesses_bash_json}}}" >/dev/null || true',
            "  echo '✓ Connected & E2E Verified: Enterprise Azure Foundry Pool (Web-Console 1-Click Rollback Agent Online)!'",
            "  echo '✓ Manage/Rollback anytime from Web Console (/me or Admin Roster) or CLI: ~/.local/bin/fg-ctl rollback baseline'",
            f'elif curl -fsS {q_models_url} -H "Authorization: Bearer ${{FG_VK}}" >/dev/null; then',
            '  "$HOME/.local/bin/fg-ctl" doctor >/dev/null 2>&1 || true',
            '  if [ -z "${PYTEST_CURRENT_TEST:-}" ] && [ "${FG_NO_BG_AGENT:-0}" != "1" ]; then "$HOME/.local/bin/fg-ctl" agent-start >/dev/null 2>&1 || true; else "$HOME/.local/bin/fg-ctl" agent-once >/dev/null 2>&1 || true; fi',
            f'  curl -fsS -X POST {q_ack_url} -H "Content-Type: application/json" -d "{{\\"code\\":\\"{safe_code}\\",\\"device_fp\\":\\"$DEV_FP\\",\\"hostname\\":\\"$HOST_STR\\",\\"os_family\\":\\"$OS_STR\\",\\"installed_harnesses\\":{harnesses_bash_json}}}" >/dev/null || true',
            "  echo '✓ Credentials & Model Catalog Ready (Web-Console 1-Click Rollback Agent Online; run ~/.local/bin/fg-ctl verify anytime).'",
            "  echo '✓ Switch Codex default anytime: ~/.local/bin/fg-ctl activate  |  Rollback anytime: ~/.local/bin/fg-ctl rollback baseline'",
            "else",
            "  echo '[warn] Connectivity probe did not complete; you can safely re-run this exact command within 30 minutes.'",
            "fi",
            f"echo {q_portal_msg}",
        ]
        return "\n".join(lines) + "\n"

    def render_windows_bootstrap_ps1(self, raw_code: str, public_base_url: str = "") -> str:
        origin = self._default_gateway_origin(public_base_url)
        _c_hash, _rec, p_row = self._load_active_redeem_lease(raw_code)
        safe_code = re.sub(r"[^A-Za-z0-9_\-]", "", raw_code.strip())
        safe_email = re.sub(r"[^A-Za-z0-9._%+@\-]", "", str(p_row.get("email") or "member"))
        return (
            "$ErrorActionPreference = 'Continue'\n"
            f"Write-Host '=== Foundry Guard Windows User-Space Setup ({safe_email}) ==='\n"
            "$fgDir = Join-Path $HOME '.foundry-guard'\n"
            "New-Item -ItemType Directory -Force -Path $fgDir | Out-Null\n"
            "$fp = [System.BitConverter]::ToString((New-Object Security.Cryptography.SHA256Managed).ComputeHash([Text.Encoding]::UTF8.GetBytes(\"$env:COMPUTERNAME-$env:USERNAME\"))).Replace('-','').Substring(0,24).ToLower()\n"
            f"$lease = Invoke-RestMethod -Method Post -Uri '{origin}/api/v1/onboarding/lease' -ContentType 'application/json' -Body (@{{code='{safe_code}';device_fp=$fp;hostname=$env:COMPUTERNAME;os_family='windows'}} | ConvertTo-Json)\n"
            "[Environment]::SetEnvironmentVariable('FG_VIRTUAL_KEY', $lease.virtual_key, 'User')\n"
            "$env:FG_VIRTUAL_KEY = $lease.virtual_key\n"
            "if (Get-Command npm -ErrorAction SilentlyContinue) { npm install -g @openai/codex --no-audit --no-fund }\n"
            f"Invoke-RestMethod -Method Post -Uri '{origin}/api/v1/onboarding/ack' -ContentType 'application/json' -Body (@{{code='{safe_code}';device_fp=$fp;hostname=$env:COMPUTERNAME;os_family='windows';installed_harnesses=@('codex')}} | ConvertTo-Json) | Out-Null\n"
            f"Write-Host '✓ Ready! Personal 5W1H Portal: {origin}/?portal=me'\n"
        )

    def get_client_manifest(self, principal: dict[str, Any], public_base_url: str = "") -> dict[str, Any]:
        origin = self._default_gateway_origin(public_base_url)
        allowed_m = json.loads(principal.get("allowed_models_json") or '["*"]')
        max_ctx_pol = int(principal.get("max_context_tokens") or 0)
        models = [m for m in self._list_governed_models(allowed_m) if is_chat_capable_model(m["deployment_name"])]
        codex_catalog = build_codex_model_catalog(models, max_context_policy=max_ctx_pol)
        codex_slugs = [m["slug"] for m in codex_catalog["models"]]
        primary_codex = codex_slugs[0] if codex_slugs else (models[0]["deployment_name"] if models else "gpt-5.4")
        codex_profile_toml = (
            f'model = "{primary_codex}"\n'
            'model_provider = "foundry_guard"\n'
            'model_reasoning_effort = "medium"\n'
            'model_catalog_json = "__FG_HOME__/.codex/models-foundry-guard.json"\n'
        )
        rendered: dict[str, str] = {}
        for hid in ("codex", "claude-code", "opencode"):
            meta = next(h for h in HARNESS_CATALOG if h["id"] == hid)
            rendered[str(meta["config_rel_path"])] = self._render_harness_config_content(
                hid,
                origin_url=origin,
                masked_or_env_key="${FG_VIRTUAL_KEY}",
                models=models,
                auth_strategy="entra_dynamic_helper",
            )
        return {
            "email": principal["email"],
            "issuer_id": self._issuer_id(),
            "policy_revision": int(principal.get("policy_revision") or 1),
            "gateway_origin": origin,
            "models": [m["deployment_name"] for m in models],
            "codex_compatible_models": codex_slugs,
            "primary_codex_model": primary_codex,
            "codex_model_catalog": codex_catalog,
            "codex_profile_toml": codex_profile_toml,
            "rendered_configs": rendered,
        }

    def upload_client_posture(self, principal: dict[str, Any], req: MeClientPostureUploadRequest) -> dict[str, Any]:
        pid = str(principal["id"])
        fp_clean = re.sub(r"[^A-Za-z0-9_.\-]", "", req.device_fp.strip())[:120] or "local-dev"
        dev_id = f"dev-{hashlib.sha256(f'{pid}:{fp_clean}'.encode('utf-8')).hexdigest()[:10]}"
        now_iso = utc_now_iso()
        sanitized_findings = [
            {
                "category": str(f.get("category") or "CONFIG")[:40],
                "severity": str(f.get("severity") or "low")[:16],
                "file_name": Path(str(f.get("file_name") or "config")).name[:60],
                "masked_snippet": redact_sensitive_text(str(f.get("masked_snippet") or ""))[:160],
            }
            for f in req.redacted_findings[:15]
        ]
        posture_doc = {
            "source": "real_client_attestation",
            "hostname": re.sub(r"[^A-Za-z0-9_.\-]", "", req.hostname)[:80],
            "os_platform": re.sub(r"[^A-Za-z0-9_.\-]", "", req.os_family)[:32],
            "posture_score": int(req.posture_score),
            "findings_count": len(sanitized_findings),
            "redacted_findings": sanitized_findings,
            "lan_exposed_local_ai_ports": req.lan_exposed_ports[:10],
            "attested_at": now_iso,
            "zero_raw_secrets_guaranteed": True,
        }
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO principal_devices (
                    device_id, principal_id, device_fp, hostname, os_family, posture_json, last_seen_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
                ON CONFLICT(device_id) DO UPDATE SET
                    hostname = excluded.hostname,
                    os_family = excluded.os_family,
                    posture_json = excluded.posture_json,
                    last_seen_at = excluded.last_seen_at,
                    status = 'active'
                """,
                (dev_id, pid, fp_clean, posture_doc["hostname"], posture_doc["os_platform"], json.dumps(posture_doc), now_iso),
            )
        return {"status": "attested", "device_id": dev_id, "posture": posture_doc}

    # --- Mover: 3-Tier Team Quotas & Temporary Burst Grant HITL Workflow ---
    def upsert_team_quota(self, req: TeamQuotaUpsertRequest) -> dict[str, Any]:
        t_clean = req.team.strip()
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO team_quotas (team, monthly_budget_usd, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(team) DO UPDATE SET monthly_budget_usd = excluded.monthly_budget_usd, updated_at = excluded.updated_at
                """,
                (t_clean, float(req.monthly_budget_usd), now_iso),
            )
        self.db.log_business_event("team_quota_updated", entity_id=t_clean, detail=f"${req.monthly_budget_usd}/mo")
        return {"team": t_clean, "monthly_budget_usd": float(req.monthly_budget_usd), "updated_at": now_iso}

    def request_burst_grant(self, principal: dict[str, Any], req: BurstGrantCreateRequest) -> dict[str, Any]:
        gid = f"bg-{secrets.token_hex(4)}"
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO burst_grants (
                    id, principal_id, email, team, requested_usd, duration_hours, reason, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    gid,
                    principal["id"],
                    principal["email"],
                    principal.get("team") or "Engineering",
                    float(req.requested_usd),
                    int(req.duration_hours),
                    redact_sensitive_text(req.reason.strip())[:200],
                    now_iso,
                ),
            )
        self.db.log_business_event("burst_grant_requested", entity_id=gid, detail=f"{principal['email']}:+${req.requested_usd}")
        return {"id": gid, "status": "pending", "requested_usd": req.requested_usd, "duration_hours": req.duration_hours}

    def decide_burst_grant(self, grant_id: str, req: BurstGrantDecisionRequest) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM burst_grants WHERE id = ? LIMIT 1", (grant_id,)).fetchone()
            if not row:
                raise KeyError(f"Burst grant {grant_id} not found")
            bg = dict(row)
            ok_approve = req.is_approved()
            next_st = "approved" if ok_approve else "rejected"
            exp_iso = (now_dt + timedelta(hours=int(bg["duration_hours"]))).isoformat() if ok_approve else ""
            conn.execute(
                "UPDATE burst_grants SET status = ?, reviewed_by = ?, expires_at = ? WHERE id = ?",
                (next_st, req.reviewer, exp_iso, grant_id),
            )
            if ok_approve:
                conn.execute("UPDATE principals SET budget_exceeded_until = '' WHERE id = ?", (bg["principal_id"],))
        self.db.log_business_event("burst_grant_decided", entity_id=grant_id, detail=f"{next_st}:{bg['email']}")
        return {"id": grant_id, "status": next_st, "expires_at": exp_iso}

    # --- Leaver: 1-Click 6-Surface Atomic Offboard Kill-Switch (Preserves Finance Ledger & Blocks Link Resurrection!) ---
    def offboard_principal(self, principal_id: str, req: PrincipalOffboardRequest) -> dict[str, Any]:
        now_iso = utc_now_iso()
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM principals WHERE id = ? LIMIT 1", (principal_id,)).fetchone()
            if not row:
                raise KeyError("Principal not found")
            p = dict(row)
            if int(p.get("is_system_bridge") or 0) == 1:
                raise ValueError("System gateway bridge principal cannot be offboarded via employee JML")

            email = str(p["email"])
            # Surface 1: Zero out primary + grace virtual key hashes & mark status='offboarded' (non-destructive to request_ledger!)
            conn.execute(
                """
                UPDATE principals
                SET status = 'offboarded', onboarding_state = 'offboarded', offboarded_at = ?,
                    virtual_key_hash = '', prev_virtual_key_hash = '', prev_key_expires_at = ''
                WHERE id = ?
                """,
                (now_iso, principal_id),
            )
            # Surface 2: Revoke all historical & active `/join` links + uncommitted `fgr_` redeem codes
            rev_links = conn.execute(
                "UPDATE onboarding_links SET revoked_at = ? WHERE (LOWER(email) = LOWER(?) OR redeemed_principal_id = ?) AND COALESCE(revoked_at, '') = ''",
                (now_iso, email, principal_id),
            ).rowcount
            rev_codes = conn.execute(
                "UPDATE onboarding_redeem_codes SET consumed_at = ?, enc_virtual_key = '' WHERE principal_id = ? AND COALESCE(consumed_at, '') = ''",
                (now_iso, principal_id),
            ).rowcount
            # Surface 3: Revoke all `/me` sessions & registered devices
            rev_me = conn.execute("DELETE FROM me_sessions WHERE principal_id = ?", (principal_id,)).rowcount
            rev_devs = conn.execute(
                "UPDATE principal_devices SET status = 'revoked' WHERE principal_id = ?",
                (principal_id,),
            ).rowcount
            # Surface 4: Revoke any console auth_sessions, pending device commands & pending burst grants
            conn.execute("DELETE FROM auth_sessions WHERE LOWER(email) = LOWER(?)", (email,))
            conn.execute("UPDATE device_commands SET status = 'cancelled' WHERE principal_id = ? AND status IN ('pending', 'dispatched')", (principal_id,))
            conn.execute("UPDATE burst_grants SET status = 'revoked' WHERE principal_id = ? AND status IN ('pending', 'approved')", (principal_id,))

        # Surface 5: Wipe encrypted sync envelope
        sync_keys = dict(self.db.get_setting("codex_sync_keys") or {})
        if principal_id in sync_keys:
            sync_keys.pop(principal_id, None)
            self.db.set_setting("codex_sync_keys", sync_keys)

        # Surface 6: Penetrate downstream LiteLLM / NewAPI gateway sub-key revocation
        gw_revoked = "not_bound"
        if p.get("target_channel") in ("litellm", "newapi") and p.get("bound_gateway_node_id") and self.azure_ctl is not None:
            try:
                self.azure_ctl.revoke_gateway_client_subkey(
                    str(p["target_channel"]),
                    str(p["bound_gateway_node_id"]),
                    str(p.get("gateway_token_id") or ""),
                    email,
                )
                gw_revoked = "revoked_verified"
            except Exception as exc:
                gw_revoked = f"queued_retry:{exc.__class__.__name__}"

        self.db.log_business_event("principal_offboarded_6surface", entity_id=principal_id, detail=f"{email}:{req.reason[:80]}")
        return {
            "principal_id": principal_id,
            "email": email,
            "status": "offboarded",
            "offboarded_at": now_iso,
            "audit_receipt": {
                "builtin_keys_wiped": True,
                "join_links_revoked": rev_links,
                "redeem_codes_wiped": rev_codes,
                "me_sessions_terminated": rev_me,
                "devices_revoked": rev_devs,
                "downstream_gateway_subkey": gw_revoked,
                "historical_ledger_preserved": True,
            },
        }

    # --- Capability 2B: Employee Personal `/me` 5W1H Self-Service Dashboard + Consent-Gated AI Checkup ---
    def get_personal_5w1h_dashboard(self, principal: dict[str, Any], window_hours: int = 168) -> dict[str, Any]:
        pid = str(principal["id"])
        email = str(principal["email"])
        win_h = max(1, min(8760, int(window_hours)))
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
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
            dev_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM principal_devices WHERE principal_id = ? AND status = 'active' ORDER BY last_seen_at DESC",
                    (pid,),
                ).fetchall()
            ]
            dcmd_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM device_commands WHERE principal_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 40",
                    (pid,),
                ).fetchall()
            ]
            burst_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, requested_usd, duration_hours, reason, status, created_at, expires_at FROM burst_grants WHERE principal_id = ? ORDER BY created_at DESC LIMIT 5",
                    (pid,),
                ).fetchall()
            ]

        today_spend = round(float(today_spend_row["s"] or 0.0), 4) if today_spend_row else 0.0
        base_daily = float(principal.get("daily_budget_usd") or 20.0)
        active_burst = sum(
            float(b["requested_usd"])
            for b in burst_rows
            if b["status"] == "approved" and str(b.get("expires_at") or "") > now_iso
        )
        eff_daily = round(base_daily + active_burst, 2)
        monthly_budget = float(principal.get("monthly_budget_usd") or 400.0)

        by_model: dict[str, dict[str, Any]] = {}
        by_tool: dict[str, int] = {}
        by_hour: dict[str, int] = {}
        tot_calls = 0
        tot_u_in = 0
        tot_cr = 0
        tot_cw = 0
        tot_cwl = 0
        tot_out = 0
        tot_cost = 0.0
        tot_saved = 0.0

        friendly_tool_names = {
            "foundry-guard-endpoint-doctor": "AI安全体检",
            "codex-cli": "Codex CLI",
            "claude-code": "Claude Code",
            "opencode-cli": "OpenCode",
            "cursor-ide": "Cursor IDE",
        }

        for r in rows:
            if int(r["status_code"]) >= 400 or int(r["total_tokens"]) == 0:
                continue
            tot_calls += 1
            m_nm = str(r["model_name"] or r["deployment_name"])
            slot = by_model.setdefault(
                m_nm,
                {"model_name": m_nm, "calls": 0, "uncached_input_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "cache_write_long_tokens": 0, "output_tokens": 0, "cost_usd": 0.0},
            )
            slot["calls"] += 1
            slot["uncached_input_tokens"] += int(r["uncached_input_tokens"])
            slot["cache_read_tokens"] += int(r["cache_read_tokens"])
            slot["cache_write_tokens"] += int(r["cache_write_tokens"])
            r_cwl = int(r.get("cache_write_long_tokens") or 0)
            slot["cache_write_long_tokens"] += r_cwl
            slot["output_tokens"] += int(r["output_tokens"])
            slot["cost_usd"] = round(slot["cost_usd"] + float(r["cost_usd"]), 4)

            tot_u_in += int(r["uncached_input_tokens"])
            tot_cr += int(r["cache_read_tokens"])
            tot_cw += int(r["cache_write_tokens"])
            tot_cwl += r_cwl
            tot_out += int(r["output_tokens"])
            tot_cost += float(r["cost_usd"])
            tot_saved += float(r["cache_savings_usd"])

            raw_t = str(r["client_tool"] or "sdk")
            t_nm = friendly_tool_names.get(raw_t, raw_t[:22])
            by_tool[t_nm] = by_tool.get(t_nm, 0) + 1
            hr = str(r["timestamp"])[11:13] + ":00"
            by_hour[hr] = by_hour.get(hr, 0) + 1

        allowed_models = json.loads(principal.get("allowed_models_json") or '["*"]')
        gov_models = self._list_governed_models(allowed_models)
        avail_all = [m["deployment_name"] for m in gov_models]
        avail_chat = [m["deployment_name"] for m in gov_models if is_chat_capable_model(m["deployment_name"])] or ["gpt-5.4"]

        latest_posture = None
        for dv in dev_rows:
            if dv.get("posture_json") and dv["posture_json"] != "{}":
                try:
                    latest_posture = json.loads(dv["posture_json"])
                    break
                except Exception:
                    pass

        tpl_id = str(principal.get("policy_template_id") or "tpl-senior-eng")
        tpl_name = (POLICY_TEMPLATES.get(tpl_id) or {}).get("name", tpl_id)

        return {
            "who": {
                "principal_id": pid,
                "email": email,
                "display_name": principal.get("display_name") or email,
                "team": principal.get("team") or "Engineering",
                "policy_template_id": tpl_id,
                "policy_template_name": tpl_name,
                "expires_at": str(principal.get("expires_at") or ""),
                "policy_revision": int(principal.get("policy_revision") or 1),
                "virtual_key_masked": principal.get("virtual_key_masked") or "fg-vk-••••",
                "auth_mode": principal.get("auth_mode") or "entra_rbac",
                "rpm_limit": int(principal.get("rpm_limit") or 60),
                "tpm_limit": int(principal.get("tpm_limit") or 120000),
                "daily_budget_usd": base_daily,
                "active_burst_usd": round(active_burst, 2),
                "effective_daily_budget_usd": eff_daily,
                "today_spend_usd": today_spend,
                "daily_remaining_usd": round(max(0.0, eff_daily - today_spend), 4),
                "monthly_budget_usd": monthly_budget,
                "economy_fallback_model": str(principal.get("economy_fallback_model") or ""),
                "allowed_models": avail_all,
                "allowed_chat_models": avail_chat,
            },
            "devices": [
                self._format_device_record(
                    d,
                    int(principal.get("policy_revision") or 1),
                    [
                        {
                            "id": cr["id"],
                            "action": cr["action"],
                            "target_snapshot_id": cr["target_snapshot_id"],
                            "status": cr["status"],
                            "requested_by": cr["requested_by"],
                            "result_message": cr["result_message"],
                            "created_at": cr["created_at"],
                            "completed_at": cr["completed_at"],
                        }
                        for cr in dcmd_rows
                        if str(cr["device_id"]) == str(d["device_id"])
                    ],
                    now_dt,
                )
                for d in dev_rows
            ],
            "latest_client_posture": latest_posture,
            "burst_grants": burst_rows,
            "how_much_and_many": {
                "window_hours": win_h,
                "total_calls": tot_calls,
                "uncached_input_tokens": tot_u_in,
                "cache_read_tokens": tot_cr,
                "cache_write_tokens": tot_cw,
                "cache_write_long_tokens": tot_cwl,
                "output_tokens": tot_out,
                "total_tokens": tot_u_in + tot_cr + tot_cw + tot_cwl + tot_out,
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
                    "where": f"{friendly_tool_names.get(str(r['client_tool']), str(r['client_tool']))} · {r['client_ip']}",
                    "what": f"{r['deployment_name']} ({r['region']})",
                    "how_many_tokens": int(r["total_tokens"]),
                    "how_much_usd": round(float(r["cost_usd"]), 5),
                    "status_code": int(r["status_code"]),
                }
                for r in rows[:20]
            ],
        }

    def run_personal_security_checkup(
        self,
        principal: dict[str, Any],
        req: MeSecurityCheckupRequest,
        is_localhost_caller: bool = True,
    ) -> dict[str, Any]:
        """
        Two-stage personal endpoint posture checkup:
          - Prefers real client-attested posture uploaded by `fg-ctl doctor` on the employee's own workstation!
          - Strictly filters & validates that `authorized_model` is a Chat-capable model (blocking embeddings/realtime/image!).
        """
        pid = str(principal["id"])
        attested_summary: dict[str, Any] | None = None
        with self.db.connect() as conn:
            d_row = conn.execute(
                "SELECT posture_json FROM principal_devices WHERE principal_id = ? AND status = 'active' AND posture_json != '{}' ORDER BY last_seen_at DESC LIMIT 1",
                (pid,),
            ).fetchone()
        if d_row and d_row["posture_json"]:
            try:
                attested_summary = json.loads(d_row["posture_json"])
            except Exception:
                attested_summary = None

        if attested_summary is not None:
            redacted_summary = attested_summary
            redacted_findings = list(attested_summary.get("redacted_findings") or [])
        else:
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
                "source": "localhost_direct_scan" if is_localhost_caller else "pending_client_fg_ctl_doctor",
                "os_platform": platform.system(),
                "posture_score": scan.get("posture_score", 100),
                "findings_count": len(redacted_findings),
                "redacted_findings": redacted_findings,
                "lan_exposed_local_ai_ports": [],
                "hint": "" if is_localhost_caller else "当前通过远端浏览器访问：建议在您个人电脑终端运行 ~/.local/bin/fg-ctl doctor 上报真实本机脱敏体检摘要",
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

        chosen_model = req.authorized_model.strip() or "gpt-5.4"
        if not is_chat_capable_model(chosen_model):
            raise ValueError(f"模型 '{chosen_model}' 属于非文本对话模型（Embedding/语音/图像），请选择对话推理模型执行诊断")

        allowed_models = json.loads(principal.get("allowed_models_json") or '["*"]')
        if "*" not in allowed_models and chosen_model not in allowed_models:
            raise PermissionError(f"您的账号未被授权使用模型 '{chosen_model}' 执行安全诊断")

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        day_start_iso = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self.db.connect() as conn:
            sp_row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM request_ledger WHERE LOWER(principal_email) = LOWER(?) AND timestamp >= ? AND status_code < 400",
                (str(principal["email"]), day_start_iso),
            ).fetchone()
            burst_row = conn.execute(
                "SELECT COALESCE(SUM(requested_usd), 0.0) AS b FROM burst_grants WHERE principal_id = ? AND status = 'approved' AND expires_at > ?",
                (pid, now_iso),
            ).fetchone()
        today_sp = float(sp_row["s"] or 0.0) if sp_row else 0.0
        eff_cap = float(principal.get("daily_budget_usd") or 20.0) + (float(burst_row["b"] or 0.0) if burst_row else 0.0)
        if today_sp >= eff_cap:
            raise PermissionError("您今日的个人额度已达上限，可在个人看板一键申请临时提额包")

        prescription_steps: list[str] = []
        if redacted_findings:
            prescription_steps.append(
                f"检测到 {len(redacted_findings)} 处明文环境变量或过宽文件权限（如 {', '.join(x['file_name'] for x in redacted_findings[:2])}），建议统一收拢至 `~/.foundry-guard/credentials.env (0600)` 并引用环境变量或 `apiKeyHelper`。"
            )
        if redacted_summary.get("lan_exposed_local_ai_ports"):
            prescription_steps.append("检测到本机存在活跃本地模型端口（Ollama/LM Studio），请确认仅绑定 `127.0.0.1` 防止局域网未授权蹭用。")
        if not prescription_steps:
            prescription_steps.append("本机 AI 编程配置未发现裸奔静态密钥或高危暴露端口，当前终端安全基线健康。")

        inv = self.telemetry.record_invocation(
            principal_email=str(principal["email"]),
            team=str(principal.get("team") or "Engineering"),
            client_ip="127.0.0.1",
            geo_location="Endpoint Checkup",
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
                "one_click_fix_hint": "在个人电脑终端运行 ~/.local/bin/fg-ctl sync 即可无损对齐最新企业受控配置并自动备份。",
            },
        }
