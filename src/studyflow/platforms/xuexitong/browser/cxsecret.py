"""Decode Chaoxing's randomized ``font-cxsecret`` glyph substitution.

The page swaps real Han characters for spare codepoints and paints the real
glyph through an inline subset font. Glyph outlines are byte-compatible with a
known source face, so ``sha1(glyph_bytes)[:4]`` can be looked up in a generated
hash table to recover the original codepoint. The codepoint mapping changes per
page, but the glyph-hash mapping does not.
"""
from __future__ import annotations

import hashlib
import struct
from bisect import bisect_left
from functools import lru_cache
from typing import Mapping

from .cxsecret_table import TABLE

_ENTRY_SIZE = 6
_MIN_HITS = 4


@lru_cache(maxsize=1)
def _keys() -> tuple[int, ...]:
    return tuple(
        int.from_bytes(TABLE[offset:offset + 4], "big")
        for offset in range(0, len(TABLE) - _ENTRY_SIZE + 1, _ENTRY_SIZE)
    )


def _lookup(key: int) -> int:
    keys = _keys()
    index = bisect_left(keys, key)
    if index < len(keys) and keys[index] == key:
        offset = index * _ENTRY_SIZE
        return int.from_bytes(TABLE[offset + 4:offset + 6], "big")
    return 0


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">H", data, offset)[0]


def _i16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">h", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _tables(data: bytes) -> tuple[int, dict[bytes, tuple[int, int]]]:
    if len(data) < 12:
        return 0, {}
    base = _u32(data, 12) if data[:4] == b"ttcf" and len(data) >= 16 else 0
    if base + 12 > len(data):
        return 0, {}
    count = _u16(data, base + 4)
    found: dict[bytes, tuple[int, int]] = {}
    for index in range(count):
        entry = base + 12 + index * 16
        if entry + 16 > len(data):
            break
        tag = data[entry:entry + 4]
        found[tag] = (_u32(data, entry + 8), _u32(data, entry + 12))
    return base, found


def _loca_offsets(data: bytes, offset: int, count: int, long_format: bool) -> list[int]:
    size = 4 if long_format else 2
    if offset < 0 or offset + (count + 1) * size > len(data):
        return []
    if long_format:
        return [_u32(data, offset + index * 4) for index in range(count + 1)]
    return [_u16(data, offset + index * 2) * 2 for index in range(count + 1)]


def _cmap(data: bytes, offset: int) -> dict[int, int]:
    result: dict[int, int] = {}
    if offset < 0 or offset + 4 > len(data):
        return result
    count = _u16(data, offset + 2)
    candidates: list[tuple[int, int]] = []
    for index in range(count):
        entry = offset + 4 + index * 8
        if entry + 8 > len(data):
            break
        platform = _u16(data, entry)
        encoding = _u16(data, entry + 2)
        rank = 0 if (platform, encoding) == (3, 1) else 1 if (platform, encoding) == (3, 10) else 2
        candidates.append((rank, offset + _u32(data, entry + 4)))
    for _rank, start in sorted(candidates):
        if start + 2 > len(data):
            continue
        fmt = _u16(data, start)
        if fmt == 4:
            seg_count = _u16(data, start + 6) >> 1
            end_base = start + 14
            start_base = end_base + seg_count * 2 + 2
            delta_base = start_base + seg_count * 2
            range_base = delta_base + seg_count * 2
            if range_base + seg_count * 2 > len(data):
                continue
            for index in range(seg_count):
                last = _u16(data, end_base + index * 2)
                first = _u16(data, start_base + index * 2)
                if first == 0xFFFF:
                    continue
                delta = _i16(data, delta_base + index * 2)
                range_offset = _u16(data, range_base + index * 2)
                for code in range(first, last + 1):
                    if code == 0xFFFF or code in result:
                        continue
                    if range_offset == 0:
                        glyph = (code + delta) & 0xFFFF
                    else:
                        pointer = range_base + index * 2 + range_offset + (code - first) * 2
                        if pointer + 2 > len(data):
                            continue
                        glyph = _u16(data, pointer)
                        if glyph:
                            glyph = (glyph + delta) & 0xFFFF
                    if glyph:
                        result[code] = glyph
        elif fmt == 12:
            groups = _u32(data, start + 12)
            for index in range(groups):
                group = start + 16 + index * 12
                if group + 12 > len(data):
                    break
                first = _u32(data, group)
                last = _u32(data, group + 4)
                glyph = _u32(data, group + 8)
                for code in range(first, last + 1):
                    if code not in result:
                        result[code] = glyph + code - first
    return result


def glyph_map(font: bytes) -> dict[int, str]:
    """Map one font's substituted codepoints to their real characters."""
    if not isinstance(font, (bytes, bytearray)) or not font:
        return {}
    data = bytes(font)
    _base, tables = _tables(data)
    try:
        glyf_offset, _glyf_length = tables[b"glyf"]
        loca_offset, _loca_length = tables[b"loca"]
        head_offset, _head_length = tables[b"head"]
        maxp_offset, _maxp_length = tables[b"maxp"]
        cmap_offset, _cmap_length = tables[b"cmap"]
    except KeyError:
        return {}
    if min(glyf_offset, loca_offset, head_offset, maxp_offset, cmap_offset) < 0:
        return {}
    if head_offset + 52 > len(data) or maxp_offset + 6 > len(data):
        return {}
    num_glyphs = _u16(data, maxp_offset + 4)
    long_format = _i16(data, head_offset + 50) == 1
    offsets = _loca_offsets(data, loca_offset, num_glyphs, long_format)
    if not offsets:
        return {}
    cmap = _cmap(data, cmap_offset)
    if not cmap:
        return {}
    result: dict[int, str] = {}
    for codepoint, glyph in cmap.items():
        if glyph + 1 >= len(offsets):
            continue
        start = glyf_offset + offsets[glyph]
        end = glyf_offset + offsets[glyph + 1]
        if end <= start or end > len(data):
            continue
        key = int.from_bytes(hashlib.sha1(data[start:end]).digest()[:4], "big")
        decoded = _lookup(key)
        if decoded and decoded != codepoint:
            result[codepoint] = chr(decoded)
    return result if len(result) >= _MIN_HITS else {}


def decode_text(text: str, mapping: Mapping[int, str]) -> str:
    """Replace substituted codepoints in *text* using *mapping*."""
    if not text or not mapping:
        return text
    return "".join(mapping.get(ord(char), char) for char in text)
