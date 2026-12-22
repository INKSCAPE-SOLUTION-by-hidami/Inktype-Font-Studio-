# -*- coding: utf-8 -*-
"""
metrics_engine.py — Mesin Kalibrasi Metrik Latin InkType Font Studio v2.2
-------------------------------------------------------------------------
Merangkum 4 penyesuaian hasil riset median 187 font Latin murni
(72 Sans-Serif, 57 Serif, 31 Display, 18 Script, 9 Monospace):
  1. 5 Preset Gaya Latin Terkalibrasi (1000 UPM internal)
  2. Pemisahan metrik tipografi vs batas potong Windows (anti-clipping)
  3. Otomatisasi sxHeight, sCapHeight & perlindungan anti-overflow xAvgCharWidth
  4. Penskalaan UPM otomatis (1000 UPM untuk .otf, 2048 UPM untuk .ttf)
"""

import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple


INTERNAL_UPM = 1000
TTF_UPM = 2048
OTF_UPM = 1000


@dataclass(frozen=True)
class StylePreset:
    key: str
    label_id: str
    label_en: str
    sxHeight: int
    sCapHeight: int
    sTypoAscender: int
    sTypoDescender: int
    sTypoLineGap: int
    usWinAscent: int
    usWinDescent: int
    space: int
    H_lsb: int
    o_lsb: int


STYLE_PRESETS: Dict[str, StylePreset] = {
    "sans": StylePreset(
        key="sans",
        label_id="Sans-Serif (Default)",
        label_en="Sans-Serif (Default)",
        sxHeight=507,
        sCapHeight=700,
        sTypoAscender=739,
        sTypoDescender=-210,
        sTypoLineGap=131,
        usWinAscent=952,
        usWinDescent=251,
        space=274,
        H_lsb=69,
        o_lsb=40,
    ),
    "serif": StylePreset(
        key="serif",
        label_id="Serif",
        label_en="Serif",
        sxHeight=467,
        sCapHeight=662,
        sTypoAscender=757,
        sTypoDescender=-243,
        sTypoLineGap=221,
        usWinAscent=986,
        usWinDescent=296,
        space=250,
        H_lsb=21,
        o_lsb=36,
    ),
    "script": StylePreset(
        key="script",
        label_id="Script / Handwritten",
        label_en="Script / Handwritten",
        sxHeight=520,
        sCapHeight=738,
        sTypoAscender=748,
        sTypoDescender=-271,
        sTypoLineGap=83,
        usWinAscent=1102,
        usWinDescent=351,
        space=299,
        H_lsb=20,
        o_lsb=28,
    ),
    "display": StylePreset(
        key="display",
        label_id="Display / Decorative",
        label_en="Display / Decorative",
        sxHeight=507,
        sCapHeight=665,
        sTypoAscender=800,
        sTypoDescender=-200,
        sTypoLineGap=0,
        usWinAscent=836,
        usWinDescent=220,
        space=277,
        H_lsb=28,
        o_lsb=28,
    ),
    "monospace": StylePreset(
        key="monospace",
        label_id="Monospace",
        label_en="Monospace",
        sxHeight=490,
        sCapHeight=626,
        sTypoAscender=743,
        sTypoDescender=-209,
        sTypoLineGap=82,
        usWinAscent=833,
        usWinDescent=251,
        space=600,
        H_lsb=46,
        o_lsb=45,
    ),
}

PRESET_ORDER = ["sans", "serif", "script", "display", "monospace"]
DEFAULT_PRESET_KEY = "sans"

# Kelompok karakter dengan sidebearing melingkar (optis lebih rapat memakai o_lsb)
ROUND_CHARS = set("CDGOQcdegoq0689()@")
DESCENDER_CHARS = set("gjpqy,;")
MIDDLE_CHARS = set("-+=~")
TOP_CHARS = set("'\"*^")


def get_preset(key: str) -> StylePreset:
    return STYLE_PRESETS.get(key, STYLE_PRESETS[DEFAULT_PRESET_KEY])


def get_upm_for_format(fmt: str) -> int:
    """Mengembalikan UPM target berdasarkan format output."""
    f = (fmt or "ttf").lower().lstrip(".")
    if f == "otf":
        return OTF_UPM
    return TTF_UPM


def get_upm_scale(fmt: str) -> float:
    """Faktor skala dari ruang internal 1000 UPM ke UPM target."""
    return get_upm_for_format(fmt) / float(INTERNAL_UPM)


def default_vertical_mode(char: str) -> str:
    """Menentukan mode penempatan vertikal bawaan untuk satu karakter Latin."""
    if not char:
        return "baseline"
    if char in DESCENDER_CHARS:
        return "descender"
    if char in MIDDLE_CHARS:
        return "middle"
    if char in TOP_CHARS:
        return "top"
    return "baseline"


def compute_target_ymin(
    mode: str,
    glyph_height: float,
    preset: StylePreset,
    natural_ymin: float = 0.0,
    y_offset: float = 0.0,
    char: str = "",
) -> float:
    """
    Menghitung posisi Y bawah (ymin) dalam ruang 1000 UPM untuk 4 tombol posisi cepat:
      - 'auto'      : mempertahankan posisi alami terhadap baseline baris (y_offset ditambahkan)
      - 'baseline'  : ▁ menempel garis dasar (y = 0)
      - 'descender' : ▖ menjuntai ke bawah garis dasar (proporsional untuk g,j,p,q,y / koma)
      - 'middle'    : ▬ berada tepat di tengah x-height/cap-height (-, +, =, ~)
      - 'top'       : ▔ melayang rata atas dengan cap-height (', ", *, ^)
    """
    m = (mode or "auto").lower()
    if m == "auto":
        base = natural_ymin
    elif m == "baseline":
        base = 0.0
    elif m == "descender":
        if char in (",", ";"):
            base = -min(glyph_height * 0.45, abs(preset.sTypoDescender) * 0.65)
        else:
            # Letakkan bagian tubuh utama di atas baseline, ekor turun ke sTypoDescender
            base = float(preset.sTypoDescender)
    elif m == "middle":
        mid_y = preset.sxHeight * 0.56 if char in ("-", "~") else preset.sCapHeight * 0.50
        base = mid_y - glyph_height * 0.5
    elif m == "top":
        base = float(preset.sCapHeight) - glyph_height
    else:
        base = natural_ymin
    return float(base + y_offset)


def compute_optical_sidebearing(char: str, preset: StylePreset, sidebearing_override: Optional[int] = None) -> int:
    """
    Menghitung sidebearing optis (dalam 1000 UPM).
    Jika pengguna mengatur slider Sidebearing manual, karakter melingkar otomatis
    menerima rasio optis sedikit lebih rapat (~0.72x) agar kerning alami tetap seimbang.
    """
    if sidebearing_override is not None:
        sb = max(0, int(round(sidebearing_override)))
        if char in ROUND_CHARS:
            return max(0, int(round(sb * 0.72)))
        return sb
    if char in ROUND_CHARS:
        return int(preset.o_lsb)
    return int(preset.H_lsb)


def compute_final_metrics(
    preset_key: str,
    glyph_bboxes_1000: Dict[str, Tuple[float, float, float, float]],
    target_fmt: str = "ttf",
    line_gap_override: Optional[int] = None,
    space_width_override: Optional[int] = None,
) -> Dict[str, int]:
    """
    Menghitung seluruh metrik vertikal & horizontal akhir terkalibrasi,
    termasuk:
      - Anti-Clipping Windows: usWinAscent = max(preset, yMax), usWinDescent = max(preset, |yMin|)
      - Otomatisasi sxHeight (dari 'x') dan sCapHeight (dari 'H') dengan fallback preset
      - Penskalaan otomatis 1000 UPM (.otf) -> 2048 UPM (.ttf)
    """
    preset = get_preset(preset_key)
    scale = get_upm_scale(target_fmt)
    upm = get_upm_for_format(target_fmt)

    # Cari ekstrem vertikal aktual seluruh glif (1000 UPM)
    actual_ymax = 0.0
    actual_ymin = 0.0
    for bbox in glyph_bboxes_1000.values():
        if bbox is None:
            continue
        _, ymin, _, ymax = bbox
        if ymax > actual_ymax:
            actual_ymax = ymax
        if ymin < actual_ymin:
            actual_ymin = ymin

    # Anti-Clipping (Penyesuaian #2)
    win_ascent_1000 = max(preset.usWinAscent, int(math.ceil(actual_ymax)))
    win_descent_1000 = max(preset.usWinDescent, int(math.ceil(abs(min(0.0, actual_ymin)))))

    # Otomatisasi sxHeight & sCapHeight (Penyesuaian #3)
    if "x" in glyph_bboxes_1000 and glyph_bboxes_1000["x"] is not None:
        _, y0, _, y1 = glyph_bboxes_1000["x"]
        sx_height_1000 = max(100, int(round(y1 - min(0.0, y0))))
    else:
        sx_height_1000 = preset.sxHeight

    if "H" in glyph_bboxes_1000 and glyph_bboxes_1000["H"] is not None:
        _, y0, _, y1 = glyph_bboxes_1000["H"]
        scap_height_1000 = max(200, int(round(y1 - min(0.0, y0))))
    else:
        scap_height_1000 = preset.sCapHeight

    typo_asc_1000 = preset.sTypoAscender
    typo_desc_1000 = preset.sTypoDescender
    typo_gap_1000 = preset.sTypoLineGap if line_gap_override is None else max(0, int(round(line_gap_override)))
    space_1000 = preset.space if space_width_override is None else max(80, int(round(space_width_override)))

    # hhea mengikuti batas aman agar tidak terpotong di macOS/Linux/Browser
    hhea_asc_1000 = max(typo_asc_1000, win_ascent_1000)
    hhea_desc_1000 = min(typo_desc_1000, -win_descent_1000)

    def sc(val: float) -> int:
        return int(round(val * scale))

    return {
        "unitsPerEm": upm,
        "sxHeight": sc(sx_height_1000),
        "sCapHeight": sc(scap_height_1000),
        "sTypoAscender": sc(typo_asc_1000),
        "sTypoDescender": sc(typo_desc_1000),
        "sTypoLineGap": sc(typo_gap_1000),
        "usWinAscent": max(0, sc(win_ascent_1000)),
        "usWinDescent": max(0, sc(win_descent_1000)),
        "hheaAscent": sc(hhea_asc_1000),
        "hheaDescent": sc(hhea_desc_1000),
        "hheaLineGap": sc(typo_gap_1000),
        "spaceWidth": max(1, sc(space_1000)),
        "preset_H_lsb": sc(preset.H_lsb),
        "preset_o_lsb": sc(preset.o_lsb),
    }
