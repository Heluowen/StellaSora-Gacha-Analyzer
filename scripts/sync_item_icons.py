"""开发者离线维护脚本：从星塔旅人 WIKI 同步全量旅人/秘纹词典与 128x128 高清图标。

仅在开发/发布准备阶段手动执行；客户端主程序运行期保持 100% 纯本地零联网。

用法：
    .\\.venv\\Scripts\\python.exe scripts/sync_item_icons.py
"""

from __future__ import annotations

import html as html_lib
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

ROOT_DIR = Path(__file__).resolve().parents[1]
ITEMS_JSON = ROOT_DIR / "configs" / "items.json"
ICONS_DIR = ROOT_DIR / "assets" / "icons" / "items"
ICON_SIZE = 128

WIKI_API = "https://www.xtlrwiki.cc/api.php"
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

_CARD_RE = re.compile(
    r'class="(?:character|rune)-card"[^>]*data-character="([^"]+)"'
    r'[^>]*data-star="(\d+)"[^>]*data-element="([^"]*)"'
    r'.*?<div class="(?:character|rune)-avatar"><img src="([^"]+)"',
    re.S,
)
_NUMERIC_ID_RE = re.compile(r"_(\d+)\.(?:png|webp|jpg|jpeg)$", re.I)

# 已知常驻五星旅人（其余 5★ 默认标记 is_limited=True）
STANDARD_5STAR_TREKKERS: frozenset[str] = frozenset(
    {"千都世", "苍兰", "雾语", "赤霞", "花原", "密涅瓦", "菜叶", "格芮"}
)

# WIKI 命名与既有词典规范名的显式桥接别名
WIKI_NAME_BRIDGE: dict[str, str] = {
    "菈露（圣夜）": "圣夜菈露",
    "鹿鸣": "鸣鹿",
}

# WIKI 表格暂未挂出但静态 CDN 已就位的最新版本五星秘纹
EXTRA_LATEST_ITEMS: tuple[tuple[dict[str, object], str], ...] = (
    (
        {
            "id": "dc_guiding_morning_star",
            "name": "指引前路的启明星",
            "aliases": ["指引前路的启明", "指引前路的启"],
            "item_type": "disc",
            "rarity": 5,
            "is_limited": True,
        },
        "https://ncnwiki-static.xtlrwiki.cc/Icon/Outfit/outfit_4066.png",
    ),
    (
        {
            "id": "dc_enjoy_it",
            "name": "乐在其中",
            "aliases": ["樂在其中"],
            "item_type": "disc",
            "rarity": 5,
            "is_limited": True,
        },
        "https://ncnwiki-static.xtlrwiki.cc/Icon/Outfit/outfit_4070.png",
    ),
)


@dataclass(frozen=True)
class WikiEntry:
    name: str
    item_type: str  # "trekker" | "disc"
    rarity: int
    image_url: str


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _norm_key(name: str) -> str:
    text = name.strip().replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", "", text).lower()


def _auto_aliases(name: str) -> list[str]:
    aliases: list[str] = []
    if "（" in name or "）" in name:
        half = name.replace("（", "(").replace("）", ")")
        aliases.append(half)
        # 兼容 OCR 偶发漏识右括号
        if half.endswith(")"):
            aliases.append(half[:-1])
    return aliases


def _fetch_wiki_catalog(page_title: str, item_type: str) -> list[WikiEntry]:
    url = f"{WIKI_API}?" + urllib.parse.urlencode(
        {"action": "parse", "page": page_title, "prop": "text", "format": "json"}
    )
    req = urllib.request.Request(url, headers=HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    raw_html = str(payload["parse"]["text"]["*"])
    entries: list[WikiEntry] = []
    seen: set[str] = set()
    for raw_name, star_s, _elem, img_url in _CARD_RE.findall(raw_html):
        name = html_lib.unescape(raw_name).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        entries.append(
            WikiEntry(
                name=name,
                item_type=item_type,
                rarity=int(star_s),
                image_url=html_lib.unescape(img_url).strip(),
            )
        )
    return entries


def _download_and_save_icon(
    item_id: str, url: str, dest: Path, *, force: bool = False
) -> tuple[str, int]:
    if not force and dest.is_file() and dest.stat().st_size > 100:
        return item_id, dest.stat().st_size
    last_exc: Exception | None = None
    raw = b""
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers=HTTP_HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            break
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5 * (attempt + 1))
    else:
        assert last_exc is not None
        raise last_exc
    with Image.open(io.BytesIO(raw)) as img:
        rgba = img.convert("RGBA")
        # 居中裁为正方形后再 LANCZOS 缩放到 128x128
        side = min(rgba.width, rgba.height)
        left = (rgba.width - side) // 2
        top = (rgba.height - side) // 2
        cropped = rgba.crop((left, top, left + side, top + side))
        resized = cropped.resize((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
        dest.parent.mkdir(parents=True, exist_ok=True)
        resized.save(dest, format="PNG", optimize=True)
    return item_id, dest.stat().st_size


def main() -> int:
    _configure_utf8_stdio()
    ICONS_DIR.mkdir(parents=True, exist_ok=True)

    doc = json.loads(ITEMS_JSON.read_text(encoding="utf-8"))
    items: list[dict[str, object]] = list(doc.get("items", []))

    # 建立既有词典索引：(item_type, normalized_name_or_alias) -> item dict
    lookup: dict[tuple[str, str], dict[str, object]] = {}
    used_ids: set[str] = set()
    for item in items:
        item_id = str(item["id"])
        itype = str(item["item_type"])
        used_ids.add(item_id)
        lookup[(itype, _norm_key(str(item["name"])))] = item
        for al in item.get("aliases", []):  # type: ignore[union-attr]
            lookup[(itype, _norm_key(str(al)))] = item

    trekkers = _fetch_wiki_catalog("旅人图鉴", "trekker")
    discs = _fetch_wiki_catalog("秘纹图鉴", "disc")
    wiki_entries = [*trekkers, *discs]
    print(f"已获取 WIKI 图鉴：旅人 {len(trekkers)} 名，秘纹 {len(discs)} 张。")

    download_tasks: list[tuple[str, str, Path]] = []
    added_count = 0

    for entry in wiki_entries:
        bridged = WIKI_NAME_BRIDGE.get(entry.name, entry.name)
        matched = lookup.get((entry.item_type, _norm_key(entry.name))) or lookup.get(
            (entry.item_type, _norm_key(bridged))
        )
        if matched is not None:
            item_id = str(matched["id"])
            aliases = list(matched.get("aliases", []))  # type: ignore[arg-type]
            existing_norms = {
                _norm_key(str(matched["name"])),
                *(_norm_key(str(a)) for a in aliases),
            }
            for extra_al in [entry.name, *_auto_aliases(entry.name)]:
                if _norm_key(extra_al) not in existing_norms:
                    aliases.append(extra_al)
                    existing_norms.add(_norm_key(extra_al))
            matched["aliases"] = aliases
        else:
            prefix = "tk" if entry.item_type == "trekker" else "dc"
            num_m = _NUMERIC_ID_RE.search(entry.image_url)
            suffix = num_m.group(1) if num_m else str(len(items) + 1)
            item_id = f"{prefix}_{suffix}"
            while item_id in used_ids:
                item_id += "_x"
            used_ids.add(item_id)
            is_limited = (
                entry.rarity == 5 and entry.name not in STANDARD_5STAR_TREKKERS
                if entry.item_type == "trekker"
                else entry.rarity == 5
            )
            new_item: dict[str, object] = {
                "id": item_id,
                "name": entry.name,
                "aliases": _auto_aliases(entry.name),
                "item_type": entry.item_type,
                "rarity": entry.rarity,
                "is_limited": is_limited,
            }
            items.append(new_item)
            lookup[(entry.item_type, _norm_key(entry.name))] = new_item
            added_count += 1

        download_tasks.append((item_id, entry.image_url, ICONS_DIR / f"{item_id}.png"))

    # 补充最新版本词条（若尚未存在）并同步下载其 CDN 图标
    existing_dl_ids = {iid for iid, _, _ in download_tasks}
    for extra, extra_url in EXTRA_LATEST_ITEMS:
        itype = str(extra["item_type"])
        key = (itype, _norm_key(str(extra["name"])))
        extra_id = str(extra["id"])
        if key not in lookup and extra_id not in used_ids:
            items.append(dict(extra))
            used_ids.add(extra_id)
            added_count += 1
        target_id = str(lookup[key]["id"]) if key in lookup else extra_id
        if extra_url and target_id not in existing_dl_ids:
            download_tasks.append((target_id, extra_url, ICONS_DIR / f"{target_id}.png"))
            existing_dl_ids.add(target_id)

    # 按类别（trekker -> disc）与星级降序整洁排序
    items.sort(
        key=lambda x: (
            0 if x["item_type"] == "trekker" else 1,
            -int(x["rarity"]),  # type: ignore[arg-type]
            str(x["id"]),
        )
    )

    # 写回 configs/items.json（保持清晰单行每条格式）
    lines = ['{', '  "schema_version": "1.0",', '  "items": [']
    for idx, item in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append("    " + json.dumps(item, ensure_ascii=False) + comma)
    lines.append("  ]")
    lines.append("}")
    ITEMS_JSON.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 并发下载并保存 128x128 高清 PNG 图标（已存在且有效时跳过，避免触发限流）
    force = "--force" in sys.argv[1:]
    ok_count = 0
    total_bytes = 0
    failures: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            pool.submit(_download_and_save_icon, iid, url, dest, force=force): (iid, url)
            for iid, url, dest in download_tasks
        }
        for fut in as_completed(futs):
            iid, url = futs[fut]
            try:
                _, size = fut.result()
                ok_count += 1
                total_bytes += size
            except Exception as exc:
                failures.append((iid, f"{url} -> {exc}"))

    print(
        f"词典同步完成：总条目 {len(items)}（新增 {added_count}）；"
        f"成功写入图标 {ok_count}/{len(download_tasks)} 个"
        f"（总计 {total_bytes / (1024 * 1024):.2f} MB）。"
    )
    if failures:
        print(f"失败 {len(failures)} 项：")
        for iid, msg in failures[:10]:
            print(" ", iid, msg)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
