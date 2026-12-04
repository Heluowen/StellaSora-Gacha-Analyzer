"""Windows 游戏窗口安全捕获与翻页点击控制器（纯用户态 UI 自动化，零内存读取/零注入）。"""

from __future__ import annotations

import contextlib
import ctypes
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image, ImageGrab

from stella_gacha.collectors.base import CollectorError, SyncCancelledError
from stella_gacha.paths import get_app_paths, is_unc_or_device_path

DEFAULT_GAME_PROCESS_NAMES: tuple[str, ...] = (
    "xtlr.exe",
    "stellasora.exe",
    "stellasora_cn.exe",
)
DEFAULT_GAME_TITLE_KEYWORDS: tuple[str, ...] = (
    "星塔旅人",
    "stella sora",
    "stellasora",
)
EXCLUDED_TITLE_KEYWORDS: tuple[str, ...] = (
    "分析仪",
    "analyzer",
    "gamelauncher",
    "启动器",
)
EXCLUDED_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "vivaldi.exe",
        "explorer.exe",
        "code.exe",
        "notepad.exe",
        "notepad++.exe",
        "powershell.exe",
        "pwsh.exe",
        "cmd.exe",
        "windowsterminal.exe",
        "python.exe",
        "pythonw.exe",
    }
)

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20
_SW_RESTORE = 9
_SW_SHOWNORMAL = 1
_VK_ESCAPE = 0x1B
_INPUT_MOUSE = 0
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_PW_RENDERFULLCONTENT = 0x00000002


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


_WIN32_PROTOTYPES_READY = False


def _configure_win32_prototypes() -> tuple[Any, Any, Any, Any]:
    """为 64 位 Windows Win32 API 声明严格 argtypes/restype，防止 HANDLE 截断。"""
    global _WIN32_PROTOTYPES_READY
    if sys.platform != "win32":
        raise CollectorError("游戏窗口自动截屏采集目前仅支持 Windows 桌面环境。")
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise CollectorError("当前运行环境不支持 Win32 API 调用。")

    user32 = windll.user32
    kernel32 = windll.kernel32
    advapi32 = windll.advapi32
    shell32 = windll.shell32

    if not _WIN32_PROTOTYPES_READY:
        # kernel32
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

        # advapi32
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL

        # shell32
        shell32.IsUserAnAdmin.argtypes = []
        shell32.IsUserAnAdmin.restype = wintypes.BOOL
        shell32.ShellExecuteW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = wintypes.HINSTANCE

        # user32
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
        user32.ClientToScreen.restype = wintypes.BOOL
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL
        user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        user32.SetCursorPos.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        user32.SendInput.restype = wintypes.UINT

        _WIN32_PROTOTYPES_READY = True

    return user32, kernel32, advapi32, shell32


@dataclass(frozen=True, slots=True)
class GameWindowInfo:
    """探测到的《星塔旅人》游戏窗口元信息。"""

    hwnd: int
    pid: int
    process_name: str
    title: str
    client_rect: tuple[int, int, int, int]  # (left, top, right, bottom) 物理屏幕像素
    is_elevated: bool = False

    @property
    def width(self) -> int:
        return max(0, self.client_rect[2] - self.client_rect[0])

    @property
    def height(self) -> int:
        return max(0, self.client_rect[3] - self.client_rect[1])


class WindowController(Protocol):
    """抽象窗口捕获与安全翻页点击协议（便于无头单元测试注入模拟实现）。"""

    def find_window(self) -> GameWindowInfo | None: ...

    def is_self_elevated(self) -> bool: ...

    def activate_window(self, hwnd: int, *, settle_sec: float = 0.25) -> None: ...

    def capture_client(self, hwnd: int) -> Image.Image: ...

    def click_normalized(self, hwnd: int, norm_x: float, norm_y: float) -> tuple[int, int]: ...

    def get_cursor_pos(self) -> tuple[int, int]: ...

    def get_foreground_hwnd(self) -> int: ...

    def is_escape_pressed(self) -> bool: ...


def is_current_process_elevated() -> bool:
    """检测当前分析仪进程是否已具备 Windows 管理员权限（兼容 64 位 HANDLE 指针）。"""
    if sys.platform != "win32":
        return False
    try:
        _, kernel32, advapi32, shell32 = _configure_win32_prototypes()
    except CollectorError:
        return False

    with contextlib.suppress(Exception):
        if bool(shell32.IsUserAnAdmin()):
            return True

    token = wintypes.HANDLE()
    proc_handle = kernel32.GetCurrentProcess()
    if not advapi32.OpenProcessToken(proc_handle, _TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        elev = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            token, _TOKEN_ELEVATION, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
        )
        return bool(ok and elev.value)
    finally:
        kernel32.CloseHandle(token)


def _is_process_handle_elevated(proc_handle: int, *, self_elevated: bool) -> bool:
    """只读检测目标进程是否处于高完整性（管理员）权限。"""
    _, kernel32, advapi32, _ = _configure_win32_prototypes()
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(proc_handle, _TOKEN_QUERY, ctypes.byref(token)):
        return not self_elevated
    try:
        elev = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            token, _TOKEN_ELEVATION, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
        )
        return bool(ok and elev.value)
    finally:
        kernel32.CloseHandle(token)


def _is_allowed_window_candidate(
    proc_name: str,
    title: str,
    *,
    process_names: tuple[str, ...] = DEFAULT_GAME_PROCESS_NAMES,
    title_keywords: tuple[str, ...] = DEFAULT_GAME_TITLE_KEYWORDS,
) -> tuple[bool, bool]:
    """判定窗口是否为合法游戏目标，返回 (是否匹配, 是否命中进程白名单)；拦截浏览器/终端误匹配。"""
    proc_low = proc_name.strip().lower()
    title_low = title.strip().lower()
    if any(ex in title_low for ex in EXCLUDED_TITLE_KEYWORDS):
        return False, False
    if "launcher" in proc_low:
        return False, False
    if proc_low in process_names:
        return True, True
    if proc_low in EXCLUDED_PROCESS_NAMES:
        return False, False
    if title_low and any(kw in title_low for kw in title_keywords):
        return True, False
    return False, False


def _resolve_trusted_relaunch_spec() -> tuple[str, str, str] | None:
    """解析受信任的重启可执行文件、隔离启动参数与锚定工作目录（绝不信任任意 os.getcwd()）。"""
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        params = ""
        cwd_path = exe_path.parent
    else:
        py_path = Path(sys.executable).resolve()
        pythonw = py_path.with_name("pythonw.exe")
        exe_path = pythonw.resolve() if pythonw.exists() else py_path
        # -P 禁止将工作目录加入 sys.path，-s 禁用用户级 site-packages，防范提权模块劫持
        params = "-P -s -m stella_gacha"
        cwd_path = get_app_paths().root_dir.resolve()

    if (
        is_unc_or_device_path(exe_path)
        or is_unc_or_device_path(cwd_path)
        or not exe_path.is_file()
        or not cwd_path.is_dir()
    ):
        return None
    return str(exe_path), params, str(cwd_path)


def _relaunch_with_verb(verb: str) -> bool:
    """使用 Win32 ShellExecuteW 以指定操作动词在受信任目录中重启当前桌面进程。"""
    if sys.platform != "win32":
        return False
    try:
        _, _, _, shell32 = _configure_win32_prototypes()
    except CollectorError:
        return False

    spec = _resolve_trusted_relaunch_spec()
    if spec is None:
        return False
    exe, params, cwd = spec

    ret = int(shell32.ShellExecuteW(None, verb, exe, params, cwd, _SW_SHOWNORMAL))
    return ret > 32


def relaunch_as_administrator() -> bool:
    """通过 Windows 官方 UAC 提权提示（ShellExecuteW runas）以管理员权限重启分析仪。"""
    return _relaunch_with_verb("runas")


def relaunch_current_process() -> bool:
    """按当前权限原样重启分析仪（用于立即应用 Qt 原生高分屏缩放）。"""
    return _relaunch_with_verb("open")


def _query_process_info(kernel32: Any, pid: int, *, self_elevated: bool) -> tuple[str, bool]:
    """只读查询进程可执行文件基名及提权状态（不打开进程内存读写权限）。"""
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return "", (not self_elevated)
    try:
        buf_len = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len))
        name = Path(buf.value).name.lower() if ok else ""
        elevated = _is_process_handle_elevated(int(handle), self_elevated=self_elevated)
        return name, elevated
    finally:
        kernel32.CloseHandle(handle)


def _get_client_rect_screen(user32: Any, hwnd: int) -> tuple[int, int, int, int] | None:
    rect = _RECT()
    if not user32.GetClientRect(int(hwnd), ctypes.byref(rect)):
        return None
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w <= 0 or h <= 0:
        return None
    top_left = _POINT(int(rect.left), int(rect.top))
    bottom_right = _POINT(int(rect.right), int(rect.bottom))
    if not user32.ClientToScreen(int(hwnd), ctypes.byref(top_left)):
        return None
    if not user32.ClientToScreen(int(hwnd), ctypes.byref(bottom_right)):
        return None
    return (int(top_left.x), int(top_left.y), int(bottom_right.x), int(bottom_right.y))


def _capture_via_print_window(hwnd: int, width: int, height: int) -> Image.Image | None:
    """当 DWM 截屏遇到黑屏时回退尝试 Win32 PrintWindow（全程释放 GDI 句柄）。"""
    try:
        import win32gui
        import win32ui
    except ImportError:
        return None

    user32, _, _, _ = _configure_win32_prototypes()
    hwnd_dc = None
    mfc_dc = None
    save_dc = None
    bitmap = None
    try:
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        ok = user32.PrintWindow(int(hwnd), int(save_dc.GetSafeHdc()), _PW_RENDERFULLCONTENT)
        if not ok:
            return None
        bmp_info = bitmap.GetInfo()
        bmp_bytes = bitmap.GetBitmapBits(True)
        img = Image.frombuffer(
            "RGB",
            (int(bmp_info["bmWidth"]), int(bmp_info["bmHeight"])),
            bmp_bytes,
            "raw",
            "BGRX",
            0,
            1,
        )
        return img.copy()
    except Exception:
        return None
    finally:
        with contextlib.suppress(Exception):
            if bitmap is not None:
                win32gui.DeleteObject(bitmap.GetHandle())
        with contextlib.suppress(Exception):
            if save_dc is not None:
                save_dc.DeleteDC()
        with contextlib.suppress(Exception):
            if mfc_dc is not None:
                mfc_dc.DeleteDC()
        with contextlib.suppress(Exception):
            if hwnd_dc is not None:
                win32gui.ReleaseDC(hwnd, hwnd_dc)


class Win32WindowController:
    """Windows 实机窗口定位、客户区截屏与 Unity 兼容翻页点击实现。"""

    def __init__(
        self,
        *,
        process_names: tuple[str, ...] = DEFAULT_GAME_PROCESS_NAMES,
        title_keywords: tuple[str, ...] = DEFAULT_GAME_TITLE_KEYWORDS,
    ) -> None:
        self._process_names = tuple(p.lower() for p in process_names)
        self._title_keywords = tuple(k.lower() for k in title_keywords)

    def is_self_elevated(self) -> bool:
        return is_current_process_elevated()

    def find_window(self) -> GameWindowInfo | None:
        """定位当前运行的《星塔旅人》游戏主窗口（优先按进程名 xtlr.exe 匹配）。"""
        user32, kernel32, _, _ = _configure_win32_prototypes()
        self_elev = self.is_self_elevated()
        candidates: list[tuple[int, GameWindowInfo]] = []

        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            title_len = int(user32.GetWindowTextLengthW(hwnd))
            title_buf = ctypes.create_unicode_buffer(title_len + 1)
            if title_len > 0:
                user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
            title = title_buf.value.strip()
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            proc_name, proc_elevated = _query_process_info(
                kernel32, int(pid.value), self_elevated=self_elev
            )

            matched, proc_match = _is_allowed_window_candidate(
                proc_name,
                title,
                process_names=self._process_names,
                title_keywords=self._title_keywords,
            )
            if not matched:
                return True
            is_iconic = bool(user32.IsIconic(hwnd))
            rect = (
                (0, 0, 0, 0)
                if is_iconic
                else (_get_client_rect_screen(user32, hwnd) or (0, 0, 0, 0))
            )
            w = rect[2] - rect[0]
            h = rect[3] - rect[1]
            if not is_iconic and (w < 480 or h < 270):
                return True

            priority = (0 if proc_match else 10) + (0 if not is_iconic else 2)
            info = GameWindowInfo(
                hwnd=int(hwnd),
                pid=int(pid.value),
                process_name=proc_name,
                title=title or proc_name,
                client_rect=rect,
                is_elevated=proc_elevated,
            )
            candidates.append((priority, info))
            return True

        cb = enum_proc_type(_callback)
        user32.EnumWindows(cb, 0)
        if not candidates:
            return None
        candidates.sort(key=lambda pair: (pair[0], -(pair[1].width * pair[1].height)))
        return candidates[0][1]

    def activate_window(self, hwnd: int, *, settle_sec: float = 0.25) -> None:
        """恢复最小化并将游戏窗口可靠置前（跨线程安全附着输入焦点并及时解除）。"""
        user32, kernel32, _, _ = _configure_win32_prototypes()
        if not user32.IsWindow(int(hwnd)):
            raise CollectorError("目标游戏窗口已关闭，请先启动《星塔旅人》。")
        if user32.IsIconic(int(hwnd)):
            user32.ShowWindow(int(hwnd), _SW_RESTORE)
            time.sleep(0.18)

        user32.BringWindowToTop(int(hwnd))
        user32.SetForegroundWindow(int(hwnd))

        if int(user32.GetForegroundWindow() or 0) != int(hwnd):
            fg_hwnd = int(user32.GetForegroundWindow() or 0)
            cur_tid = int(kernel32.GetCurrentThreadId())
            fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
            target_tid = int(user32.GetWindowThreadProcessId(int(hwnd), None))
            attached_fg = False
            attached_target = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                if target_tid and target_tid != cur_tid:
                    attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
                user32.BringWindowToTop(int(hwnd))
                user32.SetForegroundWindow(int(hwnd))
            finally:
                if attached_target:
                    user32.AttachThreadInput(cur_tid, target_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)

        if settle_sec > 0:
            time.sleep(settle_sec)

    def capture_client(self, hwnd: int) -> Image.Image:
        """截取游戏窗口客户区 RGB 画面（支持多显示器与高 DPI 物理像素坐标）。"""
        user32, _, _, _ = _configure_win32_prototypes()
        if not user32.IsWindow(int(hwnd)):
            raise CollectorError("目标游戏窗口已关闭，无法继续截取画面。")
        if user32.IsIconic(int(hwnd)):
            raise CollectorError("游戏窗口处于最小化状态，请恢复窗口后再执行画面识别。")

        rect = _get_client_rect_screen(user32, hwnd)
        if rect is None:
            raise CollectorError("无法获取游戏窗口客户区尺寸。")
        left, top, right, bottom = rect
        width = right - left
        height = bottom - top
        if width < 320 or height < 200:
            raise CollectorError(f"游戏窗口尺寸过小（{width}x{height}），无法识别招募记录。")

        img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")
        if float(np.asarray(img, dtype=np.float32).mean()) < 2.0:
            fallback = _capture_via_print_window(hwnd, width, height)
            if (
                fallback is not None
                and float(np.asarray(fallback, dtype=np.float32).mean()) >= 2.0
            ):
                return fallback
            raise CollectorError(
                "截取到的游戏画面为纯黑，请将《星塔旅人》切换为「窗口化」或「无边框窗口」后重试。"
            )
        return img

    def click_normalized(self, hwnd: int, norm_x: float, norm_y: float) -> tuple[int, int]:
        """在游戏客户区指定归一化坐标处发送兼容 Unity 帧循环的标准左键单击。"""
        user32, _, _, _ = _configure_win32_prototypes()
        rect = _get_client_rect_screen(user32, hwnd)
        if rect is None:
            raise CollectorError("无法定位游戏窗口坐标，翻页点击已中止。")
        left, top, right, bottom = rect
        sx = round(left + max(0.0, min(1.0, norm_x)) * (right - left))
        sy = round(top + max(0.0, min(1.0, norm_y)) * (bottom - top))

        # 精确落位 + 1px 相对微动唤醒 Unity EventSystem 悬停态（避免多屏绝对坐标偏差）
        user32.SetCursorPos(sx, sy)
        jiggle_a = _INPUT(type=_INPUT_MOUSE)
        jiggle_a.union.mi = _MOUSEINPUT(1, 0, 0, _MOUSEEVENTF_MOVE, 0, 0)
        jiggle_b = _INPUT(type=_INPUT_MOUSE)
        jiggle_b.union.mi = _MOUSEINPUT(-1, 0, 0, _MOUSEEVENTF_MOVE, 0, 0)
        sent_m1 = int(user32.SendInput(1, ctypes.byref(jiggle_a), ctypes.sizeof(_INPUT)))
        sent_m2 = int(user32.SendInput(1, ctypes.byref(jiggle_b), ctypes.sizeof(_INPUT)))
        user32.SetCursorPos(sx, sy)
        time.sleep(0.04)

        # 发送左键按下前再次复核前景窗口句柄，消除 40ms 悬停期间焦点被弹窗抢占的 TOCTOU 误点风险
        fg_now = int(user32.GetForegroundWindow() or 0)
        if fg_now != int(hwnd):
            raise SyncCancelledError("点击前检测到游戏窗口失去焦点，已安全中止自动翻页。")

        down = _INPUT(type=_INPUT_MOUSE)
        down.union.mi = _MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTDOWN, 0, 0)
        up = _INPUT(type=_INPUT_MOUSE)
        up.union.mi = _MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTUP, 0, 0)

        sent_down = int(user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT)))
        # 按住 60ms 跨越多个 Unity 渲染帧，兼顾 30/60fps 可靠触发与翻页速度
        time.sleep(0.06)
        sent_up = int(user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT)))

        if sent_m1 == 0 or sent_m2 == 0 or sent_down == 0 or sent_up == 0:
            raise CollectorError(
                "Windows 权限隔离（UIPI）拦截了翻页点击事件："
                "请点击「以管理员重启」后再试，或直接改用免管理员的「手动翻页监听连扫」。"
            )
        return (sx, sy)

    def get_cursor_pos(self) -> tuple[int, int]:
        user32, _, _, _ = _configure_win32_prototypes()
        pt = _POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return (int(pt.x), int(pt.y))

    def get_foreground_hwnd(self) -> int:
        user32, _, _, _ = _configure_win32_prototypes()
        return int(user32.GetForegroundWindow() or 0)

    def is_escape_pressed(self) -> bool:
        user32, _, _, _ = _configure_win32_prototypes()
        return bool(int(user32.GetAsyncKeyState(_VK_ESCAPE)) & 0x8000)
