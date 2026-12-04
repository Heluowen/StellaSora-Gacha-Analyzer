"""编译原生 Windows GUI 启动器 launch.exe（内嵌星辉 .ico 图标，零黑窗、零第三方依赖）。

用法：
    .\.venv\Scripts\python.exe scripts/build_launcher.py
"""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
LAUNCHER_CS = ROOT_DIR / "scripts" / "launcher" / "Launcher.cs"
ICON_PATH = ROOT_DIR / "assets" / "stella_gacha.ico"
OUTPUT_EXE = ROOT_DIR / "launch.exe"


def _find_csc() -> Path:
    candidates = [
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("未找到 Windows 内置 .NET Framework C# 编译器 (csc.exe)")


def build_launcher(output_path: Path = OUTPUT_EXE) -> Path:
    if sys.platform != "win32":
        raise RuntimeError("原生 Windows 启动器 launch.exe 仅支持在 Windows 平台编译")
    if not LAUNCHER_CS.is_file():
        raise FileNotFoundError(f"缺少启动器源码: {LAUNCHER_CS}")

    csc = _find_csc()
    cmd = [
        str(csc),
        "/nologo",
        "/target:winexe",
        "/platform:x64",
        "/optimize+",
        f"/out:{output_path}",
        "/reference:System.Windows.Forms.dll",
    ]
    if ICON_PATH.is_file():
        cmd.append(f"/win32icon:{ICON_PATH}")
    cmd.append(str(LAUNCHER_CS))

    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        detail = (completed.stdout + "\n" + completed.stderr).strip()
        raise RuntimeError(f"编译 launch.exe 失败 (exit={completed.returncode}):\n{detail}")
    return output_path


def _configure_utf8_stdio() -> None:
    """强制启用 UTF-8 控制台输出，避免英文 Windows 环境下 cp1252 编码异常。"""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    _configure_utf8_stdio()
    built = build_launcher()
    size_kb = built.stat().st_size / 1024.0
    print(f"启动器编译完成：{built} ({size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
