"""Prepare the optional Harness environment for an explicit AgentX deployment."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv


def installed_version(executable: Path) -> str | None:
    if not executable.is_file():
        return None
    try:
        result = subprocess.run([str(executable), "--version"], capture_output=True, text=True,
                                check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def setup_agentx(root: Path, configured: str | None = None) -> Path:
    manifest = root / "requirements-agentx.txt"
    # Read the expected version from the same pin pip installs.
    expected = next((line.removeprefix("agentx-harness==").strip()
                     for line in manifest.read_text(encoding="utf-8").splitlines()
                     if line.startswith("agentx-harness==")), None)
    if not expected:
        raise RuntimeError("请在 requirements-agentx.txt 中固定 agentx-harness 的版本。")
    if configured:
        resolved = shutil.which(configured)
        if not resolved or installed_version(Path(resolved)) != expected:
            raise RuntimeError(f"CLOUDBENCH_AGENTX_BIN 必须指向 AgentX Harness {expected}。")
        return Path(resolved).absolute()

    environment = root / ".venv-agentx"
    bin_dir = environment / ("Scripts" if os.name == "nt" else "bin")
    executable = bin_dir / ("agentx.exe" if os.name == "nt" else "agentx")
    if installed_version(executable) == expected:
        return executable
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    if not python.is_file():
        if not (3, 11) <= sys.version_info[:2] <= (3, 13):
            raise RuntimeError("请用 Python 3.11–3.13 创建 AgentX Harness 环境，或配置 CLOUDBENCH_AGENTX_BIN。")
        venv.EnvBuilder(with_pip=True).create(environment)
    uv = shutil.which("uv")
    install = [uv, "pip", "install", "--python", str(python)] if uv else [str(python), "-m", "pip", "install"]
    subprocess.run([*install, "-r", str(manifest)], check=True)
    if installed_version(executable) != expected:
        raise RuntimeError(f"AgentX Harness 启动检查失败：agentx --version 应返回 {expected}。")
    return executable
