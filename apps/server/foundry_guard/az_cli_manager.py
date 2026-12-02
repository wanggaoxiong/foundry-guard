from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


class AzCliManager:
    """
    Optional One-Click Cross-Platform Azure CLI Installer & Device-Code Configurator.
    Supports:
      - macOS (Homebrew or isolated ~/.foundry-guard/az-venv)
      - Ubuntu / Debian (apt Microsoft repository or isolated venv)
      - CentOS / RHEL / Rocky (dnf / yum Microsoft RPM repository or isolated venv)
      - Windows (winget or MSI)
    Never forces `az` CLI on bare machines; runs only when explicitly chosen by user.
    """

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.venv_az = self.state_dir / "az-venv" / ("Scripts/az.cmd" if platform.system() == "Windows" else "bin/az")
        self._lock = threading.Lock()
        self._install_state: dict[str, Any] = {
            "status": "idle",
            "method": None,
            "logs": [],
            "started_at": None,
            "finished_at": None,
        }
        self._device_login_state: dict[str, Any] = {
            "status": "idle",
            "user_code": None,
            "verification_url": "https://microsoft.com/devicelogin",
            "message": "",
            "logs": [],
        }

    def resolve_az_binary(self) -> str | None:
        sys_az = shutil.which("az")
        if sys_az:
            return sys_az
        if self.venv_az.exists():
            return str(self.venv_az)
        return None

    def probe_environment(self) -> dict[str, Any]:
        sys_name = platform.system()
        distro = "unknown"
        if sys_name == "Darwin":
            distro = "macos"
        elif sys_name == "Linux":
            if Path("/etc/os-release").exists():
                raw = Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore").lower()
                if any(k in raw for k in ("centos", "rhel", "rocky", "almalinux", "fedora")):
                    distro = "centos_rhel"
                elif any(k in raw for k in ("ubuntu", "debian")):
                    distro = "ubuntu_debian"
                else:
                    distro = "linux_generic"
        elif sys_name == "Windows":
            distro = "windows"

        az_bin = self.resolve_az_binary()
        version_str = None
        if az_bin:
            try:
                proc = subprocess.run([az_bin, "version", "--output", "json"], capture_output=True, text=True, timeout=5, check=False)
                if proc.returncode == 0:
                    m = re.search(r'"azure-cli"\s*:\s*"([^"]+)"', proc.stdout)
                    version_str = m.group(1) if m else "installed"
            except Exception:
                version_str = "installed"

        recommended_method = "venv"
        if sys_name == "Darwin" and shutil.which("brew"):
            recommended_method = "brew"
        elif distro == "ubuntu_debian" and shutil.which("apt-get"):
            recommended_method = "apt"
        elif distro == "centos_rhel" and (shutil.which("dnf") or shutil.which("yum")):
            recommended_method = "dnf"
        elif sys_name == "Windows" and shutil.which("winget"):
            recommended_method = "winget"

        is_headless_linux = bool(
            sys_name == "Linux"
            and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY")
        )

        return {
            "os": sys_name.lower(),
            "distro": distro,
            "arch": platform.machine(),
            "is_headless_linux": is_headless_linux,
            "az_installed": bool(az_bin),
            "az_binary_path": az_bin,
            "az_version": version_str,
            "recommended_install_method": recommended_method,
            "install_job": self._install_state,
            "device_login": self._device_login_state,
        }

    def build_install_command(self, method: str) -> tuple[str, list[str]]:
        probe = self.probe_environment()
        eff = probe["recommended_install_method"] if method == "auto" else method
        venv_dir = self.state_dir / "az-venv"

        if eff == "brew":
            return eff, ["brew", "install", "azure-cli"]
        if eff == "apt":
            return eff, ["bash", "-lc", "curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash"]
        if eff == "dnf":
            pkg_mgr = "dnf" if shutil.which("dnf") else "yum"
            script = (
                "sudo rpm --import https://packages.microsoft.com/keys/microsoft.asc && "
                f"sudo {pkg_mgr} install -y https://packages.microsoft.com/config/rhel/9.0/packages-microsoft-prod.rpm && "
                f"sudo {pkg_mgr} install -y azure-cli"
            )
            return eff, ["bash", "-lc", script]
        if eff == "winget":
            return eff, ["winget", "install", "--exact", "--id", "Microsoft.AzureCLI", "--accept-source-agreements", "--accept-package-agreements"]

        # Universal zero-root fallback across macOS / CentOS / Ubuntu / Windows
        py = os.environ.get("PYTHON_EXECUTABLE") or shutil.which("python3") or "python3"
        pip_bin = venv_dir / ("Scripts/pip.exe" if platform.system() == "Windows" else "bin/pip")
        cmd = f'"{py}" -m venv "{venv_dir}" && "{pip_bin}" install --upgrade pip azure-cli'
        return "venv", ["bash", "-lc", cmd]

    def start_install(self, method: str = "auto", dry_run: bool = False) -> dict[str, Any]:
        existing = self.resolve_az_binary()
        eff_method, cmd = self.build_install_command(method)
        cmd_display = " ".join(cmd)

        if existing and not dry_run:
            return {
                "status": "already_installed",
                "az_binary_path": existing,
                "method": eff_method,
                "command": cmd_display,
                "message": f"Azure CLI 已存在于 {existing}，已自动跳过重复安装。",
            }

        if dry_run:
            return {
                "status": "dry_run_ready",
                "method": eff_method,
                "command": cmd_display,
                "message": f"已生成 {eff_method} 安装计划（Dry-Run 预演未执行改动）。",
            }

        with self._lock:
            if self._install_state["status"] == "running":
                return self._install_state
            self._install_state = {
                "status": "running",
                "method": eff_method,
                "command": cmd_display,
                "logs": [f"Starting Azure CLI installation via {eff_method}..."],
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "finished_at": None,
            }

        def _worker() -> None:
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                assert proc.stdout is not None
                for line in proc.stdout:
                    with self._lock:
                        self._install_state["logs"] = [*self._install_state["logs"][-40:], line.rstrip()]
                rc = proc.wait()
                with self._lock:
                    self._install_state["status"] = "succeeded" if rc == 0 else "failed"
                    self._install_state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            except Exception as exc:
                with self._lock:
                    self._install_state["status"] = "failed"
                    self._install_state["logs"].append(f"Error: {exc}")
                    self._install_state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        threading.Thread(target=_worker, daemon=True).start()
        return self._install_state

    def start_interactive_browser_login(self, tenant_id: str = "") -> dict[str, Any]:
        """
        Desktop/macOS/Windows Conditional-Access Compliant Browser Login (`az login` via PKCE/WAM).
        On headless Ubuntu/Linux VMs without X11/Wayland, immediately returns copy-paste SSH PKCE port-forward
        guidance + Managed Identity recommendation instead of hanging on xdg-open!
        """
        if platform.system() == "Linux" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            t_flag = f" --tenant {tenant_id.strip()}" if tenant_id.strip() else ""
            msg = (
                "检测到当前为无桌面 Ubuntu/Linux 服务器 (Headless VM)：推荐直接切换为「Azure VM 托管身份 (Managed Identity)」零密钥接入；"
                f"若受企业条件访问限制需浏览器登录，请在本机终端执行 `ssh -L 8400:127.0.0.1:8400 <user>@<vm-ip>` 并在 SSH 会话内运行 `az login{t_flag}`。"
            )
            with self._lock:
                self._device_login_state = {
                    "status": "headless_linux_ssh_pkce",
                    "user_code": None,
                    "verification_url": None,
                    "message": msg,
                    "logs": [msg],
                }
            return self._device_login_state

        az_bin = self.resolve_az_binary()
        if not az_bin:
            raise RuntimeError("本机尚未安装 Azure CLI，请先安装或使用 Azure VM 托管身份 / Service Principal 免 CLI 模式连接。")

        cmd = [az_bin, "login", "--output", "json"]
        if tenant_id.strip():
            cmd.extend(["--tenant", tenant_id.strip()])

        with self._lock:
            self._device_login_state = {
                "status": "browser_launching",
                "user_code": None,
                "verification_url": None,
                "message": "已唤起系统默认浏览器进行 Entra ID 交互授权（完全兼容微软及企业条件访问策略），请在弹出的浏览器窗口点击账号完成登录...",
                "logs": [],
            }

        def _browser_worker() -> None:
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                assert proc.stdout is not None
                out_lines: list[str] = []
                for line in proc.stdout:
                    clean = line.strip()
                    if clean:
                        out_lines.append(clean)
                rc = proc.wait(timeout=180)
                with self._lock:
                    self._device_login_state["logs"] = out_lines[-20:]
                    self._device_login_state["status"] = "authenticated" if rc == 0 else "failed"
                    self._device_login_state["message"] = (
                        "浏览器交互登录成功！已刷新本机 Azure CLI 会话。"
                        if rc == 0
                        else f"交互登录未完成：{' '.join(out_lines[-2:])[:200]}"
                    )
            except Exception as exc:
                with self._lock:
                    self._device_login_state["status"] = "failed"
                    self._device_login_state["message"] = str(exc)

        threading.Thread(target=_browser_worker, daemon=True).start()
        return self._device_login_state

    def start_device_code_login(self) -> dict[str, Any]:
        az_bin = self.resolve_az_binary()
        if not az_bin:
            raise RuntimeError("本机尚未安装 Azure CLI，请先点击一键安装或使用 Service Principal 连接。")

        with self._lock:
            self._device_login_state = {
                "status": "awaiting_user_code",
                "user_code": None,
                "verification_url": "https://microsoft.com/devicelogin",
                "message": "正在向 Microsoft Entra ID 申请设备授权码（仅适用于无浏览器的远端无头 Linux 服务器；注意：微软内部及严格受控租户的条件访问策略可能禁止设备码流，本机桌面端请改用「唤起本机浏览器登录」）...",
                "logs": [],
            }

        ready_evt = threading.Event()

        def _login_worker() -> None:
            try:
                proc = subprocess.Popen(
                    [az_bin, "login", "--use-device-code", "--output", "json"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    clean = line.strip()
                    if not clean:
                        continue
                    code_match = re.search(r"code\s+([A-Z0-9]{8,12})\s+to\s+authenticate", clean, re.IGNORECASE)
                    url_match = re.search(r"(https://[\w\./-]+devicelogin[\w\./-]*)", clean, re.IGNORECASE)
                    with self._lock:
                        self._device_login_state["logs"] = [*self._device_login_state["logs"][-20:], clean]
                        if code_match:
                            self._device_login_state["user_code"] = code_match.group(1)
                            self._device_login_state["message"] = clean
                            ready_evt.set()
                        if url_match:
                            self._device_login_state["verification_url"] = url_match.group(1)
                rc = proc.wait()
                with self._lock:
                    self._device_login_state["status"] = "authenticated" if rc == 0 else "failed"
                ready_evt.set()
            except Exception as exc:
                with self._lock:
                    self._device_login_state["status"] = "failed"
                    self._device_login_state["message"] = str(exc)
                ready_evt.set()

        threading.Thread(target=_login_worker, daemon=True).start()
        ready_evt.wait(timeout=4.5)
        return self._device_login_state
