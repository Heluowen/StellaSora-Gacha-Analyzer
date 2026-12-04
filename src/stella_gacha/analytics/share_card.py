"""高清星夜玻璃 Bento 风 PNG 抽卡战报渲染器（2x 超采样抗锯齿 + 本地 xtlr 游戏图标只读提取）。"""

from __future__ import annotations

import contextlib
import ctypes
import io
import math
import os
import re
import struct
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from stella_gacha.analytics.item_icons import ItemIconRegistry, get_default_item_icon_registry
from stella_gacha.analytics.luck_engine import LuckReport
from stella_gacha.analytics.stats import FiveStarPull
from stella_gacha.models.schema import Account, PoolType, Region
from stella_gacha.paths import get_app_paths, is_unc_or_device_path

FontType = ImageFont.FreeTypeFont | ImageFont.ImageFont

# -----------------------------------------------------------------------------
# 画布尺寸、主题色与安全上限常量
# -----------------------------------------------------------------------------
CANVAS_WIDTH = 1080
MARGIN_X = 40
CONTENT_WIDTH = CANVAS_WIDTH - MARGIN_X * 2  # 1000px
RENDER_SCALE = 2

MAX_LNK_BYTES = 64 * 1024
MAX_ICON_RESOURCE_BYTES = 4 * 1024 * 1024
MAX_ICON_DIMENSION = 1024

ALLOWED_GAME_EXE_NAMES: frozenset[str] = frozenset(
    {
        "xtlr.exe",
        "stellasora.exe",
        "stellasora_cn_gamelauncher.exe",
        "stellasora_gamelauncher.exe",
    }
)
PRIMARY_GAME_EXE_NAMES: tuple[str, ...] = ("xtlr.exe", "stellasora.exe")

COLOR_TEXT_PRIMARY = (244, 247, 255, 255)
COLOR_TEXT_SECONDARY = (164, 176, 212, 255)
COLOR_TEXT_MUTED = (108, 120, 158, 255)
COLOR_CARD_BG = (20, 26, 50, 224)
COLOR_CARD_BORDER = (138, 162, 238, 62)

REGION_LABELS: dict[Region, str] = {
    Region.CN: "国服",
    Region.GLOBAL: "国际服",
    Region.JP: "日服",
}

POOL_SHORT_TAGS: dict[PoolType, tuple[str, tuple[int, int, int]]] = {
    PoolType.LIMITED_TREKKER: ("旅人限定", (167, 139, 250)),
    PoolType.LIMITED_DISC: ("秘纹限定", (244, 114, 182)),
    PoolType.STANDARD_TREKKER: ("常驻旅人", (96, 165, 250)),
    PoolType.STANDARD_DISC: ("常驻秘纹", (56, 189, 248)),
    PoolType.BEGINNER: ("新手池", (52, 211, 153)),
}

_LNK_ASCII_EXE_RE = re.compile(r"[A-Za-z]:\\[^:\x00-\x1f\"<>|*?\r\n]{3,240}\.exe", re.I)
_LNK_UTF16_EXE_RE = re.compile(
    rb"[A-Za-z]\x00:\x00\\\x00(?:[^:\x00\"<>|*?\r\n]\x00){3,240}\.\x00e\x00x\x00e\x00",
    re.I,
)
_GAME_KEYWORDS = ("星塔旅人", "stellasora", "stella sora", "xtlr")

# 进程级内存缓存（避免预览与导出重复扫描磁盘/注册表）
_CACHED_GAME_ICON: Image.Image | None = None
_GAME_ICON_SEARCHED: bool = False


@dataclass(frozen=True, slots=True)
class GradeTheme:
    """按血统评级动态切换的主色调与辉光配置。"""

    primary: tuple[int, int, int]
    secondary: tuple[int, int, int]


GRADE_THEMES: dict[str, GradeTheme] = {
    "EX": GradeTheme((255, 212, 102), (244, 114, 182)),
    "S": GradeTheme((246, 200, 95), (245, 158, 11)),
    "A": GradeTheme((56, 189, 248), (129, 140, 248)),
    "B": GradeTheme((167, 139, 250), (99, 102, 241)),
    "C": GradeTheme((251, 146, 60), (245, 158, 11)),
    "D": GradeTheme((248, 113, 113), (239, 68, 68)),
    "-": GradeTheme((148, 163, 184), (100, 116, 139)),
}


# -----------------------------------------------------------------------------
# 本地 xtlr 游戏图标只读发现与安全提取（零执行、零子进程、带内置图标兜底）
# -----------------------------------------------------------------------------
def _is_safe_exe_candidate(path: Path) -> bool:
    raw = str(path)
    if not raw or is_unc_or_device_path(raw):
        return False
    if path.name.lower() not in ALLOWED_GAME_EXE_NAMES:
        return False
    try:
        if path.is_symlink() or not path.is_file():
            return False
    except OSError:
        return False
    return True


def _clean_registry_path(raw: str) -> Path | None:
    text = raw.strip().strip('"')
    if not text:
        return None
    if "," in text:
        head, tail = text.rsplit(",", 1)
        if tail.strip().lstrip("-").isdigit():
            text = head.strip().strip('"')
    if not text or is_unc_or_device_path(text):
        return None
    return Path(text)


def _expand_sibling_game_exes(anchor_exe: Path) -> list[Path]:
    """从启动器或安装目录只读探测同级目录内的 xtlr.exe（优先主程序而非启动器）。"""
    found: list[Path] = []
    if _is_safe_exe_candidate(anchor_exe):
        found.append(anchor_exe)

    search_dirs: list[Path] = []
    with contextlib.suppress(OSError):
        if anchor_exe.parent.is_dir() and not anchor_exe.parent.is_symlink():
            search_dirs.append(anchor_exe.parent)
            parent2 = anchor_exe.parent.parent
            if parent2.is_dir() and not parent2.is_symlink():
                search_dirs.append(parent2)

    for base in search_dirs:
        for exe_name in PRIMARY_GAME_EXE_NAMES:
            direct = base / exe_name
            if _is_safe_exe_candidate(direct):
                found.append(direct)
        try:
            for child in base.iterdir():
                if child.is_symlink() or not child.is_dir():
                    continue
                for exe_name in PRIMARY_GAME_EXE_NAMES:
                    sub = child / exe_name
                    if _is_safe_exe_candidate(sub):
                        found.append(sub)
        except OSError:
            continue
    return found


def _scan_registry_for_game_exes() -> list[Path]:
    """只读查询 Windows 卸载注册表项中的《星塔旅人》安装路径。"""
    if sys.platform != "win32":
        return []
    import winreg

    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    results: list[Path] = []
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                idx = 0
                while True:
                    try:
                        name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_key, name) as entry:
                            disp = ""
                            with contextlib.suppress(OSError):
                                disp = str(winreg.QueryValueEx(entry, "DisplayName")[0])
                            hay = f"{name} {disp}".lower()
                            if not any(kw in hay for kw in _GAME_KEYWORDS):
                                continue
                            for val_name in ("DisplayIcon", "InstallLocation"):
                                raw_val = ""
                                with contextlib.suppress(OSError):
                                    raw_val = str(winreg.QueryValueEx(entry, val_name)[0])
                                parsed = _clean_registry_path(raw_val)
                                if parsed is None:
                                    continue
                                if parsed.suffix.lower() == ".exe":
                                    results.extend(_expand_sibling_game_exes(parsed))
                                elif parsed.is_dir() and not parsed.is_symlink():
                                    for exe_name in PRIMARY_GAME_EXE_NAMES:
                                        results.extend(
                                            _expand_sibling_game_exes(parsed / exe_name)
                                        )
                    except OSError:
                        continue
        except OSError:
            continue
    return results


def _scan_shortcuts_for_game_exes() -> list[Path]:
    """纯字节只读解析桌面与开始菜单中的《星塔旅人》快捷方式（不调用 COM / Shell）。"""
    if sys.platform != "win32":
        return []

    dirs: list[Path] = []
    for env_key, rel in (
        ("PUBLIC", "Desktop"),
        ("USERPROFILE", "Desktop"),
        ("ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
        ("APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
    ):
        base = os.environ.get(env_key, "")
        if base and not is_unc_or_device_path(base):
            cand_dir = Path(base) / rel
            with contextlib.suppress(OSError):
                if cand_dir.is_dir() and not cand_dir.is_symlink():
                    dirs.append(cand_dir)

    results: list[Path] = []
    for root in dirs:
        lnk_candidates: list[Path] = []
        with contextlib.suppress(OSError):
            for entry in root.iterdir():
                if entry.is_symlink():
                    continue
                if entry.is_file() and entry.suffix.lower() == ".lnk":
                    lnk_candidates.append(entry)
                elif entry.is_dir() and any(kw in entry.name.lower() for kw in _GAME_KEYWORDS):
                    with contextlib.suppress(OSError):
                        for sub in entry.iterdir():
                            if (
                                not sub.is_symlink()
                                and sub.is_file()
                                and sub.suffix.lower() == ".lnk"
                            ):
                                lnk_candidates.append(sub)

        for lnk in lnk_candidates:
            if not any(kw in lnk.stem.lower() for kw in _GAME_KEYWORDS):
                continue
            try:
                if lnk.stat().st_size > MAX_LNK_BYTES:
                    continue
                raw = lnk.read_bytes()
            except OSError:
                continue

            raw_paths: set[str] = set()
            for enc in ("ascii", "gbk"):
                text = raw.decode(enc, errors="ignore")
                for m in _LNK_ASCII_EXE_RE.finditer(text):
                    raw_paths.add(m.group(0))
            for bm in _LNK_UTF16_EXE_RE.finditer(raw):
                raw_paths.add(bm.group(0).decode("utf-16le", errors="ignore"))

            for rp in raw_paths:
                if not is_unc_or_device_path(rp):
                    results.extend(_expand_sibling_game_exes(Path(rp)))
    return results


def _scan_running_game_exes() -> list[Path]:
    """若游戏正在运行，通过只读 Win32 进程快照定位 xtlr.exe 路径。"""
    if sys.platform != "win32":
        return []
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return []
    kernel32 = windll.kernel32

    class _ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return []

    results: list[Path] = []
    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                exe_name = str(entry.szExeFile).lower()
                if exe_name in ALLOWED_GAME_EXE_NAMES:
                    # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000（跨 UIPI 安全只读）
                    hproc = kernel32.OpenProcess(0x1000, False, entry.th32ProcessID)
                    if hproc:
                        try:
                            buf = ctypes.create_unicode_buffer(1024)
                            size = ctypes.c_uint32(1024)
                            if kernel32.QueryFullProcessImageNameW(
                                hproc, 0, buf, ctypes.byref(size)
                            ):
                                cand = Path(buf.value)
                                results.extend(_expand_sibling_game_exes(cand))
                        finally:
                            kernel32.CloseHandle(hproc)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return results


def discover_local_game_executables() -> list[Path]:
    """只读发现本机《星塔旅人》可执行文件路径（优先 xtlr.exe，其次启动器）。"""
    seen: set[str] = set()
    primary: list[Path] = []
    secondary: list[Path] = []

    for finder in (
        _scan_running_game_exes,
        _scan_registry_for_game_exes,
        _scan_shortcuts_for_game_exes,
    ):
        for cand in finder():
            if not _is_safe_exe_candidate(cand):
                continue
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            key = str(resolved).lower()
            if key in seen:
                continue
            seen.add(key)
            if resolved.name.lower() in PRIMARY_GAME_EXE_NAMES:
                primary.append(resolved)
            else:
                secondary.append(resolved)
    return [*primary, *secondary]


def extract_icon_from_pe_readonly(exe_path: Path) -> Image.Image | None:
    """使用非执行 DATAFILE 映射从 Windows PE 文件中安全只读提取最高清图标帧。"""
    if sys.platform != "win32" or not _is_safe_exe_candidate(exe_path):
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None

    kernel32 = windll.kernel32
    # LOAD_LIBRARY_AS_DATAFILE (0x02) | LOAD_LIBRARY_AS_IMAGE_RESOURCE (0x20)
    flags = 0x00000002 | 0x00000020
    rt_icon = 3

    enum_cb_type = ctypes.WINFUNCTYPE(
        ctypes.c_bool,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    kernel32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.LoadLibraryExW.restype = ctypes.c_void_p
    kernel32.FindResourceW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.FindResourceW.restype = ctypes.c_void_p
    kernel32.LoadResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.LoadResource.restype = ctypes.c_void_p
    kernel32.LockResource.argtypes = [ctypes.c_void_p]
    kernel32.LockResource.restype = ctypes.c_void_p
    kernel32.SizeofResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.SizeofResource.restype = ctypes.c_uint32
    kernel32.EnumResourceNamesW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        enum_cb_type,
        ctypes.c_void_p,
    ]
    kernel32.EnumResourceNamesW.restype = ctypes.c_bool
    kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]

    hmod = kernel32.LoadLibraryExW(str(exe_path), None, flags)
    if not hmod:
        return None

    best_img: Image.Image | None = None
    best_area = 0
    try:
        names: list[int] = []

        def _collect(_hm: object, _tp: object, name: int, _lp: object) -> bool:
            names.append(name)
            return True

        kernel32.EnumResourceNamesW(hmod, ctypes.c_void_p(rt_icon), enum_cb_type(_collect), None)
        for res_name in names[:64]:
            hres = kernel32.FindResourceW(hmod, ctypes.c_void_p(res_name), ctypes.c_void_p(rt_icon))
            if not hres:
                continue
            size = int(kernel32.SizeofResource(hmod, hres))
            if size <= 0 or size > MAX_ICON_RESOURCE_BYTES:
                continue
            hglob = kernel32.LoadResource(hmod, hres)
            if not hglob:
                continue
            ptr = kernel32.LockResource(hglob)
            if not ptr:
                continue
            raw = ctypes.string_at(ptr, size)

            decoded: Image.Image | None = None
            if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                with (
                    contextlib.suppress(Exception),
                    Image.open(io.BytesIO(raw)) as img,
                ):
                    if (
                        16 <= img.width <= MAX_ICON_DIMENSION
                        and 16 <= img.height <= MAX_ICON_DIMENSION
                    ):
                        decoded = img.convert("RGBA")
            elif len(raw) >= 40:
                w = struct.unpack_from("<i", raw, 4)[0]
                h = struct.unpack_from("<i", raw, 8)[0] // 2
                bpp = struct.unpack_from("<H", raw, 14)[0]
                if 16 <= w <= MAX_ICON_DIMENSION and 16 <= h <= MAX_ICON_DIMENSION:
                    ico_hdr = struct.pack("<HHH", 0, 1, 1)
                    entry = struct.pack(
                        "<BBBBHHII",
                        w if w < 256 else 0,
                        h if h < 256 else 0,
                        0,
                        0,
                        1,
                        bpp,
                        len(raw),
                        22,
                    )
                    with (
                        contextlib.suppress(Exception),
                        Image.open(io.BytesIO(ico_hdr + entry + raw)) as img,
                    ):
                        decoded = img.convert("RGBA")

            if decoded is not None:
                area = decoded.width * decoded.height
                if area > best_area:
                    best_area = area
                    best_img = decoded
    finally:
        kernel32.FreeLibrary(hmod)

    return best_img


def _load_image_file_icon(path: Path) -> Image.Image | None:
    if is_unc_or_device_path(str(path)):
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ICON_RESOURCE_BYTES:
            return None
        with Image.open(path) as img:
            if not (
                16 <= img.width <= MAX_ICON_DIMENSION
                and 16 <= img.height <= MAX_ICON_DIMENSION
            ):
                return None
            return img.convert("RGBA")
    except Exception:
        return None


def load_game_brand_icon(
    *,
    explicit_icon_path: Path | None = None,
    fallback_ico_path: Path | None = None,
    use_cache: bool = True,
) -> Image.Image | None:
    """加载战报品牌图标：显式路径 > 本地 xtlr.exe 图标 > 内置 stella_gacha.ico。"""
    global _CACHED_GAME_ICON, _GAME_ICON_SEARCHED

    if explicit_icon_path is not None:
        if explicit_icon_path.suffix.lower() == ".exe":
            return extract_icon_from_pe_readonly(explicit_icon_path)
        return _load_image_file_icon(explicit_icon_path)

    if use_cache and _GAME_ICON_SEARCHED:
        if _CACHED_GAME_ICON is not None:
            return _CACHED_GAME_ICON.copy()
    else:
        extracted: Image.Image | None = None
        for exe_path in discover_local_game_executables():
            extracted = extract_icon_from_pe_readonly(exe_path)
            if extracted is not None:
                break
        if use_cache:
            _CACHED_GAME_ICON = extracted
            _GAME_ICON_SEARCHED = True
        if extracted is not None:
            return extracted.copy()

    ico_path = fallback_ico_path or (get_app_paths().assets_dir / "stella_gacha.ico")
    return _load_image_file_icon(ico_path)


# -----------------------------------------------------------------------------
# 字体与基础绘制工具
# -----------------------------------------------------------------------------
class FontRegistry:
    """跨平台中文字体加载器（优先微软雅黑/等线 + Bahnschrift/Segoe UI 数字体）。"""

    def __init__(self, custom_font_dir: Path | None = None) -> None:
        self._regular_path = self._find_font(
            custom_font_dir,
            candidates=[
                "NotoSansSC-Regular.otf",
                "SourceHanSansSC-Regular.otf",
                "msyh.ttc",
                "Deng.ttf",
                "simhei.ttf",
                "NotoSansCJK-Regular.ttc",
                "wqy-zenhei.ttc",
            ],
        )
        self._bold_path = (
            self._find_font(
                custom_font_dir,
                candidates=[
                    "NotoSansSC-Bold.otf",
                    "SourceHanSansSC-Bold.otf",
                    "msyhbd.ttc",
                    "Dengb.ttf",
                    "simhei.ttf",
                    "NotoSansCJK-Bold.ttc",
                ],
            )
            or self._regular_path
        )
        self._num_path = (
            self._find_font(
                custom_font_dir,
                candidates=[
                    "bahnschrift.ttf",
                    "segoeuib.ttf",
                    "arialbd.ttf",
                ],
            )
            or self._bold_path
        )
        self._num_reg_path = (
            self._find_font(
                custom_font_dir,
                candidates=[
                    "segoeui.ttf",
                    "bahnschrift.ttf",
                    "arial.ttf",
                ],
            )
            or self._regular_path
        )
        self._cache: dict[tuple[str, int], FontType] = {}

    @staticmethod
    def _find_font(custom_dir: Path | None, candidates: list[str]) -> Path | None:
        search_dirs: list[Path] = []
        if custom_dir is not None:
            search_dirs.append(custom_dir)
        search_dirs.extend(
            [
                Path("C:/Windows/Fonts"),
                Path("/usr/share/fonts"),
                Path("/usr/share/fonts/opentype/noto"),
                Path("/usr/share/fonts/truetype/wqy"),
                Path("/System/Library/Fonts"),
            ]
        )
        for directory in search_dirs:
            if not directory.exists():
                continue
            for filename in candidates:
                candidate = directory / filename
                if candidate.exists():
                    return candidate
        return None

    def get(self, style: Literal["regular", "bold", "num", "num_reg"], size: int) -> FontType:
        key = (style, size)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path_map = {
            "regular": self._regular_path,
            "bold": self._bold_path,
            "num": self._num_path,
            "num_reg": self._num_reg_path,
        }
        path = path_map[style]
        if path is not None:
            try:
                font: FontType = ImageFont.truetype(str(path), size=size)
                self._cache[key] = font
                return font
            except OSError:
                pass
        fallback = ImageFont.load_default()
        self._cache[key] = fallback
        return fallback


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: FontType) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _draw_text_anchored(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    text: str,
    font: FontType,
    fill: tuple[int, int, int, int],
    *,
    align_x: Literal["left", "center", "right"] = "left",
    align_y: Literal["top", "center", "bottom"] = "top",
) -> tuple[int, int]:
    """用精确字形边界盒补偿绘制文字，消除不同字体的基线偏移。"""
    b = draw.textbbox((0, 0), text, font=font)
    w, h = b[2] - b[0], b[3] - b[1]
    if align_x == "center":
        px = x - w / 2.0 - b[0]
    elif align_x == "right":
        px = x - w - b[0]
    else:
        px = x - b[0]

    if align_y == "center":
        py = y - h / 2.0 - b[1]
    elif align_y == "bottom":
        py = y - h - b[1]
    else:
        py = y - b[1]

    draw.text((px, py), text, font=font, fill=fill)
    return int(w), int(h)


def _truncate_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: FontType,
    max_width: int,
) -> str:
    width, _ = _measure_text(draw, text, font)
    if width <= max_width:
        return text
    ellipsis = "…"
    out = text
    while out:
        out = out[:-1]
        w, _ = _measure_text(draw, out + ellipsis, font)
        if w <= max_width:
            return out + ellipsis
    return ellipsis


def _bar_gradient_for_pulls(
    pulls: int,
) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    """按出金抽数返回 (渐变起点RGB, 渐变终点RGB, 文字高亮RGB)。"""
    if pulls <= 30:
        return (16, 185, 129), (52, 211, 153), (52, 211, 153)
    if pulls <= 60:
        return (14, 165, 233), (96, 165, 250), (86, 188, 248)
    if pulls <= 100:
        return (245, 158, 11), (252, 211, 77), (250, 198, 72)
    return (239, 68, 68), (244, 114, 182), (248, 113, 113)


def _draw_rounded_alpha_rect(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int,
    fill: tuple[int, int, int, int] | None = None,
    outline: tuple[int, int, int, int] | None = None,
    width: int = 1,
) -> None:
    x1, y1, x2, y2 = box
    w, h = max(1, x2 - x1), max(1, y2 - y1)
    overlay = Image.new("RGBA", (w + 2, h + 2), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rounded_rectangle(
        (0, 0, w, h),
        radius=radius,
        fill=fill,
        outline=outline,
        width=width,
    )
    canvas.alpha_composite(overlay, (x1, y1))


def _draw_four_point_star(
    canvas: Image.Image,
    cx: int,
    cy: int,
    size: int,
    color: tuple[int, int, int, int],
) -> None:
    d = ImageDraw.Draw(canvas)
    inner = max(2.0, size * 0.24)
    pts = [
        (cx, cy - size),
        (cx + inner, cy - inner),
        (cx + size, cy),
        (cx + inner, cy + inner),
        (cx, cy + size),
        (cx - inner, cy + inner),
        (cx - size, cy),
        (cx - inner, cy - inner),
    ]
    d.polygon(pts, fill=color)


def _draw_gradient_bar(
    canvas: Image.Image,
    x: int,
    y: int,
    width: int,
    height: int,
    ratio: float,
    start_color: tuple[int, int, int],
    end_color: tuple[int, int, int],
    *,
    track_fill: tuple[int, int, int, int] = (13, 17, 36, 215),
    track_outline: tuple[int, int, int, int] | None = None,
) -> None:
    r = height // 2
    _draw_rounded_alpha_rect(
        canvas,
        (x, y, x + width, y + height),
        radius=r,
        fill=track_fill,
        outline=track_outline,
        width=1 if track_outline else 0,
    )
    clamped = max(0.0, min(1.0, ratio))
    fill_w = round(width * clamped)
    if fill_w <= 0:
        return
    fill_w = max(fill_w, height)

    t = np.linspace(0.0, 1.0, fill_w, dtype=np.float32)[None, :, None]
    c0 = np.array(start_color, dtype=np.float32)[None, None, :]
    c1 = np.array(end_color, dtype=np.float32)[None, None, :]
    grad_rgb = np.broadcast_to((c0 * (1.0 - t) + c1 * t).astype(np.uint8), (height, fill_w, 3))
    bar_img = Image.fromarray(grad_rgb).convert("RGBA")

    mask = Image.new("L", (fill_w, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, fill_w - 1, height - 1), radius=r, fill=255)
    bar_img.putalpha(mask)
    canvas.alpha_composite(bar_img, (x, y))


def _paste_brand_icon(
    canvas: Image.Image,
    icon_img: Image.Image | None,
    x: int,
    y: int,
    size: int,
    radius: int,
    theme: GradeTheme,
    scale: int,
) -> None:
    """绘制带星辉柔光与玻璃描边的游戏图标（无图标时回退为内置矢量星芒徽标）。"""
    pad = max(16, size // 5)
    glow = Image.new("RGBA", (size + pad * 2, size + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(
        (pad - 2, pad - 2, pad + size + 2, pad + size + 2),
        radius=radius + 2,
        fill=(*theme.primary, 65),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=pad * 0.55))
    canvas.alpha_composite(glow, (x - pad, y - pad))

    shadow = Image.new("RGBA", (size + pad * 2, size + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (pad, pad + 6, pad + size, pad + size + 6),
        radius=radius,
        fill=(6, 10, 22, 95),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=pad * 0.4))
    canvas.alpha_composite(shadow, (x - pad, y - pad))

    if icon_img is not None:
        resized = icon_img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
        clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        clipped.paste(resized, (0, 0), mask)
        canvas.alpha_composite(clipped, (x, y))
    else:
        _draw_rounded_alpha_rect(
            canvas,
            (x, y, x + size, y + size),
            radius=radius,
            fill=(26, 33, 70, 255),
        )
        _draw_four_point_star(
            canvas,
            x + size // 2,
            y + size // 2,
            int(size * 0.34),
            (*theme.primary, 255),
        )

    _draw_rounded_alpha_rect(
        canvas,
        (x, y, x + size, y + size),
        radius=radius,
        outline=(*theme.primary, 175),
        width=2 * scale,
    )


def _create_starlight_backdrop(
    width: int, height: int, theme: GradeTheme, scale: int
) -> Image.Image:
    """绘制深空星夜渐变 + 克制双色星云柔光 + 微星点底图。"""
    sw, sh = width * scale, height * scale
    yl = np.linspace(0.0, 1.0, sh, dtype=np.float32)[:, None]
    c_top = np.array([11, 14, 28], dtype=np.float32)
    c_mid = np.array([17, 22, 46], dtype=np.float32)
    c_bot = np.array([11, 15, 30], dtype=np.float32)
    rgb = np.where(
        yl <= 0.45,
        c_top * (1.0 - yl / 0.45) + c_mid * (yl / 0.45),
        c_mid * (1.0 - (yl - 0.45) / 0.55) + c_bot * ((yl - 0.45) / 0.55),
    ).astype(np.uint8)
    base = Image.fromarray(np.broadcast_to(rgb[:, None, :], (sh, sw, 3))).convert("RGBA")

    glow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-100 * scale, -100 * scale, 420 * scale, 340 * scale), fill=(*theme.primary, 48))
    gd.ellipse(
        ((width - 360) * scale, -80 * scale, (width + 120) * scale, 340 * scale),
        fill=(*theme.secondary, 40),
    )
    gd.ellipse(
        (
            (width - 340) * scale,
            (height - 360) * scale,
            (width + 100) * scale,
            (height + 80) * scale,
        ),
        fill=(*theme.primary, 26),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=92 * scale))
    base = Image.alpha_composite(base, glow)

    stars = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    sd = ImageDraw.Draw(stars)
    rng = np.random.default_rng(2026)
    num_stars = max(36, height // 24)
    xs = rng.integers(24 * scale, (width - 24) * scale, size=num_stars)
    ys = rng.integers(24 * scale, (height - 24) * scale, size=num_stars)
    rs = rng.choice([1 * scale, 1 * scale, 2 * scale], size=num_stars)
    alphas = rng.integers(32, 96, size=num_stars)
    for sx, sy, sr, sa in zip(xs, ys, rs, alphas, strict=True):
        sd.ellipse(
            (int(sx - sr), int(sy - sr), int(sx + sr), int(sy + sr)),
            fill=(224, 234, 255, int(sa)),
        )
    _draw_four_point_star(
        stars, (width - 24) * scale, 110 * scale, 8 * scale, (*theme.primary, 170)
    )
    _draw_four_point_star(
        stars, 24 * scale, (height - 72) * scale, 8 * scale, (*theme.secondary, 150)
    )
    return Image.alpha_composite(base, stars)


def _draw_mini_radar(
    canvas: Image.Image,
    cx: int,
    cy: int,
    max_r: int,
    report: LuckReport,
    theme: GradeTheme,
    fonts: FontRegistry,
    scale: int,
) -> None:
    """绘制紧凑精致的四维星辉雷达图。"""
    dims = report.dimensions
    axes = (
        ("出金", dims.gold_frequency, -90.0),
        ("不歪", dims.rate_up_accuracy, 0.0),
        ("避保底", dims.pity_avoidance, 90.0),
        ("四星", dims.four_star_luck, 180.0),
    )
    grid = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for frac in (0.33, 0.66, 1.0):
        r = max_r * frac
        pts = [
            (cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)))
            for _, _, a in axes
        ]
        fill_col = (255, 255, 255, 10) if frac == 1.0 else None
        out_col = (148, 172, 240, 78 if frac == 1.0 else 38)
        gd.polygon(pts, fill=fill_col, outline=out_col, width=1 * scale)

    for _, _, a in axes:
        ex = cx + max_r * math.cos(math.radians(a))
        ey = cy + max_r * math.sin(math.radians(a))
        gd.line((cx, cy, ex, ey), fill=(148, 172, 240, 48), width=1 * scale)

    data_pts = []
    for _, val, a in axes:
        r = max_r * max(0.12, min(1.0, val / 100.0))
        data_pts.append((cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))))

    gd.polygon(data_pts, fill=(*theme.primary, 74))
    gd.line([*data_pts, data_pts[0]], fill=(*theme.primary, 240), width=2 * scale, joint="curve")
    for px, py in data_pts:
        gd.ellipse(
            (px - 5 * scale, py - 5 * scale, px + 5 * scale, py + 5 * scale),
            fill=(*theme.primary, 255),
        )
        gd.ellipse(
            (px - 2 * scale, py - 2 * scale, px + 2 * scale, py + 2 * scale),
            fill=(255, 255, 255, 255),
        )
    canvas.alpha_composite(grid)

    draw = ImageDraw.Draw(canvas)
    lfont = fonts.get("bold", 13 * scale)
    sfont = fonts.get("num", 14 * scale)
    lcol = (218, 226, 246, 255)
    scol = (*theme.primary, 255)

    for label, val, deg in axes:
        val_s = f"{val:.0f}"
        if deg == -90.0:
            _draw_text_anchored(
                draw,
                cx,
                cy - max_r - 28 * scale,
                label,
                lfont,
                lcol,
                align_x="center",
                align_y="center",
            )
            _draw_text_anchored(
                draw,
                cx,
                cy - max_r - 12 * scale,
                val_s,
                sfont,
                scol,
                align_x="center",
                align_y="center",
            )
        elif deg == 90.0:
            _draw_text_anchored(
                draw,
                cx,
                cy + max_r + 14 * scale,
                label,
                lfont,
                lcol,
                align_x="center",
                align_y="center",
            )
            _draw_text_anchored(
                draw,
                cx,
                cy + max_r + 30 * scale,
                val_s,
                sfont,
                scol,
                align_x="center",
                align_y="center",
            )
        elif deg == 0.0:
            _draw_text_anchored(
                draw, cx + max_r + 14 * scale, cy - 8 * scale, label, lfont, lcol, align_y="center"
            )
            _draw_text_anchored(
                draw, cx + max_r + 14 * scale, cy + 9 * scale, val_s, sfont, scol, align_y="center"
            )
        else:
            _draw_text_anchored(
                draw,
                cx - max_r - 14 * scale,
                cy - 8 * scale,
                label,
                lfont,
                lcol,
                align_x="right",
                align_y="center",
            )
            _draw_text_anchored(
                draw,
                cx - max_r - 14 * scale,
                cy + 9 * scale,
                val_s,
                sfont,
                scol,
                align_x="right",
                align_y="center",
            )


class ShareCardRenderer:
    """生成高清星夜玻璃 Bento 风 PNG 抽卡战报图（少文字、高质感、内嵌 xtlr 游戏图标）。"""

    def __init__(
        self,
        *,
        custom_font_dir: Path | None = None,
        max_five_star_rows: int = 16,
        game_icon_path: Path | None = None,
        icon_registry: ItemIconRegistry | None = None,
    ) -> None:
        self.fonts = FontRegistry(custom_font_dir)
        self.max_five_star_rows = max_five_star_rows
        self.game_icon_path = game_icon_path
        self.icon_registry = icon_registry

    def render(
        self,
        report: LuckReport,
        *,
        account: Account | None = None,
        generated_at: str | None = None,
        hide_uid: bool = False,
    ) -> Image.Image:
        """渲染战报为 1080px 宽 RGBA Pillow Image（2x 超采样抗锯齿）。"""
        s = RENDER_SCALE
        theme = GRADE_THEMES.get(report.grade, GRADE_THEMES["-"])
        timestamp = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")

        all_five_stars: list[FiveStarPull] = []
        for pool_stat in report.stats.pools.values():
            all_five_stars.extend(pool_stat.five_star_history)
        all_five_stars.sort(key=lambda p: (p.pulled_at, p.pull_index), reverse=True)
        visible_five_stars = all_five_stars[: self.max_five_star_rows]
        hidden_count = max(0, len(all_five_stars) - len(visible_five_stars))

        hero_h = 138
        kpi_h = 104
        mid_h = 268
        row_h = 52
        seq_rows_h = len(visible_five_stars) * row_h if visible_five_stars else 58
        seq_h = 74 + seq_rows_h + (28 if hidden_count > 0 else 10)
        footer_h = 42
        gap = 18

        total_height = 34 + hero_h + gap + kpi_h + gap + mid_h + gap + seq_h + 16 + footer_h
        canvas = _create_starlight_backdrop(CANVAS_WIDTH, total_height, theme, s)
        draw = ImageDraw.Draw(canvas)

        brand_icon = load_game_brand_icon(explicit_icon_path=self.game_icon_path)

        y = 34 * s
        self._draw_hero_card(
            canvas, draw, y, hero_h, report, theme, account, brand_icon, hide_uid=hide_uid
        )
        y += (hero_h + gap) * s

        self._draw_kpi_strip(canvas, draw, y, kpi_h, report, theme)
        y += (kpi_h + gap) * s

        self._draw_mid_row(canvas, draw, y, mid_h, report, theme)
        y += (mid_h + gap) * s

        self._draw_five_star_list(
            canvas, draw, y, seq_h, row_h, visible_five_stars, hidden_count, report, theme
        )
        y += (seq_h + 16) * s

        self._draw_footer(draw, y, timestamp)
        return canvas.resize((CANVAS_WIDTH, total_height), Image.Resampling.LANCZOS)

    @staticmethod
    def save_image(image: Image.Image, output_path: Path | str) -> Path:
        """将已渲染的 Pillow Image 保存为高清 PNG 文件（供预览弹窗复用避免重复渲染）。"""
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(dest, format="PNG", optimize=True)
        return dest

    def render_to_file(
        self,
        report: LuckReport,
        output_path: Path | str,
        *,
        account: Account | None = None,
        generated_at: str | None = None,
        hide_uid: bool = False,
    ) -> Path:
        """渲染并保存为高清 PNG 文件。"""
        image = self.render(
            report,
            account=account,
            generated_at=generated_at,
            hide_uid=hide_uid,
        )
        return self.save_image(image, output_path)

    # -------------------------------------------------------------------------
    # 各区域精细绘制
    # -------------------------------------------------------------------------
    def _draw_glass_card(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        *,
        radius: int = 20,
        accent_border: tuple[int, int, int] | None = None,
    ) -> None:
        s = RENDER_SCALE
        bd = (*accent_border, 118) if accent_border is not None else COLOR_CARD_BORDER
        _draw_rounded_alpha_rect(
            canvas,
            (x1, y1, x2, y2),
            radius=radius * s,
            fill=COLOR_CARD_BG,
            outline=bd,
            width=1 * s,
        )
        draw.line(
            (x1 + radius * s, y1 + 1 * s, x2 - radius * s, y1 + 1 * s),
            fill=(255, 255, 255, 44),
            width=1 * s,
        )

    def _draw_hero_card(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        report: LuckReport,
        theme: GradeTheme,
        account: Account | None,
        brand_icon: Image.Image | None,
        *,
        hide_uid: bool = False,
    ) -> None:
        s = RENDER_SCALE
        x1, x2 = MARGIN_X * s, (CANVAS_WIDTH - MARGIN_X) * s
        self._draw_glass_card(
            canvas, draw, x1, y, x2, y + height * s, radius=22, accent_border=theme.primary
        )

        # 左：xtlr 游戏图标（零头像占位）
        icon_sz = 86 * s
        _paste_brand_icon(
            canvas,
            brand_icon,
            (MARGIN_X + 26) * s,
            y + (height * s - icon_sz) // 2,
            icon_sz,
            radius=20 * s,
            theme=theme,
            scale=s,
        )

        # 右侧：综合欧气分 + 精巧评级印章
        rx_end = (CANVAS_WIDTH - MARGIN_X - 28) * s
        stamp_s = 58 * s
        sx1 = rx_end - stamp_s
        sy1 = y + (height * s - stamp_s) // 2
        _draw_rounded_alpha_rect(
            canvas,
            (sx1, sy1, rx_end, sy1 + stamp_s),
            radius=16 * s,
            fill=(*theme.primary, 36),
            outline=(*theme.primary, 190),
            width=2 * s,
        )
        grade_font_sz = 34 if len(report.grade) <= 1 else 26
        _draw_text_anchored(
            draw,
            sx1 + stamp_s // 2,
            sy1 + stamp_s // 2,
            report.grade,
            self.fonts.get("num", grade_font_sz * s),
            (*theme.primary, 255),
            align_x="center",
            align_y="center",
        )

        score_rx = sx1 - 22 * s
        score_w, _ = _draw_text_anchored(
            draw,
            score_rx,
            y + 34 * s,
            f"{report.composite_score:.1f}",
            self.fonts.get("num", 44 * s),
            COLOR_TEXT_PRIMARY,
            align_x="right",
        )
        _draw_text_anchored(
            draw,
            score_rx,
            y + 88 * s,
            "综合欧气分",
            self.fonts.get("regular", 12 * s),
            COLOR_TEXT_MUTED,
            align_x="right",
        )

        # 中左：星塔旅人 + 称号胶囊 + 账号短信息（严格限宽防撞右侧评分）
        tx = (MARGIN_X + 134) * s
        safe_right = score_rx - max(score_w, 96 * s) - 26 * s
        avail_w = max(220 * s, safe_right - tx)

        title_w, _ = _draw_text_anchored(
            draw, tx, y + 32 * s, "星塔旅人", self.fonts.get("bold", 26 * s), COLOR_TEXT_PRIMARY
        )
        pill_x = tx + title_w + 14 * s
        pill_font = self.fonts.get("bold", 14 * s)
        pill_max_w = max(80 * s, safe_right - pill_x - 24 * s)
        pill_text = _truncate_text(draw, report.title, pill_font, pill_max_w)
        pw, _ = _measure_text(draw, pill_text, pill_font)
        _draw_rounded_alpha_rect(
            canvas,
            (pill_x, y + 33 * s, pill_x + pw + 24 * s, y + 61 * s),
            radius=14 * s,
            fill=(*theme.primary, 34),
            outline=(*theme.primary, 125),
            width=1 * s,
        )
        _draw_text_anchored(
            draw,
            pill_x + (pw + 24 * s) // 2,
            y + 47 * s,
            pill_text,
            pill_font,
            (*theme.primary, 255),
            align_x="center",
            align_y="center",
        )

        if account is not None:
            uid_disp = "UID 已隐藏" if hide_uid else f"UID {account.uid}"
            nick_short = _truncate_text(
                draw, account.nickname, self.fonts.get("regular", 14 * s), 160 * s
            )
            meta_raw = f"{nick_short}  ·  {uid_disp}  ·  超越 {report.beat_percent:.1f}%"
        else:
            meta_raw = f"本地分析档案  ·  超越 {report.beat_percent:.1f}%"

        meta_font = self.fonts.get("regular", 14 * s)
        meta_clean = _truncate_text(draw, meta_raw, meta_font, avail_w)
        _draw_text_anchored(draw, tx, y + 79 * s, meta_clean, meta_font, COLOR_TEXT_SECONDARY)

    def _draw_kpi_strip(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        report: LuckReport,
        theme: GradeTheme,
    ) -> None:
        s = RENDER_SCALE
        st = report.stats
        gap = 16
        card_w = (CONTENT_WIDTH - gap * 3) // 4
        avg_str = (
            f"{st.overall_avg_pulls_per_5star:.1f} 抽"
            if st.overall_avg_pulls_per_5star is not None
            else "--"
        )
        win_str = (
            f"{st.limited_win_rate * 100:.0f}%"
            if st.limited_win_rate is not None
            else "--"
        )
        kpis: list[tuple[str, str, str, tuple[int, int, int]]] = [
            (
                "总抽数",
                f"{st.total_pulls:,}",
                f"≈ {st.estimated_currency:,} {st.currency_name}",
                (167, 139, 250),
            ),
            (
                "五星总数",
                f"{st.total_5star}",
                f"综合出率 {st.overall_5star_rate * 100:.2f}%",
                theme.primary,
            ),
            (
                "平均出金",
                avg_str,
                f"理论期望 {report.expected_5star_pulls:.1f}",
                (56, 189, 248),
            ),
            (
                "限定不歪",
                win_str,
                f"UP {st.limited_rate_up_5star} · 歪 {st.limited_off_banner_5star}",
                (52, 211, 153),
            ),
        ]
        lbl_f = self.fonts.get("regular", 13 * s)
        val_f = self.fonts.get("bold", 26 * s)
        sub_f = self.fonts.get("regular", 12 * s)

        for idx, (label, val, sub, acc) in enumerate(kpis):
            x1 = (MARGIN_X + idx * (card_w + gap)) * s
            x2 = x1 + card_w * s
            self._draw_glass_card(canvas, draw, x1, y, x2, y + height * s, radius=18)
            _draw_rounded_alpha_rect(
                canvas,
                (x1 + 20 * s, y + 12 * s, x1 + 52 * s, y + 16 * s),
                radius=2 * s,
                fill=(*acc, 235),
            )
            _draw_text_anchored(draw, x1 + 20 * s, y + 24 * s, label, lbl_f, COLOR_TEXT_SECONDARY)
            _draw_text_anchored(draw, x1 + 20 * s, y + 46 * s, val, val_f, COLOR_TEXT_PRIMARY)
            _draw_text_anchored(draw, x1 + 20 * s, y + 80 * s, sub, sub_f, COLOR_TEXT_MUTED)

    def _draw_mid_row(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        report: LuckReport,
        theme: GradeTheme,
    ) -> None:
        s = RENDER_SCALE
        gap = 18
        left_w = 444
        right_w = CONTENT_WIDTH - left_w - gap
        lx1, lx2 = MARGIN_X * s, (MARGIN_X + left_w) * s
        rx1, rx2 = (MARGIN_X + left_w + gap) * s, (CANVAS_WIDTH - MARGIN_X) * s

        # 左卡：四维雷达
        self._draw_glass_card(canvas, draw, lx1, y, lx2, y + height * s, radius=20)
        _draw_four_point_star(canvas, lx1 + 26 * s, y + 28 * s, 7 * s, (*theme.primary, 240))
        _draw_text_anchored(
            draw,
            lx1 + 40 * s,
            y + 28 * s,
            "四维评估",
            self.fonts.get("bold", 16 * s),
            COLOR_TEXT_PRIMARY,
            align_y="center",
        )
        _draw_mini_radar(
            canvas,
            (lx1 + lx2) // 2,
            y + 150 * s,
            74 * s,
            report,
            theme,
            self.fonts,
            s,
        )

        # 右卡：保底进度
        self._draw_glass_card(canvas, draw, rx1, y, rx2, y + height * s, radius=20)
        _draw_four_point_star(canvas, rx1 + 26 * s, y + 28 * s, 7 * s, (56, 189, 248, 240))
        _draw_text_anchored(
            draw,
            rx1 + 40 * s,
            y + 28 * s,
            "保底进度",
            self.fonts.get("bold", 16 * s),
            COLOR_TEXT_PRIMARY,
            align_y="center",
        )

        st = report.stats
        trekker = st.pools[PoolType.LIMITED_TREKKER]
        disc = st.pools[PoolType.LIMITED_DISC]
        spark = trekker.active_spark
        sp_cur = spark.pulls_in_banner if spark is not None else 0
        sp_lim = spark.spark_threshold if spark is not None else 120

        tracks = [
            (
                "旅人限时 · 共享保底",
                trekker.current_hard_pity,
                trekker.hard_pity_limit,
                (139, 92, 246),
                (246, 200, 95),
            ),
            (
                "当期旅人 · 单池井",
                sp_cur,
                sp_lim,
                (56, 189, 248),
                (129, 140, 248),
            ),
            (
                "秘纹限时 · 保底",
                disc.current_hard_pity,
                disc.hard_pity_limit,
                (244, 114, 182),
                (251, 191, 36),
            ),
        ]
        bar_w = (right_w - 48) * s
        ty = y + 60 * s
        t_font = self.fonts.get("bold", 14 * s)
        n_font = self.fonts.get("num", 15 * s)
        for title, cur, lim, c0, c1 in tracks:
            _draw_text_anchored(draw, rx1 + 24 * s, ty, title, t_font, COLOR_TEXT_PRIMARY)
            _draw_text_anchored(
                draw,
                rx2 - 24 * s,
                ty - 1 * s,
                f"{cur} / {lim}",
                n_font,
                (*theme.primary, 255),
                align_x="right",
            )
            _draw_gradient_bar(
                canvas,
                rx1 + 24 * s,
                ty + 24 * s,
                bar_w,
                12 * s,
                cur / float(max(1, lim)),
                c0,
                c1,
                track_outline=(138, 162, 238, 45),
            )
            ty += 53 * s

        std_t = st.pools[PoolType.STANDARD_TREKKER]
        std_d = st.pools[PoolType.STANDARD_DISC]
        beg = st.pools[PoolType.BEGINNER]
        strip = (
            f"常驻旅人 {std_t.total_pulls}抽({std_t.five_star_count}金)  ·  "
            f"常驻秘纹 {std_d.total_pulls}抽({std_d.five_star_count}金)  ·  "
            f"新手 {beg.total_pulls}抽({beg.five_star_count}金)"
        )
        _draw_rounded_alpha_rect(
            canvas,
            (rx1 + 24 * s, y + (height - 42) * s, rx2 - 24 * s, y + (height - 16) * s),
            radius=9 * s,
            fill=(12, 16, 36, 175),
        )
        strip_font = self.fonts.get("regular", 12 * s)
        _draw_text_anchored(
            draw,
            (rx1 + rx2) // 2,
            y + (height - 29) * s,
            _truncate_text(draw, strip, strip_font, bar_w - 20 * s),
            strip_font,
            COLOR_TEXT_SECONDARY,
            align_x="center",
            align_y="center",
        )

    def _draw_five_star_list(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        row_h: int,
        visible: list[FiveStarPull],
        hidden_count: int,
        report: LuckReport,
        theme: GradeTheme,
    ) -> None:
        s = RENDER_SCALE
        x1, x2 = MARGIN_X * s, (CANVAS_WIDTH - MARGIN_X) * s
        self._draw_glass_card(canvas, draw, x1, y, x2, y + height * s, radius=20)

        _draw_four_point_star(canvas, (MARGIN_X + 26) * s, y + 28 * s, 7 * s, (*theme.primary, 240))
        _draw_text_anchored(
            draw,
            (MARGIN_X + 40) * s,
            y + 28 * s,
            "五星出金记录",
            self.fonts.get("bold", 16 * s),
            COLOR_TEXT_PRIMARY,
            align_y="center",
        )
        _draw_text_anchored(
            draw,
            (CANVAS_WIDTH - MARGIN_X - 24) * s,
            y + 28 * s,
            f"最新在前 · 共 {report.stats.total_5star} 金",
            self.fonts.get("regular", 12 * s),
            COLOR_TEXT_MUTED,
            align_x="right",
            align_y="center",
        )

        if not visible:
            _draw_text_anchored(
                draw,
                (CANVAS_WIDTH // 2) * s,
                y + 88 * s,
                "暂无五星记录",
                self.fonts.get("regular", 15 * s),
                COLOR_TEXT_MUTED,
                align_x="center",
                align_y="center",
            )
            return

        bar_x = (MARGIN_X + 338) * s
        bar_w = (CONTENT_WIDTH - 338 - 140) * s
        ry = y + 60 * s
        icon_reg = self.icon_registry or get_default_item_icon_registry()
        avatar_d = 38 * s
        avatar_half = avatar_d // 2

        # 理论期望竖虚线参考刻度
        exp_ratio = min(0.95, report.expected_5star_pulls / 160.0)
        ref_x = bar_x + int(bar_w * exp_ratio)
        top_ref = ry + 2 * s
        bot_ref = ry + len(visible) * row_h * s - 6 * s
        for dy in range(top_ref, bot_ref, 10 * s):
            draw.line(
                (ref_x, dy, ref_x, min(bot_ref, dy + 5 * s)),
                fill=(255, 255, 255, 34),
                width=1 * s,
            )

        tag_f = self.fonts.get("bold", 11 * s)
        name_f = self.fonts.get("bold", 15 * s)
        up_num_f = self.fonts.get("num", 11 * s)
        pull_f = self.fonts.get("bold", 14 * s)
        date_f = self.fonts.get("num_reg", 12 * s)

        for idx, item in enumerate(visible):
            cy = ry + (row_h * s) // 2
            if idx % 2 == 0:
                _draw_rounded_alpha_rect(
                    canvas,
                    (
                        (MARGIN_X + 18) * s,
                        ry + 3 * s,
                        (CANVAS_WIDTH - MARGIN_X - 18) * s,
                        ry + (row_h - 3) * s,
                    ),
                    radius=11 * s,
                    fill=(13, 18, 38, 128),
                )

            ptxt, prgb = POOL_SHORT_TAGS[item.pool_type]
            if item.triggered_hard_pity:
                ring_rgba = (248, 113, 113, 240)
            elif item.is_rate_up is True:
                ring_rgba = (246, 200, 95, 245)
            elif item.is_rate_up is False:
                ring_rgba = (248, 113, 113, 230)
            else:
                ring_rgba = (*prgb, 225)

            avatar_img = icon_reg.render_circular_avatar(
                item.item_name,
                size=avatar_d,
                item_type=item.item_type,
                rarity=5,
                border_rgba=ring_rgba,
                border_width=2 * s,
            )
            canvas.alpha_composite(avatar_img, ((MARGIN_X + 24) * s, cy - avatar_half))

            _draw_text_anchored(
                draw,
                (MARGIN_X + 72) * s,
                cy,
                _truncate_text(draw, item.item_name, name_f, 122 * s),
                name_f,
                COLOR_TEXT_PRIMARY,
                align_y="center",
            )

            _draw_rounded_alpha_rect(
                canvas,
                ((MARGIN_X + 202) * s, cy - 11 * s, (MARGIN_X + 270) * s, cy + 11 * s),
                radius=11 * s,
                fill=(*prgb, 32),
                outline=(*prgb, 105),
                width=1 * s,
            )
            _draw_text_anchored(
                draw,
                (MARGIN_X + 236) * s,
                cy,
                ptxt,
                tag_f,
                (*prgb, 255),
                align_x="center",
                align_y="center",
            )

            if item.triggered_hard_pity:
                _draw_rounded_alpha_rect(
                    canvas,
                    ((MARGIN_X + 278) * s, cy - 11 * s, (MARGIN_X + 328) * s, cy + 11 * s),
                    radius=7 * s,
                    fill=(248, 113, 113, 40),
                    outline=(248, 113, 113, 150),
                    width=1 * s,
                )
                _draw_text_anchored(
                    draw,
                    (MARGIN_X + 303) * s,
                    cy,
                    "硬保底",
                    tag_f,
                    (248, 113, 113, 255),
                    align_x="center",
                    align_y="center",
                )
            elif item.is_rate_up is True:
                _draw_rounded_alpha_rect(
                    canvas,
                    ((MARGIN_X + 281) * s, cy - 11 * s, (MARGIN_X + 325) * s, cy + 11 * s),
                    radius=7 * s,
                    fill=(246, 200, 95, 38),
                    outline=(246, 200, 95, 145),
                    width=1 * s,
                )
                _draw_text_anchored(
                    draw,
                    (MARGIN_X + 303) * s,
                    cy,
                    "UP",
                    up_num_f,
                    (246, 200, 95, 255),
                    align_x="center",
                    align_y="center",
                )
            elif item.is_rate_up is False:
                _draw_rounded_alpha_rect(
                    canvas,
                    ((MARGIN_X + 281) * s, cy - 11 * s, (MARGIN_X + 325) * s, cy + 11 * s),
                    radius=7 * s,
                    fill=(248, 113, 113, 36),
                    outline=(248, 113, 113, 140),
                    width=1 * s,
                )
                _draw_text_anchored(
                    draw,
                    (MARGIN_X + 303) * s,
                    cy,
                    "歪",
                    tag_f,
                    (248, 113, 113, 255),
                    align_x="center",
                    align_y="center",
                )

            c0, c1, tc = _bar_gradient_for_pulls(item.pulls_since_last_5star)
            pool_lim = report.stats.pools[item.pool_type].hard_pity_limit
            scale_base = max(pool_lim, item.pulls_since_last_5star, 120)
            ratio = max(item.pulls_since_last_5star / float(scale_base), 18.0 / (bar_w / s))
            _draw_gradient_bar(
                canvas,
                bar_x,
                cy - 6 * s,
                bar_w,
                12 * s,
                ratio,
                c0,
                c1,
                track_fill=(13, 17, 36, 205),
            )

            _draw_text_anchored(
                draw,
                bar_x + bar_w + 56 * s,
                cy,
                f"{item.pulls_since_last_5star} 抽",
                pull_f,
                (*tc, 255),
                align_x="right",
                align_y="center",
            )
            date_short = item.pulled_at[5:10] if len(item.pulled_at) >= 10 else item.pulled_at
            _draw_text_anchored(
                draw,
                (CANVAS_WIDTH - MARGIN_X - 26) * s,
                cy,
                date_short,
                date_f,
                COLOR_TEXT_MUTED,
                align_x="right",
                align_y="center",
            )
            ry += row_h * s

        if hidden_count > 0:
            _draw_text_anchored(
                draw,
                (MARGIN_X + 26) * s,
                ry + 6 * s,
                f"+ 其余 {hidden_count} 条更早记录",
                self.fonts.get("regular", 12 * s),
                COLOR_TEXT_MUTED,
            )

    def _draw_footer(
        self,
        draw: ImageDraw.ImageDraw,
        y: int,
        timestamp: str,
    ) -> None:
        s = RENDER_SCALE
        f_font = self.fonts.get("num_reg", 12 * s)
        _draw_text_anchored(
            draw, MARGIN_X * s, y + 8 * s, "StellaSora Gacha Analyzer", f_font, COLOR_TEXT_MUTED
        )
        date_only = timestamp[:10] if len(timestamp) >= 10 else timestamp
        _draw_text_anchored(
            draw,
            (CANVAS_WIDTH - MARGIN_X) * s,
            y + 8 * s,
            date_only,
            f_font,
            COLOR_TEXT_MUTED,
            align_x="right",
        )
