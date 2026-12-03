"""本地游戏日志/WebView 缓存流式只读解析、明文抽卡链接提取（HTTPS+域名白名单）与全段脱敏。"""

from __future__ import annotations

import contextlib
import glob
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel

from stella_gacha.collectors.base import CacheNotFoundError, CollectorError
from stella_gacha.models.schema import (
    ApiProfileConfig,
    UrlExtractionConfig,
    is_host_in_allowlist,
    is_unc_or_device_path,
)
from stella_gacha.paths import restrict_path_to_current_user

MAX_CACHE_FILE_BYTES = 128 * 1024 * 1024  # 128 MB 本地缓存单文件上限（防 DoS）
STREAM_CHUNK_BYTES = 1024 * 1024  # 1 MB 流式读取块
STREAM_OVERLAP_BYTES = 4096  # 4 KB 跨块拼接窗口，防 URL 被截断

_JWT_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}$")
_HIGH_ENTROPY_TOKEN_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9_~-]{24,}$")


class ExtractedUrlResult(BaseModel):
    """从本地缓存成功提取到的抽卡链接信息（原始链接仅限内存短暂使用）。"""

    url: str
    masked_url: str
    source_file: Path
    matched_count: int


def _mask_secret_value(val: str) -> str:
    tail = val[-4:] if len(val) > 4 else ""
    return f"****{tail}"


def _mask_query_string(query: str, sensitive_lower: set[str]) -> str:
    if not query:
        return ""
    masked_pairs: list[tuple[str, str]] = []
    for key, val in parse_qsl(query, keep_blank_values=True):
        if key.lower() in sensitive_lower and val:
            masked_pairs.append((key, _mask_secret_value(val)))
        else:
            masked_pairs.append((key, val))
    return urlencode(masked_pairs, safe="*")


def _mask_path_segments(path: str, sensitive_lower: set[str]) -> str:
    """对 URL path 段中可能包含的凭据（/token/<val>、/authkey=<val>、JWT、高熵令牌）进行打码。"""
    if not path:
        return ""
    segments = path.split("/")
    masked: list[str] = []
    mask_next = False
    for seg in segments:
        if mask_next and seg:
            masked.append(_mask_secret_value(seg))
            mask_next = False
            continue

        low = seg.lower()
        if low in sensitive_lower:
            masked.append(seg)
            mask_next = True
            continue

        # 命中 key=val 或 key:val 形态的 path 段
        replaced = False
        for sep in ("=", ":"):
            if sep in seg:
                k, v = seg.split(sep, 1)
                if k.lower() in sensitive_lower and v:
                    masked.append(f"{k}{sep}{_mask_secret_value(v)}")
                    replaced = True
                    break
        if replaced:
            continue

        # 命中 JWT 或长高熵令牌段
        if _JWT_SEGMENT_RE.match(seg) or _HIGH_ENTROPY_TOKEN_RE.match(seg):
            masked.append(_mask_secret_value(seg))
            continue

        masked.append(seg)
    return "/".join(masked)


def mask_sensitive_url(url: str, sensitive_params: Sequence[str]) -> str:
    """对 URL 中的 query 参数、path 段凭据以及 fragment 哈希参数做全链路打码脱敏。"""
    sensitive_lower = {p.lower() for p in sensitive_params}
    parsed = urlsplit(url.strip())
    masked_path = _mask_path_segments(parsed.path, sensitive_lower)
    masked_query = _mask_query_string(parsed.query, sensitive_lower)

    masked_frag = ""
    if parsed.fragment:
        if "?" in parsed.fragment:
            frag_path, frag_query = parsed.fragment.split("?", 1)
            masked_frag = (
                f"{_mask_path_segments(frag_path, sensitive_lower)}?"
                f"{_mask_query_string(frag_query, sensitive_lower)}"
            )
        else:
            masked_frag = _mask_path_segments(parsed.fragment, sensitive_lower)

    return urlunsplit((parsed.scheme, parsed.netloc, masked_path, masked_query, masked_frag))


def normalize_and_validate_url(url: str, cfg: UrlExtractionConfig) -> str:
    """严格校验抽卡链接：默认强制 HTTPS、禁止内嵌凭据、校验官方域名白名单与鉴权参数。"""
    cleaned = url.strip().strip("\"'<>")
    parsed = urlsplit(cleaned)

    if parsed.scheme == "http" and not cfg.allow_insecure_http:
        raise ValueError(
            "安全策略拒绝 http:// 明文抽卡链接，防止 authkey 被中间人窃取（仅允许 https://）"
        )
    allowed_schemes = ("https", "http") if cfg.allow_insecure_http else ("https",)
    if parsed.scheme not in allowed_schemes or not parsed.netloc:
        raise ValueError("链接缺少有效的 https:// 协议头或主机域名")
    if parsed.username or parsed.password:
        raise ValueError("抽卡链接不允许携带内嵌用户名或密码")

    hostname = parsed.hostname or ""
    if not is_host_in_allowlist(hostname, cfg.allowed_hosts):
        raise ValueError(
            f"安全拦截：目标主机 {hostname!r} 不在官方允许白名单内（防止凭据外泄至第三方主机）"
        )

    query_map = dict(parse_qsl(parsed.query, keep_blank_values=False))
    query_keys_lower = {k.lower() for k in query_map}
    expected_auth = {p.lower() for p in cfg.auth_query_params}
    if not (query_keys_lower & expected_auth):
        raise ValueError(
            f"链接中未包含任何有效鉴权参数（期望包含 {cfg.auth_query_params} 之一）"
        )

    if cfg.api_endpoint_override:
        override_parsed = urlsplit(cfg.api_endpoint_override.strip())
        override_host = override_parsed.hostname or ""
        if override_parsed.scheme not in allowed_schemes:
            raise ValueError("api_endpoint_override 仅允许使用 https:// 协议")
        if not is_host_in_allowlist(override_host, cfg.allowed_hosts):
            raise ValueError(
                f"安全拦截：覆盖端点主机 {override_host!r} 不在允许白名单内"
            )
        return urlunsplit(
            (
                override_parsed.scheme,
                override_parsed.netloc,
                override_parsed.path or parsed.path,
                parsed.query,
                "",
            )
        )

    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _secure_wipe_and_unlink(path: Path) -> None:
    """覆写清零临时文件后再删除，避免含 authkey 的临时副本残留于磁盘。"""
    if not path.exists():
        return
    with contextlib.suppress(OSError):
        size = path.stat().st_size
        if size > 0:
            zero_block = b"\x00" * min(size, 65_536)
            with path.open("r+b") as fp:
                remaining = size
                while remaining > 0:
                    chunk = zero_block if remaining >= len(zero_block) else b"\x00" * remaining
                    fp.write(chunk)
                    remaining -= len(chunk)
                fp.flush()
                os.fsync(fp.fileno())
    with contextlib.suppress(OSError):
        path.unlink()


def _read_locked_win32_bytes(path: Path, *, max_bytes: int) -> bytes | None:
    """Windows 下通过 Win32 CreateFile 共享标志直接读取被占用的缓存，不落盘。"""
    if os.name != "nt":
        return None
    try:
        import pywintypes
        import win32file
    except ImportError:
        return None

    share_flags = (
        win32file.FILE_SHARE_READ
        | win32file.FILE_SHARE_WRITE
        | win32file.FILE_SHARE_DELETE
    )
    handle = None
    try:
        handle = win32file.CreateFile(
            str(path),
            win32file.GENERIC_READ,
            share_flags,
            None,
            win32file.OPEN_EXISTING,
            win32file.FILE_ATTRIBUTE_NORMAL,
            None,
        )
        chunks: list[bytes] = []
        total = 0
        while total < max_bytes:
            to_read = min(STREAM_CHUNK_BYTES, max_bytes - total)
            _, data = win32file.ReadFile(handle, to_read)
            if not data:
                break
            chunk_bytes = bytes(data)
            chunks.append(chunk_bytes)
            total += len(chunk_bytes)
            if len(chunk_bytes) < to_read:
                break
        return b"".join(chunks)
    except pywintypes.error as exc:
        raise OSError(f"Win32 共享读取失败: {exc}") from exc
    finally:
        if handle is not None:
            with contextlib.suppress(Exception):
                win32file.CloseHandle(handle)


def safe_read_locked_file(path: Path, *, max_bytes: int = MAX_CACHE_FILE_BYTES) -> bytes:
    """带大小上限的只读读取：优先内存直读，Windows 锁冲突时改用 Win32 共享读（仍不落盘）。"""
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"缓存文件不存在: {path}")
    file_size = path.stat().st_size
    if file_size > max_bytes:
        raise CollectorError(
            f"缓存文件 {path.name} 体积过大（{file_size // (1024 * 1024)} MB），"
            f"超过安全上限 {max_bytes // (1024 * 1024)} MB。"
        )

    try:
        with path.open("rb") as fp:
            return fp.read(max_bytes)
    except OSError:
        win32_bytes = _read_locked_win32_bytes(path, max_bytes=max_bytes)
        if win32_bytes is not None:
            return win32_bytes
        # 非 Windows 或未安装 pywin32 时的最后兜底：受限私密目录临时副本 + 覆写清零删除
        priv_dir = Path(tempfile.mkdtemp(prefix="ss_priv_"))
        restrict_path_to_current_user(priv_dir)
        tmp_path = priv_dir / "cache.bin"
        try:
            with path.open("rb") as src_fp, tmp_path.open("wb") as dst_fp:
                total = 0
                while True:
                    chunk = src_fp.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise CollectorError("缓存文件超出安全体积上限")
                    dst_fp.write(chunk)
            return tmp_path.read_bytes()
        finally:
            _secure_wipe_and_unlink(tmp_path)
            with contextlib.suppress(OSError):
                priv_dir.rmdir()


def extract_urls_from_bytes(data: bytes, cfg: UrlExtractionConfig) -> list[str]:
    """从二进制 WebView 缓存块（如 Chromium data_2）或文本日志中提取全部白名单有效链接。"""
    if not data:
        return []

    pattern = re.compile(cfg.url_pattern)
    text = data.decode("latin-1", errors="ignore")

    valid_urls: list[str] = []
    chunks = re.split(r"[\x00\r\n]+|1/0/", text)
    for chunk in chunks:
        if "http" not in chunk:
            continue
        for match in pattern.finditer(chunk):
            candidate = match.group(0)
            try:
                normalized = normalize_and_validate_url(candidate, cfg)
            except ValueError:
                continue
            valid_urls.append(normalized)
    return valid_urls


def stream_extract_urls_from_file(
    path: Path,
    cfg: UrlExtractionConfig,
    *,
    max_bytes: int = MAX_CACHE_FILE_BYTES,
) -> list[str]:
    """分块流式解析缓存文件（不落盘、低内存占用、强制体积上限）。"""
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"缓存文件不存在: {path}")
    file_size = path.stat().st_size
    if file_size > max_bytes:
        raise CollectorError(
            f"缓存文件 {path.name} 体积过大（{file_size // (1024 * 1024)} MB），"
            f"超过安全上限 {max_bytes // (1024 * 1024)} MB。"
        )

    found: list[str] = []
    seen_last: str | None = None
    try:
        with path.open("rb") as fp:
            tail = b""
            bytes_read = 0
            while bytes_read < max_bytes:
                chunk = fp.read(min(STREAM_CHUNK_BYTES, max_bytes - bytes_read))
                if not chunk:
                    break
                bytes_read += len(chunk)
                window = tail + chunk
                for url in extract_urls_from_bytes(window, cfg):
                    if url != seen_last:
                        found.append(url)
                        seen_last = url
                tail = (
                    window[-STREAM_OVERLAP_BYTES:]
                    if len(window) > STREAM_OVERLAP_BYTES
                    else window
                )
        return found
    except OSError:
        # 仅在无法直接流式打开时回退到受限临时文件安全读取
        raw_bytes = safe_read_locked_file(path, max_bytes=max_bytes)
        return extract_urls_from_bytes(raw_bytes, cfg)


def _expand_windows_path(pattern: str) -> str:
    """展开环境变量（%USERPROFILE%、%LOCALAPPDATA% 等）与用户主目录。"""
    return os.path.expanduser(os.path.expandvars(pattern))


class CacheUrlExtractor:
    """《星塔旅人》本地日志/WebView 缓存流式明文链接提取器。"""

    def __init__(self, api_profile: ApiProfileConfig) -> None:
        self.api_profile = api_profile

    def _discover_game_dirs_from_logs(self) -> list[Path]:
        disc = self.api_profile.cache_discovery
        path_re = re.compile(disc.game_path_regex)
        found: list[Path] = []
        seen: set[Path] = set()

        for raw_log in disc.log_files:
            expanded_log = _expand_windows_path(raw_log)
            if is_unc_or_device_path(raw_log) or is_unc_or_device_path(expanded_log):
                continue
            log_path = Path(expanded_log)
            if not log_path.exists() or not log_path.is_file():
                continue
            try:
                if log_path.stat().st_size > 16 * 1024 * 1024:
                    continue
                content = log_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for match in path_re.finditer(content):
                raw_dir = match.group(1).strip().rstrip("\\/")
                if is_unc_or_device_path(raw_dir):
                    continue
                candidate = Path(raw_dir)
                if candidate.is_dir():
                    game_dir = candidate
                elif candidate.parent.is_dir():
                    game_dir = candidate.parent
                else:
                    continue
                if game_dir not in seen:
                    seen.add(game_dir)
                    found.append(game_dir)
        return found

    def discover_cache_files(
        self,
        *,
        custom_game_dir: Path | None = None,
        custom_cache_file: Path | None = None,
    ) -> list[Path]:
        """按优先级探测候选缓存文件，强制目录边界与非 UNC 校验并按最新修改时间排序。"""
        candidates: list[Path] = []
        seen: set[Path] = set()

        def add_file(path: Path, *, must_be_under: Path | None = None) -> None:
            if is_unc_or_device_path(str(path)):
                return
            try:
                resolved = path.resolve()
            except OSError:
                return
            if is_unc_or_device_path(str(resolved)):
                return
            if must_be_under is not None:
                try:
                    if not resolved.is_relative_to(must_be_under.resolve()):
                        return
                except OSError:
                    return
            if resolved.is_file() and resolved not in seen:
                seen.add(resolved)
                candidates.append(resolved)

        if custom_cache_file is not None and not is_unc_or_device_path(str(custom_cache_file)):
            add_file(custom_cache_file)

        disc = self.api_profile.cache_discovery
        game_dirs: list[Path] = []
        if (
            custom_game_dir is not None
            and not is_unc_or_device_path(str(custom_game_dir))
            and custom_game_dir.exists()
        ):
            game_dirs.append(custom_game_dir)
        game_dirs.extend(self._discover_game_dirs_from_logs())

        for gdir in game_dirs:
            for rel_glob in disc.cache_relative_globs:
                for hit in gdir.glob(rel_glob):
                    add_file(hit, must_be_under=gdir)

        for fallback_pattern in disc.fallback_cache_globs:
            expanded = _expand_windows_path(fallback_pattern)
            if is_unc_or_device_path(fallback_pattern) or is_unc_or_device_path(expanded):
                continue
            for hit_str in glob.glob(expanded):
                add_file(Path(hit_str))

        def _safe_mtime(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.0

        candidates.sort(key=_safe_mtime, reverse=True)
        return candidates

    def extract_latest_url(
        self,
        *,
        custom_game_dir: Path | None = None,
        custom_cache_file: Path | None = None,
        max_bytes: int = MAX_CACHE_FILE_BYTES,
    ) -> ExtractedUrlResult:
        """流式扫描候选缓存文件并提取最新一条白名单 HTTPS 招募历史链接。"""
        cache_files = self.discover_cache_files(
            custom_game_dir=custom_game_dir,
            custom_cache_file=custom_cache_file,
        )
        if not cache_files:
            raise CacheNotFoundError(
                "未在默认路径找到《星塔旅人》本地缓存文件。"
                "请先启动游戏并在游戏内打开一次「招募记录」页面，"
                "或在采集中心手动指定游戏安装目录 / 直接粘贴抽卡记录链接。"
            )

        ext_cfg = self.api_profile.url_extraction
        for cache_file in cache_files:
            try:
                urls = stream_extract_urls_from_file(cache_file, ext_cfg, max_bytes=max_bytes)
            except OSError:
                continue
            if urls:
                latest = urls[-1]
                masked = mask_sensitive_url(latest, ext_cfg.sensitive_query_params)
                return ExtractedUrlResult(
                    url=latest,
                    masked_url=masked,
                    source_file=cache_file,
                    matched_count=len(urls),
                )

        raise CacheNotFoundError(
            f"已扫描 {len(cache_files)} 个缓存文件，"
            "但未提取到符合白名单且含有效鉴权参数的 HTTPS 链接。"
            "请在游戏内重新打开「招募记录」并翻阅一页后重试，"
            "或检查 configs/api_profile.json 的 allowed_hosts 与正则配置。"
        )
