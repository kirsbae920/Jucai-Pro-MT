# -*- coding: utf-8 -*-
"""Safe name-field normalization helpers for imported user-owned spreadsheets.

This module separates/cleans name fields only. It never predicts gender,
age, occupation, wealth, identity, or searches for a person online.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


_PLACEHOLDER = {
    "", "unknown", "n/a", "na", "none", "null", "未填写", "未知", "无", "-"
}
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md", "esq"}
_TITLES = {"mr", "mrs", "ms", "miss", "dr", "prof", "professor"}


@dataclass(frozen=True)
class ParsedName:
    original: str
    given_name: str = ""
    family_name: str = ""
    suffix: str = ""
    title: str = ""
    normalized: str = ""
    status: str = "待核对"


def parse_name(value: object) -> ParsedName:
    """Parse an explicitly supplied English name without demographic inference."""
    original = "" if value is None else str(value).strip()
    if original.casefold() in _PLACEHOLDER:
        return ParsedName(original=original, status="姓名缺失")
    text = re.sub(r"\s+", " ", original).strip()
    title = ""
    suffix = ""
    parts = text.split(" ")
    if parts and parts[0].rstrip(".").casefold() in _TITLES:
        title = parts.pop(0)
    if parts and parts[-1].rstrip(".").casefold() in _SUFFIXES:
        suffix = parts.pop()
    text = " ".join(parts).strip()
    if not text:
        return ParsedName(original=original, title=title, suffix=suffix, status="姓名字段不完整")
    if "," in text:
        # Surname-first input: "Family, Given Middle". Keep the full given
        # side in normalized form while splitting the first token as given.
        family, given_side = (x.strip() for x in text.split(",", 1))
        given_parts = given_side.split()
        given = given_parts[0] if given_parts else ""
        normalized = " ".join(x for x in (given, family) if x)
        status = "已拆分" if given and family else "姓名字段不完整"
        return ParsedName(original, given, family, suffix, title, normalized, status)
    if len(parts) == 1:
        return ParsedName(original=original, suffix=suffix, title=title,
                          normalized=parts[0], status="仅有一个姓名片段，无法可靠拆分")
    given, family = parts[0], parts[-1]
    normalized = " ".join((given, family))
    return ParsedName(original, given, family, suffix, title, normalized,
                      "已拆分" if given and family else "姓名字段不完整")


def normalize_explicit_fields(row: dict) -> dict:
    """Normalize only fields explicitly present in the user's input row.

    Explicit gender/age/occupation/assets are passed through as supplied;
    missing values remain missing and are never inferred.
    """
    raw_name = row.get("name") or row.get("姓名") or ""
    parsed = parse_name(raw_name)
    return {
        **row,
        "name_original": parsed.original,
        "given_name": parsed.given_name,
        "family_name": parsed.family_name,
        "name_suffix": parsed.suffix,
        "name_title": parsed.title,
        "name_parse_status": parsed.status,
        "gender_explicit": row.get("gender") or row.get("性别") or "",
        "age_explicit": row.get("age") or row.get("年龄") or "",
        "occupation_explicit": row.get("occupation") or row.get("职业") or "",
        "assets_explicit": row.get("assets") or row.get("资产") or "",
    }
