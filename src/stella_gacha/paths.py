"""路径解析工具，统一兼容源码开发态与 PyInstaller 打包冻结态。"""

from __future__ import annotations

import contextlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

DATA_DIR_ENV_VAR = "STELLA_GACHA_DATA_DIR"
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


def is_unc_or_device_path(raw: str | Path) -> bool:
    """判定路径是否为 Windows UNC 网络路径、设备路径或 file: URI（防范出站 SMB 认证外泄）。"""
    cleaned = str(raw).strip()
    if not cleaned:
        return False
    return cleaned.lower().startswith(("\\\\", "//", "file:"))


def sanitize_filename_token(raw: str, *, fallback: str = "account", max_len: int = 48) -> str:
    """将 UID 等外部标识清洗为安全文件名片段，仅保留 [A-Za-z0-9_-] 防止路径穿越。"""
    cleaned = _SAFE_FILENAME_RE.sub("_", raw.strip()).strip("_-")
    if not cleaned:
        return fallback
    return cleaned[:max_len]


def restrict_path_to_current_user(path: Path) -> None:
    """将敏感文件/目录权限限制为仅当前用户访问（POSIX chmod + Win32 DACL，跳过符号链接）。"""
    if path.is_symlink() or not path.exists():
        return
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        return

    # Windows 下若已安装 pywin32，则通过原生 Win32 API 设置受保护 DACL（仅当前用户 + SYSTEM）
    with contextlib.suppress(Exception):
        import ntsecuritycon
        import win32api
        import win32security

        user_name = win32api.GetUserNameEx(win32api.NameSamCompatible)
        user_sid, _, _ = win32security.LookupAccountName(None, user_name)
        system_sid = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)

        dacl = win32security.ACL()
        flags = (
            win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
            if path.is_dir()
            else 0
        )
        dacl.AddAccessAllowedAceEx(
            win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, user_sid
        )
        dacl.AddAccessAllowedAceEx(
            win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, system_sid
        )

        sd = win32security.SECURITY_DESCRIPTOR()
        sd.SetSecurityDescriptorDacl(1, dacl, 0)
        sd.SetSecurityDescriptorControl(
            win32security.SE_DACL_PROTECTED,
            win32security.SE_DACL_PROTECTED,
        )
        win32security.SetFileSecurity(
            str(path), win32security.DACL_SECURITY_INFORMATION, sd
        )


@dataclass(frozen=True, slots=True)
class AppPaths:
    """应用运行所需的全部目录与核心文件路径。"""

    root_dir: Path
    configs_dir: Path
    assets_dir: Path
    data_dir: Path
    config_overrides_dir: Path
    exports_dir: Path
    db_path: Path

    @property
    def bundled_icons_dir(self) -> Path:
        """随程序分发的内置角色/秘纹图标目录。"""
        return self.assets_dir / "icons" / "items"

    @property
    def user_icons_dir(self) -> Path:
        """用户可自定义覆盖/补充的角色与秘纹图标目录。"""
        return self.data_dir / "icons" / "items"

    def ensure_user_dirs(self) -> None:
        """确保可写的用户数据目录存在并收紧全部用户私有目录 ACL 权限。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_overrides_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        restrict_path_to_current_user(self.data_dir)
        restrict_path_to_current_user(self.config_overrides_dir)
        restrict_path_to_current_user(self.exports_dir)


def _detect_bundle_root() -> Path:
    """定位随程序分发的只读资源根目录（configs / assets）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and isinstance(meipass, str):
        return Path(meipass).resolve()
    # src/stella_gacha/paths.py -> 项目根目录
    return Path(__file__).resolve().parents[2]


def _is_dir_writable(directory: Path) -> bool:
    """安全探测目标目录（或待建 data 子目录）是否对当前用户可写。"""
    probe_dir = directory if directory.exists() else directory.parent
    if not probe_dir.exists() or probe_dir.is_symlink():
        return False
    probe_file = probe_dir / f".stella_write_probe_{os.getpid()}"
    try:
        probe_file.write_bytes(b"")
        probe_file.unlink(missing_ok=True)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            probe_file.unlink(missing_ok=True)
        return False


def _detect_default_data_dir(bundle_root: Path) -> Path:
    """定位默认可写数据目录（支持本地环境变量覆盖；冻结态若安装目录只读则回退至 LocalAppData）。"""
    env_override = os.environ.get(DATA_DIR_ENV_VAR)
    if env_override and not is_unc_or_device_path(env_override):
        return Path(env_override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        portable_data = exe_dir / "data"
        if _is_dir_writable(portable_data):
            return portable_data
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data and not is_unc_or_device_path(local_app_data):
            return Path(local_app_data).resolve() / "StellaSora-Gacha-Analyzer" / "data"
        return Path.home().resolve() / ".stella_gacha" / "data"
    return bundle_root / "data"


def get_app_paths(
    *,
    root_dir: Path | None = None,
    data_dir: Path | None = None,
) -> AppPaths:
    """构造应用路径集合。"""
    resolved_root = root_dir.resolve() if root_dir is not None else _detect_bundle_root()
    resolved_data = (
        data_dir.resolve() if data_dir is not None else _detect_default_data_dir(resolved_root)
    )
    return AppPaths(
        root_dir=resolved_root,
        configs_dir=resolved_root / "configs",
        assets_dir=resolved_root / "assets",
        data_dir=resolved_data,
        config_overrides_dir=resolved_data / "config_overrides",
        exports_dir=resolved_data / "exports",
        db_path=resolved_data / "stella_gacha.db",
    )
