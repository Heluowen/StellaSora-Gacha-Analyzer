"""Windows 便携包与标准安装程序 Setup.exe 一键构建脚本（PyInstaller + Inno Setup 6 + SHA256SUMS）。

用法：
    .\.venv\Scripts\python.exe scripts/build_exe.py
    .\.venv\Scripts\python.exe scripts/build_exe.py --require-installer
    .\.venv\Scripts\python.exe scripts/build_exe.py --onefile
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

from PyInstaller.__main__ import run as pyinstaller_run

from stella_gacha import __version__

ROOT_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT_DIR / "dist"
BUILD_DIR = ROOT_DIR / "build"
INSTALLER_ISS = ROOT_DIR / "scripts" / "installer.iss"
APP_NAME = "StellaSora-Gacha-Analyzer"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _generate_app_ico(target_ico: Path) -> Path:
    """复用内置星辉图标逻辑生成 Windows .ico 资源（兜底）。"""
    from PIL import Image, ImageDraw

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        (8, 8, size - 9, size - 9),
        radius=56,
        fill=(38, 28, 96, 255),
        outline=(246, 200, 95, 235),
        width=8,
    )
    mid = size // 2
    outer = 84
    inner = 24
    star = [
        (mid, mid - outer),
        (mid + inner, mid - inner),
        (mid + outer, mid),
        (mid + inner, mid + inner),
        (mid, mid + outer),
        (mid - inner, mid + inner),
        (mid - outer, mid),
        (mid - inner, mid - inner),
    ]
    draw.polygon(star, fill=(246, 200, 95, 255))
    target_ico.parent.mkdir(parents=True, exist_ok=True)
    img.save(target_ico, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (32, 32), (16, 16)])
    return target_ico


def _zip_directory(source_dir: Path, zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(source_dir.rglob("*")):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.relative_to(source_dir.parent))
    return zip_path


def _find_iscc() -> Path | None:
    """定位本机或 CI 环境中安装的 Inno Setup 6 命令行编译器 ISCC.exe。"""
    on_path = shutil.which("ISCC") or shutil.which("iscc")
    if on_path:
        return Path(on_path)

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app_data) / "Programs" / "Inno Setup 6" / "ISCC.exe" if local_app_data else None,
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ]
    for cand in candidates:
        if cand is not None and cand.is_file():
            return cand
    return None


def _build_inno_installer() -> Path | None:
    iscc = _find_iscc()
    if iscc is None:
        return None
    if not INSTALLER_ISS.is_file():
        raise FileNotFoundError(f"缺少 Inno Setup 脚本：{INSTALLER_ISS}")

    cmd = [
        str(iscc),
        f"/DMyAppVersion={__version__}",
        str(INSTALLER_ISS),
    ]
    completed = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False)
    if completed.returncode != 0:
        raise RuntimeError(f"Inno Setup 安装包编译失败 (exit={completed.returncode})")

    expected = DIST_DIR / f"{APP_NAME}-v{__version__}-Setup.exe"
    if not expected.is_file():
        raise FileNotFoundError(f"未找到生成的安装程序：{expected}")
    return expected


VCPP_RUNTIME_DLLS: tuple[str, ...] = (
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_codecvt_ids.dll",
    "concrt140.dll",
)


def _configure_utf8_stdio() -> None:
    """在英文 Windows CI（cp1252）下强制启用 UTF-8 控制台输出，避免中文日志报错。"""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


@contextlib.contextmanager
def _sanitized_pyinstaller_path() -> Iterator[None]:
    """构建期隔离 PATH，防止本机 Anaconda / 外部 Qt / 旧 SDK 目录向 _internal 注入冲突 DLL。"""
    old_path = os.environ.get("PATH", "")
    win_dir = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    clean_entries = [
        Path(sys.executable).resolve().parent,
        Path(sys.base_prefix).resolve(),
        Path(sys.base_prefix).resolve() / "DLLs",
        win_dir / "System32",
        win_dir,
        win_dir / "System32" / "Wbem",
    ]
    clean_path = os.pathsep.join(str(p) for p in clean_entries if p.is_dir())
    os.environ["PATH"] = clean_path
    try:
        yield
    finally:
        os.environ["PATH"] = old_path


def _sanitize_and_unify_bundle_dlls(bundle_dir: Path) -> None:
    """清理误打包的系统 UCRT 桩文件并统一 _internal 内唯一一套自洽的 PySide6 VC++ 运行库。"""
    internal_dir = bundle_dir / "_internal"
    if not internal_dir.is_dir():
        return

    # 1. 删除全部 Windows 10/11 系统自带 UCRT / API-Set 桩（混装异版本会引发 QtCore 找不到指定程序）
    removed_ucrt = 0
    for dll in list(internal_dir.rglob("*.dll")):
        low = dll.name.lower()
        if low == "ucrtbase.dll" or low.startswith("api-ms-win-"):
            dll.unlink(missing_ok=True)
            removed_ucrt += 1

    # 2. 用 PySide6 官方 wheel 内建的统一版 VC++ 运行库覆盖 _internal 根目录，并删除子目录冲突副本
    pyside_spec = importlib.util.find_spec("PySide6")
    if pyside_spec is None or pyside_spec.origin is None:
        raise RuntimeError("构建环境缺少 PySide6，无法提取统一 VC++ 运行库")
    pyside_pkg = Path(pyside_spec.origin).resolve().parent

    unified: list[str] = []
    for dll_name in VCPP_RUNTIME_DLLS:
        src = pyside_pkg / dll_name
        if not src.is_file():
            # 大小写不敏感查找
            matched = next(
                (p for p in pyside_pkg.iterdir() if p.is_file() and p.name.lower() == dll_name),
                None,
            )
            src = matched if matched is not None else src
        if src.is_file():
            # 先删去大小写不同名的旧文件，避免 Windows 同目录残留
            for existing in list(internal_dir.iterdir()):
                if existing.is_file() and existing.name.lower() == dll_name:
                    existing.unlink(missing_ok=True)
            shutil.copy2(src, internal_dir / dll_name)
            unified.append(dll_name)

    removed_dups = 0
    vc_lower = set(VCPP_RUNTIME_DLLS)
    for sub_name in ("PySide6", "shiboken6"):
        sub_dir = internal_dir / sub_name
        if not sub_dir.is_dir():
            continue
        for dll in list(sub_dir.iterdir()):
            if dll.is_file() and dll.name.lower() in vc_lower:
                dll.unlink(missing_ok=True)
                removed_dups += 1

    # 3. 强门禁校验：确认零 UCRT/API-Set 残留、核心 VC++ 齐备且无子目录冲突副本
    stray_ucrt = [
        p.name
        for p in internal_dir.rglob("*.dll")
        if p.name.lower() == "ucrtbase.dll" or p.name.lower().startswith("api-ms-win-")
    ]
    if stray_ucrt:
        raise RuntimeError(f"检测到残留系统 UCRT/API-Set DLL：{stray_ucrt[:5]}")

    required_core = (
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "msvcp140.dll",
        "msvcp140_1.dll",
        "msvcp140_2.dll",
    )
    missing_vc = [name for name in required_core if not (internal_dir / name).is_file()]
    if missing_vc:
        raise RuntimeError(f"统一 VC++ 运行库缺失关键文件：{missing_vc}")

    print(
        f"DLL 净化完成：移除 UCRT/API-Set 桩 {removed_ucrt} 个、"
        f"清理 Qt 子目录冲突 VC++ 副本 {removed_dups} 个、"
        f"统一内置 VC++ 运行库 {len(unified)} 个。"
    )


def main() -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="构建《星塔旅人》抽卡分析仪 Windows 发行包与安装程序"
    )
    parser.add_argument(
        "--onefile",
        action="store_true",
        help="打包为单文件 EXE（默认 onedir 便携目录 + Setup.exe 安装程序）",
    )
    parser.add_argument(
        "--skip-installer",
        action="store_true",
        help="跳过 Inno Setup 安装程序编译，仅输出独立目录与便携 zip",
    )
    parser.add_argument(
        "--require-installer",
        action="store_true",
        help="强制要求生成 Setup.exe（若未检测到 Inno Setup 6 则报错退出）",
    )
    args = parser.parse_args()

    bundled_ico = ROOT_DIR / "assets" / "stella_gacha.ico"
    ico_path = bundled_ico if bundled_ico.exists() else _generate_app_ico(
        BUILD_DIR / "stella_gacha.ico"
    )

    pyi_args: list[str] = [
        str(ROOT_DIR / "src" / "stella_gacha" / "__main__.py"),
        "--name",
        APP_NAME,
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon",
        str(ico_path),
        "--add-data",
        f"{ROOT_DIR / 'configs'};configs",
        "--add-data",
        f"{ROOT_DIR / 'assets'};assets",
        "--collect-submodules",
        "qfluentwidgets",
        "--collect-data",
        "qfluentwidgets",
        "--hidden-import",
        "matplotlib.backends.backend_qtagg",
        "--hidden-import",
        "win32security",
        "--hidden-import",
        "win32api",
        "--hidden-import",
        "win32file",
        "--hidden-import",
        "win32gui",
        "--hidden-import",
        "win32ui",
        "--hidden-import",
        "ntsecuritycon",
        "--hidden-import",
        "pywintypes",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "mypy",
        "--exclude-module",
        "ruff",
        "--exclude-module",
        "IPython",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "pyi_work"),
        "--specpath",
        str(BUILD_DIR),
    ]
    if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        pyi_args.extend(
            [
                "--collect-submodules",
                "rapidocr_onnxruntime",
                "--collect-data",
                "rapidocr_onnxruntime",
                "--collect-binaries",
                "onnxruntime",
                "--collect-submodules",
                "onnxruntime",
                "--hidden-import",
                "cv2",
                "--hidden-import",
                "pyclipper",
                "--hidden-import",
                "shapely",
                "--hidden-import",
                "yaml",
            ]
        )
    if args.onefile:
        pyi_args.append("--onefile")

    with _sanitized_pyinstaller_path():
        pyinstaller_run(pyi_args)

    artifacts: list[Path] = []
    if args.onefile:
        exe_file = DIST_DIR / f"{APP_NAME}.exe"
        artifacts.append(exe_file)
    else:
        bundle_dir = DIST_DIR / APP_NAME
        _sanitize_and_unify_bundle_dlls(bundle_dir)
        for doc_name in ("LICENSE", "README.md"):
            src_doc = ROOT_DIR / doc_name
            if src_doc.exists():
                shutil.copy2(src_doc, bundle_dir / doc_name)

        zip_path = DIST_DIR / f"{APP_NAME}-v{__version__}-win64.zip"
        _zip_directory(bundle_dir, zip_path)
        artifacts.append(zip_path)

        if not args.skip_installer:
            setup_exe = _build_inno_installer()
            if setup_exe is not None:
                artifacts.append(setup_exe)
            elif args.require_installer:
                raise RuntimeError("未检测到 Inno Setup 6 (ISCC.exe)，无法生成安装程序 Setup.exe")
            else:
                print("提示：未检测到 Inno Setup 6 (ISCC.exe)，已跳过 Setup.exe 编译。")

    sums_path = DIST_DIR / "SHA256SUMS.txt"
    lines = [f"{_sha256_file(item)}  {item.name}" for item in artifacts if item.exists()]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"构建完成！产物与 SHA256 校验和已输出至：{DIST_DIR}")
    for line in lines:
        print("  ", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
