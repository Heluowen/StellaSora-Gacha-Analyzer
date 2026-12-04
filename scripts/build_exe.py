"""Windows 便携发布包一键构建脚本（PyInstaller + 自动生成 SHA256SUMS.txt 校验和）。

用法：
    .\.venv\Scripts\python.exe scripts/build_exe.py
    .\.venv\Scripts\python.exe scripts/build_exe.py --onefile
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import shutil
import zipfile
from pathlib import Path

from PyInstaller.__main__ import run as pyinstaller_run

from stella_gacha import __version__

ROOT_DIR = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT_DIR / "dist"
BUILD_DIR = ROOT_DIR / "build"
APP_NAME = "StellaSora-Gacha-Analyzer"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _generate_app_ico(target_ico: Path) -> Path:
    """复用内置星辉图标逻辑生成 Windows .ico 资源（无需外部图片资产）。"""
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


def main() -> int:
    parser = argparse.ArgumentParser(description="构建《星塔旅人》抽卡分析仪 Windows 发行包")
    parser.add_argument(
        "--onefile",
        action="store_true",
        help="打包为单文件 EXE（默认 onedir 便携目录，启动更快）",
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
                "--hidden-import",
                "onnxruntime",
            ]
        )
    if args.onefile:
        pyi_args.append("--onefile")

    pyinstaller_run(pyi_args)

    artifacts: list[Path] = []
    if args.onefile:
        exe_file = DIST_DIR / f"{APP_NAME}.exe"
        artifacts.append(exe_file)
    else:
        bundle_dir = DIST_DIR / APP_NAME
        # 复制 LICENSE 与 README 便于便携包合规分发
        for doc_name in ("LICENSE", "README.md"):
            src_doc = ROOT_DIR / doc_name
            if src_doc.exists():
                shutil.copy2(src_doc, bundle_dir / doc_name)
        zip_path = DIST_DIR / f"{APP_NAME}-v{__version__}-win64.zip"
        _zip_directory(bundle_dir, zip_path)
        artifacts.append(zip_path)

    sums_path = DIST_DIR / "SHA256SUMS.txt"
    lines = [f"{_sha256_file(item)}  {item.name}" for item in artifacts if item.exists()]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"构建完成！产物与 SHA256 校验和已输出至：{DIST_DIR}")
    for line in lines:
        print("  ", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
