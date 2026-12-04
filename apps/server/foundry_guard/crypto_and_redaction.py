from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import struct
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger("foundry_guard.crypto")

ENC_PREFIX = "enc:v1:"
_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+(@[A-Za-z0-9._-]+)?$")


def validate_ssh_target(ssh_host: str, ssh_key_path: str | None = None) -> tuple[str, str | None]:
    """Blocks SSH option injection (e.g. -oProxyCommand=...) and path abuse."""
    clean_host = (ssh_host or "").strip()
    if not clean_host or clean_host.startswith("-") or not _SSH_HOST_RE.match(clean_host):
        raise ValueError(f"非法 SSH 目标格式（已拦截潜在参数注入）：{clean_host}")
    clean_key: str | None = None
    if ssh_key_path and ssh_key_path.strip():
        kp = ssh_key_path.strip()
        if kp.startswith("-") or "\x00" in kp:
            raise ValueError("非法 SSH 私钥路径参数")
        clean_key = kp
    return clean_host, clean_key


def validate_safe_outbound_url(raw_url: str, label: str = "URL") -> str:
    """Blocks SSRF against cloud instance metadata (169.254.169.254 / link-local) and non-HTTP(S) schemes."""
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"{label} 仅允许 http:// 或 https:// 协议")
    host_low = parsed.hostname.lower()
    if host_low in ("metadata.google.internal", "100.100.100.200", "169.254.169.254"):
        raise ValueError(f"安全策略已拦截指向云主机元数据服务 (IMDS) 的 SSRF 地址：{host_low}")
    try:
        ip_obj = ipaddress.ip_address(host_low)
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise ValueError(f"安全策略已拦截链路本地/未指定网段地址：{host_low}")
    except ValueError as exc:
        if "安全策略已拦截" in str(exc):
            raise
    return clean

_REDACT_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.~+/]+=*", re.IGNORECASE), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(fg-vk-[A-Za-z0-9._\-]{4})[A-Za-z0-9._\-]{8,}"), r"\1••••[REDACTED]"),
    (re.compile(r"(sk-[A-Za-z0-9\-]{4})[A-Za-z0-9\-]{10,}"), r"\1••••[REDACTED]"),
    (
        re.compile(
            r"((?:AZURE_(?:OPENAI_)?API_KEY|FOUNDRY_API_KEY|OPENAI_API_KEY|CLIENT_SECRET|ADMIN_KEY|PASSCODE)\s*[=:]\s*['\"]?)([^'\"\s&]{8,})",
            re.IGNORECASE,
        ),
        r"\1[REDACTED_SECRET]",
    ),
    (re.compile(r"(https://[^\s'\"]*(?:webhook|IncomingWebhook)/[^\s'\"]{6})[^\s'\"]+", re.IGNORECASE), r"\1••••[REDACTED]"),
]


def redact_sensitive_text(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def mask_webhook_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        return ""
    if len(clean) <= 24:
        return "••••••••"
    return f"{clean[:22]}••••••••{clean[-4:]}"


class EnvelopeCipher:
    """
    Zero-external-dependency Authenticated Envelope Encryption (HKDF-SHA256 + SHA256-CTR + HMAC-SHA256 EtM).
    Protects sensitive credentials at rest in SQLite & Local Config Vault using a 0600 local master key
    (or FG_MASTER_KEY env var). Gracefully reads legacy plaintext values during live upgrades.
    """

    def __init__(self, key_dir: Path | None = None) -> None:
        env_key = os.environ.get("FG_MASTER_KEY", "").strip()
        if env_key:
            self._master = hashlib.sha256(env_key.encode("utf-8")).digest()
        elif key_dir is not None:
            key_dir.mkdir(parents=True, exist_ok=True)
            key_file = key_dir / ".master.key"
            if key_file.exists():
                raw_hex = key_file.read_text(encoding="utf-8").strip()
                self._master = hashlib.sha256(raw_hex.encode("utf-8")).digest()
            else:
                raw_hex = secrets.token_hex(32)
                key_file.write_text(raw_hex, encoding="utf-8")
                try:
                    os.chmod(key_file, 0o600)
                except OSError:
                    pass
                self._master = hashlib.sha256(raw_hex.encode("utf-8")).digest()
        else:
            # Ephemeral in-memory DB fallback
            self._master = hashlib.sha256(b"fg-in-memory-ephemeral-master-key").digest()

    def _derive_subkeys(self, nonce: bytes) -> tuple[bytes, bytes]:
        prk = hmac.new(self._master, nonce, hashlib.sha256).digest()
        enc_key = hmac.new(prk, b"fg-enc-key-v1", hashlib.sha256).digest()
        mac_key = hmac.new(prk, b"fg-mac-key-v1", hashlib.sha256).digest()
        return enc_key, mac_key

    @staticmethod
    def _xor_keystream(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
        out = bytearray(len(data))
        offset = 0
        counter = 0
        while offset < len(data):
            block = hmac.new(enc_key, nonce + struct.pack(">Q", counter), hashlib.sha256).digest()
            chunk_len = min(32, len(data) - offset)
            for i in range(chunk_len):
                out[offset + i] = data[offset + i] ^ block[i]
            offset += chunk_len
            counter += 1
        return bytes(out)

    def encrypt(self, plaintext: str) -> str:
        if not plaintext or plaintext.startswith(ENC_PREFIX):
            return plaintext
        raw = plaintext.encode("utf-8")
        nonce = secrets.token_bytes(16)
        enc_key, mac_key = self._derive_subkeys(nonce)
        ct = self._xor_keystream(raw, enc_key, nonce)
        mac = hmac.new(mac_key, b"v1" + nonce + ct, hashlib.sha256).digest()
        blob = base64.urlsafe_b64encode(nonce + ct + mac).decode("ascii")
        return f"{ENC_PREFIX}{blob}"

    def decrypt(self, stored: str) -> str:
        if not stored or not stored.startswith(ENC_PREFIX):
            return stored or ""
        try:
            payload = base64.urlsafe_b64decode(stored[len(ENC_PREFIX) :].encode("ascii"))
            if len(payload) < 48:
                return ""
            nonce = payload[:16]
            mac = payload[-32:]
            ct = payload[16:-32]
            enc_key, mac_key = self._derive_subkeys(nonce)
            expected_mac = hmac.new(mac_key, b"v1" + nonce + ct, hashlib.sha256).digest()
            if not hmac.compare_digest(mac, expected_mac):
                logger.warning("EnvelopeCipher HMAC verification failed (check if .master.key or FG_MASTER_KEY changed)")
                return ""
            pt = self._xor_keystream(ct, enc_key, nonce)
            return pt.decode("utf-8")
        except Exception as exc:
            logger.warning("EnvelopeCipher decrypt failed: %s", exc.__class__.__name__)
            return ""
