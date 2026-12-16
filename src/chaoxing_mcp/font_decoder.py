"""Offline font-cxsecret deobfuscation using fontTools glyph fingerprints."""

import base64
import hashlib
import io
import json
import os
import re
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag
from fontTools.ttLib import TTFont

_FONT_DATA_URI_RE = re.compile(
    r"""data:(?:application/font-ttf|application/x-font-ttf|font/ttf|font/woff|application/font-woff|application/octet-stream)[^'")]*base64,([A-Za-z0-9+/=\s]+)""",
    re.I,
)


def extract_cxsecret_font_bytes(soup: BeautifulSoup) -> bytes | None:
    """Extract base64-encoded TTF/WOFF bytes from embedded font-cxsecret @font-face rules."""
    fallback_css: list[str] = []
    for style in soup.select("style"):
        css = style.get_text()
        if "@font-face" not in css:
            continue
        if "font-cxsecret" in css:
            m = _FONT_DATA_URI_RE.search(css)
            if m:
                try:
                    return base64.b64decode(re.sub(r"\s+", "", m.group(1)), validate=True)
                except ValueError:
                    return None
        fallback_css.append(css)
    for css in fallback_css:
        m = _FONT_DATA_URI_RE.search(css)
        if m:
            try:
                return base64.b64decode(re.sub(r"\s+", "", m.group(1)), validate=True)
            except ValueError:
                return None
    return None


def _extract_glyph_fingerprints(font: TTFont) -> list[tuple[int, str, str]]:
    """Return list of (codepoint, raw_glyf_md5, normalized_contour_sha256) for a TTFont."""
    cmap = font.getBestCmap() or {}
    if not cmap or "glyf" not in font:
        return []

    glyf_table = font["glyf"]
    loca_table = font["loca"] if "loca" in font else None
    has_raw_glyf = (
        loca_table is not None
        and getattr(font, "reader", None) is not None
        and "glyf" in font.reader
    )
    raw_glyf_bytes = font.reader["glyf"] if has_raw_glyf else b""

    results: list[tuple[int, str, str]] = []
    for cp, glyph_name in cmap.items():
        raw_md5 = ""
        if has_raw_glyf:
            try:
                gid = font.getGlyphID(glyph_name)
                start = int(loca_table[gid])
                end = int(loca_table[gid + 1])
                if end > start:
                    raw_md5 = hashlib.md5(raw_glyf_bytes[start:end]).hexdigest()
            except Exception:
                raw_md5 = ""

        contour_sha = ""
        try:
            glyph = glyf_table[glyph_name]
            if getattr(glyph, "numberOfContours", 0) != 0:
                coords, end_pts, flags = glyph.getCoordinates(glyf_table)
                coord_list = [(int(x), int(y)) for x, y in coords]
                flag_list = [int(f) & 1 for f in flags]
                payload = f"{len(end_pts)}:{list(end_pts)}:{coord_list}:{flag_list}"
                contour_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
        except Exception:
            contour_sha = ""

        if raw_md5 or contour_sha:
            results.append((int(cp), raw_md5, contour_sha))
    return results


def _open_ttfont(path: Path) -> TTFont:
    if path.suffix.lower() == ".ttc":
        return TTFont(path, fontNumber=0, lazy=True)
    return TTFont(path, lazy=True)


def build_font_table(font_path: Path, output_path: Path) -> dict:
    """Build a JSON glyph-fingerprint lookup table from a local TTF/TTC reference font."""
    raw_md5_map: dict[str, str] = {}
    contour_map: dict[str, str] = {}
    with _open_ttfont(font_path) as font:
        for cp, raw_md5, contour_sha in _extract_glyph_fingerprints(font):
            ch = chr(cp)
            if raw_md5 and raw_md5 not in raw_md5_map:
                raw_md5_map[raw_md5] = ch
            if contour_sha and contour_sha not in contour_map:
                contour_map[contour_sha] = ch

    payload = {
        "version": 1,
        "source_font": font_path.name,
        "raw_md5": raw_md5_map,
        "contour_sha256": contour_map,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output_path.parent,
            prefix=".font-table-",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, output_path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    return {
        "output_path": str(output_path),
        "raw_md5_entries": len(raw_md5_map),
        "contour_entries": len(contour_map),
    }


def _normalize_char_value(val: object) -> str:
    if isinstance(val, int):
        return chr(val)
    if isinstance(val, str):
        return val
    return ""


class FontDecoder:
    """Offline decoder for Chaoxing font-cxsecret dynamic font obfuscation."""

    def __init__(
        self,
        table_path: Path | None = None,
        ref_font_path: Path | None = None,
    ):
        self.table_path = table_path
        self.ref_font_path = ref_font_path
        self._loaded = False
        self._raw_md5_map: dict[str, str] = {}
        self._contour_map: dict[str, str] = {}

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self.table_path and self.table_path.is_file():
            try:
                data = json.loads(self.table_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if "raw_md5" in data or "contour_sha256" in data:
                        raw_section = data.get("raw_md5", {})
                        contour_section = data.get("contour_sha256", {})
                        if isinstance(raw_section, dict):
                            for k, v in raw_section.items():
                                ch = _normalize_char_value(v)
                                if ch:
                                    self._raw_md5_map[str(k)] = ch
                        if isinstance(contour_section, dict):
                            for k, v in contour_section.items():
                                ch = _normalize_char_value(v)
                                if ch:
                                    self._contour_map[str(k)] = ch
                    else:
                        for k, v in data.items():
                            ch = _normalize_char_value(v)
                            if ch:
                                self._raw_md5_map[str(k)] = ch
            except (OSError, ValueError):
                pass

        if self.ref_font_path and self.ref_font_path.is_file():
            try:
                with _open_ttfont(self.ref_font_path) as font:
                    for cp, raw_md5, contour_sha in _extract_glyph_fingerprints(font):
                        ch = chr(cp)
                        if raw_md5 and raw_md5 not in self._raw_md5_map:
                            self._raw_md5_map[raw_md5] = ch
                        if contour_sha and contour_sha not in self._contour_map:
                            self._contour_map[contour_sha] = ch
            except Exception:
                pass

    def is_ready(self) -> bool:
        self._ensure_loaded()
        return bool(self._raw_md5_map or self._contour_map)

    def build_char_map(self, font_bytes: bytes) -> tuple[dict[str, str], set[str]]:
        """Return (obf_char -> real_char map, set of all codepoint chars in font)."""
        self._ensure_loaded()
        char_map: dict[str, str] = {}
        obf_charset: set[str] = set()
        with TTFont(io.BytesIO(font_bytes), lazy=True) as font:
            cmap = font.getBestCmap() or {}
            obf_charset = {chr(int(cp)) for cp in cmap}
            for cp, raw_md5, contour_sha in _extract_glyph_fingerprints(font):
                obf_ch = chr(cp)
                real_ch = ""
                if raw_md5 and raw_md5 in self._raw_md5_map:
                    real_ch = self._raw_md5_map[raw_md5]
                elif contour_sha and contour_sha in self._contour_map:
                    real_ch = self._contour_map[contour_sha]
                if real_ch:
                    char_map[obf_ch] = real_ch
        return char_map, obf_charset

    def decode_soup(self, soup: BeautifulSoup) -> dict:
        """Decode .font-cxsecret text nodes in-place inside BeautifulSoup."""
        font_bytes = extract_cxsecret_font_bytes(soup)
        if font_bytes is None:
            return {
                "font_obfuscated": False,
                "font_decoded": False,
                "decoded_chars": 0,
                "unmapped_chars": 0,
            }

        if not self.is_ready():
            return {
                "font_obfuscated": True,
                "font_decoded": False,
                "decoded_chars": 0,
                "unmapped_chars": -1,
            }

        try:
            char_map, obf_charset = self.build_char_map(font_bytes)
        except Exception:
            return {
                "font_obfuscated": True,
                "font_decoded": False,
                "decoded_chars": 0,
                "unmapped_chars": -1,
            }

        if not obf_charset:
            return {
                "font_obfuscated": True,
                "font_decoded": False,
                "decoded_chars": 0,
                "unmapped_chars": -1,
            }

        decoded_chars = 0
        unmapped_chars = 0
        seen_strings: set[int] = set()

        for root in soup.select('.font-cxsecret, [style*="font-cxsecret"]'):
            for node in list(root.descendants):
                if not isinstance(node, NavigableString):
                    continue
                if id(node) in seen_strings:
                    continue
                seen_strings.add(id(node))
                parent: Tag | None = node.parent
                if parent and parent.name in ("script", "style"):
                    continue
                text = str(node)
                if not text:
                    continue
                changed = False
                out_chars: list[str] = []
                for ch in text:
                    if ch in char_map:
                        out_chars.append(char_map[ch])
                        decoded_chars += 1
                        changed = True
                    elif ch in obf_charset:
                        out_chars.append(ch)
                        unmapped_chars += 1
                    else:
                        out_chars.append(ch)
                if changed:
                    node.replace_with(NavigableString("".join(out_chars)))

        font_decoded = unmapped_chars == 0 and (decoded_chars > 0 or bool(char_map))
        return {
            "font_obfuscated": True,
            "font_decoded": font_decoded,
            "decoded_chars": decoded_chars,
            "unmapped_chars": unmapped_chars,
        }
