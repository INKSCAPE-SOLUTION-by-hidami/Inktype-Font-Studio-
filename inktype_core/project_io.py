# -*- coding: utf-8 -*-
"""
project_io.py — Metadata Font, Profil Kreator & File Proyek (.inktype) v2.3
"""

import json
import os
import re
import zipfile
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

from .session_ipc import deserialize_glyphs, log_error, serialize_glyphs
from .theme_i18n import get_inkscape_config_dir

SCHEMA_VERSION = "2.3"

FS_TYPE_OPTIONS = [
    (0, "Installable (0)"),
    (4, "Preview & Print (4)"),
    (8, "Editable (8)"),
    (2, "Restricted (2)"),
]

WIDTH_CLASS_OPTIONS = [
    (1, "Ultra-condensed (1)"),
    (2, "Extra-condensed (2)"),
    (3, "Condensed (3)"),
    (4, "Semi-condensed (4)"),
    (5, "Normal (5)"),
    (6, "Semi-expanded (6)"),
    (7, "Expanded (7)"),
    (8, "Extra-expanded (8)"),
    (9, "Ultra-expanded (9)"),
]

CLASSIC_KERNING_PAIRS = [
    "AV", "VA", "AW", "WA", "AY", "YA",
    "To", "Ta", "Te", "Tr", "Ty",
    "Wa", "We", "Wo", "LT", "LY",
    "P.", "F.", "FA", "Yo", "Ye", "Ve", "Vo",
]


@dataclass
class FontMetadata:
    font_family: str = "MyFont"
    subfamily: str = "Regular"
    version: str = "Version 1.000"
    copyright: str = ""
    trademark: str = ""
    manufacturer: str = ""
    designer: str = ""
    description: str = ""
    vendor_url: str = ""
    designer_url: str = ""
    license_desc: str = "SIL Open Font License 1.1"
    license_url: str = "https://scripts.sil.org/OFL"
    sample_text: str = "The quick brown fox jumps over the lazy dog."
    weight_class: int = 400
    width_class: int = 5
    vendor_id: str = "INKT"
    fs_type: int = 0

    @property
    def full_name(self) -> str:
        fam = (self.font_family or "MyFont").strip() or "MyFont"
        sub = (self.subfamily or "Regular").strip() or "Regular"
        return fam if sub.lower() == "regular" else f"{fam} {sub}"

    @property
    def ps_name(self) -> str:
        fam = (self.font_family or "MyFont").strip() or "MyFont"
        sub = (self.subfamily or "Regular").strip() or "Regular"
        raw = f"{fam}-{sub}"
        cleaned = re.sub(r"[^A-Za-z0-9\-_]", "", raw)
        return (cleaned[:63]) or "MyFont-Regular"

    @property
    def unique_id(self) -> str:
        ver = (self.version or "1.000").replace("Version", "").strip() or "1.000"
        return f"{ver};{self.clean_vendor_id.strip() or 'INKT'};{self.ps_name}"

    @property
    def clean_vendor_id(self) -> str:
        raw = re.sub(r"[^A-Za-z0-9]", "", (self.vendor_id or "INKT").upper())
        return (raw + "    ")[:4]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FontMetadata":
        valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in (data or {}).items() if k in valid_keys}
        return cls(**filtered)


def _creator_profile_path() -> str:
    cfg = get_inkscape_config_dir()
    os.makedirs(cfg, exist_ok=True)
    return os.path.join(cfg, "inktype_creator_profile.json")


def load_creator_profile() -> Dict[str, Any]:
    p = _creator_profile_path()
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception as exc:
        log_error("load_creator_profile", exc)
    return {}


def save_creator_profile(meta: FontMetadata) -> bool:
    profile = {
        "copyright": meta.copyright,
        "trademark": meta.trademark,
        "manufacturer": meta.manufacturer,
        "designer": meta.designer,
        "vendor_url": meta.vendor_url,
        "designer_url": meta.designer_url,
        "license_desc": meta.license_desc,
        "license_url": meta.license_url,
        "vendor_id": meta.clean_vendor_id.strip(),
        "fs_type": int(meta.fs_type),
    }
    try:
        with open(_creator_profile_path(), "w", encoding="utf-8") as f:
            json.dump(profile, f, indent=2, ensure_ascii=False)
        return True
    except Exception as exc:
        log_error("save_creator_profile", exc)
        return False


def apply_creator_profile_to_metadata(meta: FontMetadata) -> FontMetadata:
    prof = load_creator_profile()
    if not prof:
        return meta
    for key in (
        "copyright", "trademark", "manufacturer", "designer",
        "vendor_url", "designer_url", "license_desc", "license_url", "vendor_id",
    ):
        val = prof.get(key)
        if val:
            setattr(meta, key, str(val))
    if "fs_type" in prof:
        try:
            meta.fs_type = int(prof["fs_type"])
        except Exception:
            pass
    return meta


def save_inktype_project(
    filepath: str,
    glyphs: List[Any],
    settings: Any,
    metadata: FontMetadata,
    kerning_pairs: Dict[str, int],
    ligatures: Optional[List[Dict[str, Any]]] = None,
) -> None:
    if not filepath.lower().endswith(".inktype"):
        filepath = filepath + ".inktype"

    ser_glyphs = serialize_glyphs(glyphs)
    alternates = [
        {"char": g.char, "alt_index": int(g.alt_index), "uid": g.uid}
        for g in glyphs
        if getattr(g, "alt_index", 0) > 0
    ]
    detected_ligs = ligatures if ligatures is not None else [
        {"seq": g.char, "uid": g.uid}
        for g in glyphs
        if len(getattr(g, "char", "") or "") > 1
    ]

    metrics_dict = {
        "font_name": settings.font_name,
        "preset_key": settings.preset_key,
        "sidebearing": settings.sidebearing,
        "word_space": settings.word_space,
        "line_gap": settings.line_gap,
        "all_caps": bool(settings.all_caps),
        "auto_italic": bool(settings.auto_italic),
        "italic_angle": float(settings.italic_angle),
        "auto_bold": bool(settings.auto_bold),
        "bold_amount": float(settings.bold_amount),
        "monospace_fixed": bool(settings.monospace_fixed),
    }

    clean_kern = {k: int(v) for k, v in (kerning_pairs or {}).items() if len(k) == 2 and int(v) != 0}

    payload = {
        "schema_version": SCHEMA_VERSION,
        "metadata": metadata.to_dict(),
        "metrics": metrics_dict,
        "glyphs": ser_glyphs,
        "alternates": alternates,
        "ligatures": detected_ligs,
        "kerning_pairs": clean_kern,
    }

    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with zipfile.ZipFile(filepath, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", json.dumps(payload, ensure_ascii=False, indent=2))


def load_inktype_project(filepath: str) -> Dict[str, Any]:
    if zipfile.is_zipfile(filepath):
        with zipfile.ZipFile(filepath, "r") as zf:
            with zf.open("project.json") as f:
                data = json.loads(f.read().decode("utf-8"))
    else:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)

    glyphs = deserialize_glyphs(data.get("glyphs", []))
    metadata = FontMetadata.from_dict(data.get("metadata", {}))
    metrics = data.get("metrics", {})
    kerning_pairs = {
        str(k): int(v)
        for k, v in (data.get("kerning_pairs") or {}).items()
        if len(str(k)) == 2
    }
    ligatures = data.get("ligatures", [])

    return {
        "schema_version": data.get("schema_version", "2.3"),
        "glyphs": glyphs,
        "metadata": metadata,
        "metrics": metrics,
        "kerning_pairs": kerning_pairs,
        "ligatures": ligatures,
    }
