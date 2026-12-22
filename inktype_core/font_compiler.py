# -*- coding: utf-8 -*-
"""
font_compiler.py — Kompilator Font OpenType/TrueType/Webfont InkType Font Studio v2.3
-------------------------------------------------------------------------------------
Fitur Fase 3:
 - Metadata tabel `name` lengkap (ID 0..19) & `OS/2` (usWeightClass, usWidthClass, achVendID, fsType).
 - GSUB lengkap:
     * `liga` (Standard Ligatures: fi, fl, ffi, ffl, ff, ij)
     * `dlig` (Discretionary Ligatures: Th, st, ct, dll.)
     * `aalt` & `salt` (Stylistic Alternates) + PUA (U+E000+)
     * `calt` (Contextual Alternates: rotasi otomatis huruf kembar berurutan seperti OO -> O O.alt1)
 - GPOS Kerning (`kern` PairPos Format 1) dari Visual Kerning Editor.
 - HTML Uji di Browser dengan favicon logo InkType & toggle fitur liga/dlig/salt/calt/kern.
"""

import base64
import math
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import newTable
from fontTools.ttLib.tables import otTables

try:
    from fontTools.pens.cu2quPen import Cu2QuPen
except ImportError:
    from fontTools.cu2qu.pens import Cu2QuPen

from .metrics_engine import (
    DEFAULT_PRESET_KEY,
    compute_final_metrics,
    compute_optical_sidebearing,
    compute_target_ymin,
    get_preset,
    get_upm_for_format,
    get_upm_scale,
)
from .svg_parser import (
    SVG_NS,
    compute_subpaths_bbox,
    flatten_subpaths_to_polylines,
    parse_svg_path_d,
)

PUA_START = 0xE000
STANDARD_LIGATURES = {"fi", "fl", "ff", "ffi", "ffl", "ij", "IJ"}


def is_woff2_supported() -> bool:
    try:
        import brotli  # noqa: F401
        return True
    except ImportError:
        return False


def get_supported_export_formats() -> List[Tuple[str, str]]:
    fmts = [
        ("ttf", "TrueType Font (*.ttf)"),
        ("otf", "OpenType CFF Font (*.otf)"),
        ("woff", "Web Open Font Format (*.woff)"),
    ]
    if is_woff2_supported():
        fmts.append(("woff2", "Web Open Font Format 2 (*.woff2)"))
    return fmts


@dataclass
class ExportSettings:
    font_name: str = "MyFont"
    preset_key: str = DEFAULT_PRESET_KEY
    sidebearing: Optional[int] = None
    word_space: Optional[int] = None
    line_gap: Optional[int] = None
    all_caps: bool = False
    auto_italic: bool = False
    italic_angle: float = 12.0
    auto_bold: bool = False
    bold_amount: float = 18.0
    monospace_fixed: bool = False

    @property
    def style_subfamily(self) -> str:
        b = self.auto_bold and self.bold_amount > 0.5
        it = self.auto_italic and abs(self.italic_angle) > 0.2
        if b and it:
            return "Bold Italic"
        if b:
            return "Bold"
        if it:
            return "Italic"
        return "Regular"

    @property
    def style_file_suffix(self) -> str:
        s = self.style_subfamily
        if s == "Regular":
            return ""
        return "-" + s.replace(" ", "")


def suggest_export_filename(settings: ExportSettings, fmt: str = "ttf") -> str:
    clean_name = "".join(
        c for c in (settings.font_name or "MyFont").strip() if c.isalnum() or c in (" ", "-", "_")
    ).strip()
    if not clean_name:
        clean_name = "MyFont"
    safe = clean_name.replace(" ", "_")
    ext = (fmt or "ttf").lower().lstrip(".")
    return f"{safe}{settings.style_file_suffix}.{ext}"


def _char_to_glyph_name(char: str, alt_index: int = 0) -> str:
    """Nama glif PostScript standar Adobe Glyph List (mendukung karakter tunggal & ligatur)."""
    if len(char) > 1:
        parts = [_char_to_glyph_name(c, 0) for c in char]
        base = char if (char.isalnum() and char.isascii() and char in STANDARD_LIGATURES) else "_".join(parts)
        return f"{base}.alt{alt_index}" if alt_index > 0 else base

    cp = ord(char)
    if char.isalnum() and char.isascii():
        base = char
    else:
        named = {
            ".": "period", ",": "comma", "!": "exclam", "?": "question",
            ";": "semicolon", ":": "colon", "-": "hyphen", '"': "quotedbl",
            "'": "quotesingle", "(": "parenleft", ")": "parenright",
            "[": "bracketleft", "]": "bracketright", "/": "slash",
            "&": "ampersand", "@": "at", "#": "numbersign", "%": "percent",
            "+": "plus", "$": "dollar", "*": "asterisk", "=": "equal",
            "_": "underscore", "~": "asciitilde", "^": "asciicircum",
            "<": "less", ">": "greater", " ": "space",
            "\\": "backslash", "{": "braceleft", "}": "braceright",
            "|": "bar", "`": "grave",
        }
        base = named.get(char, f"uni{cp:04X}")
    if alt_index > 0:
        return f"{base}.alt{alt_index}"
    return base


def _transform_subpaths(subpaths, sx=1.0, sy=1.0, tx=0.0, ty=0.0, shear_x=0.0):
    out = []
    for sp in subpaths:
        cur = []
        for cmd, coords in sp:
            if cmd in ("M", "L"):
                x = coords[0] * sx + tx
                y = coords[1] * sy + ty
                if shear_x != 0.0:
                    x = x + shear_x * y
                cur.append((cmd, (x, y)))
            elif cmd == "C":
                pts = []
                for k in range(0, 6, 2):
                    x = coords[k] * sx + tx
                    y = coords[k + 1] * sy + ty
                    if shear_x != 0.0:
                        x = x + shear_x * y
                    pts.extend([x, y])
                cur.append(("C", tuple(pts)))
            elif cmd == "Z":
                cur.append(("Z", ()))
        if cur:
            out.append(cur)
    return out


def _reverse_subpath(sp):
    cmds = [c for c in sp if c[0] != "Z"]
    if len(cmds) <= 1 or cmds[0][0] != "M":
        return sp
    start = cmds[0][1]
    segs = []
    cur = start
    for cmd, coords in cmds[1:]:
        if cmd == "L":
            segs.append(("L", cur, coords))
            cur = coords
        elif cmd == "C":
            p1 = (coords[0], coords[1])
            p2 = (coords[2], coords[3])
            p3 = (coords[4], coords[5])
            segs.append(("C", cur, p1, p2, p3))
            cur = p3
    if not segs:
        return sp
    if math.hypot(cur[0] - start[0], cur[1] - start[1]) > 1e-5:
        segs.append(("L", cur, start))
        cur = start

    rev = [("M", cur)]
    for seg in reversed(segs):
        if seg[0] == "L":
            rev.append(("L", seg[1]))
        elif seg[0] == "C":
            _, p0, p1, p2, p3 = seg
            rev.append(("C", (p2[0], p2[1], p1[0], p1[1], p0[0], p0[1])))
    rev.append(("Z", ()))
    return rev


def _poly_signed_area(pts: np.ndarray) -> float:
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def _point_in_poly(px: float, py: float, poly: np.ndarray) -> bool:
    x1 = poly[:, 0]
    y1 = poly[:, 1]
    x2 = np.roll(x1, -1)
    y2 = np.roll(y1, -1)
    cond = (y1 > py) != (y2 > py)
    if not np.any(cond):
        return False
    x1c, y1c, x2c, y2c = x1[cond], y1[cond], x2[cond], y2[cond]
    x_int = x1c + (py - y1c) * (x2c - x1c) / (y2c - y1c + 1e-12)
    return bool(np.sum(px < x_int) % 2 == 1)


def correct_contour_directions(subpaths, outer_ccw: bool = False):
    valid_sps, polys, areas, bboxes = [], [], [], []
    for sp in subpaths:
        fl = flatten_subpaths_to_polylines([sp], steps=8)
        if not fl:
            continue
        p = fl[0]
        a = _poly_signed_area(p)
        if abs(a) < 1e-4:
            continue
        valid_sps.append(sp)
        polys.append(p)
        areas.append(a)
        bboxes.append((float(p[:, 0].min()), float(p[:, 1].min()), float(p[:, 0].max()), float(p[:, 1].max())))

    n = len(valid_sps)
    if n == 0:
        return []

    abs_areas = [abs(a) for a in areas]
    fixed = []
    for i in range(n):
        px, py = float(polys[i][0, 0]), float(polys[i][0, 1])
        depth = 0
        for j in range(n):
            if i == j or abs_areas[j] <= abs_areas[i]:
                continue
            bx0, by0, bx1, by1 = bboxes[j]
            if bx0 <= px <= bx1 and by0 <= py <= by1:
                if _point_in_poly(px, py, polys[j]):
                    depth += 1
        is_outer = (depth % 2 == 0)
        want_positive = is_outer if outer_ccw else (not is_outer)
        has_positive = areas[i] > 0.0
        fixed.append(_reverse_subpath(valid_sps[i]) if want_positive != has_positive else valid_sps[i])
    return fixed


def _subpaths_to_svg_d(subpaths, flip_y: bool = False) -> str:
    parts = []
    sy = -1.0 if flip_y else 1.0
    for sp in subpaths:
        for cmd, coords in sp:
            if cmd == "M":
                parts.append(f"M {coords[0]:.3f} {coords[1]*sy:.3f}")
            elif cmd == "L":
                parts.append(f"L {coords[0]:.3f} {coords[1]*sy:.3f}")
            elif cmd == "C":
                parts.append(
                    f"C {coords[0]:.3f} {coords[1]*sy:.3f} "
                    f"{coords[2]:.3f} {coords[3]*sy:.3f} "
                    f"{coords[4]:.3f} {coords[5]*sy:.3f}"
                )
            elif cmd == "Z":
                parts.append("Z")
    return " ".join(parts)


def _find_inkscape_binary() -> Optional[str]:
    for name in ("inkscape.com", "inkscape.exe", "inkscape"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform.startswith("win"):
        exe_dir = os.path.dirname(sys.executable)
        candidates = [
            os.path.join(exe_dir, "inkscape.exe"),
            os.path.join(os.path.dirname(exe_dir), "bin", "inkscape.exe"),
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Inkscape", "bin", "inkscape.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Inkscape", "bin", "inkscape.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inkscape", "bin", "inkscape.exe"),
        ]
        for c in candidates:
            if c and os.path.isfile(c):
                return c
    elif sys.platform == "darwin":
        mac_cands = [
            "/Applications/Inkscape.app/Contents/MacOS/inkscape",
            os.path.expanduser("~/Applications/Inkscape.app/Contents/MacOS/inkscape"),
            "/opt/homebrew/bin/inkscape",
            "/usr/local/bin/inkscape",
        ]
        for c in mac_cands:
            if c and os.path.isfile(c):
                return c
    return None


def _python_miter_offset_subpaths(subpaths, radius: float):
    if radius <= 0.1:
        return subpaths
    norm_sps = correct_contour_directions(subpaths, outer_ccw=True)
    out = []
    miter_limit = 2.4
    for sp in norm_sps:
        fl = flatten_subpaths_to_polylines([sp], steps=10)
        if not fl:
            continue
        pts = fl[0]
        n = pts.shape[0]
        if n < 3:
            continue
        keep = [0]
        for i in range(1, n):
            if math.hypot(pts[i, 0] - pts[keep[-1], 0], pts[i, 1] - pts[keep[-1], 1]) > 0.5:
                keep.append(i)
        if len(keep) < 3:
            continue
        pts = pts[keep]
        m = pts.shape[0]

        new_pts = []
        for i in range(m):
            p_prev = pts[(i - 1) % m]
            p_cur = pts[i]
            p_next = pts[(i + 1) % m]
            v1 = p_cur - p_prev
            v2 = p_next - p_cur
            l1 = math.hypot(v1[0], v1[1]) + 1e-9
            l2 = math.hypot(v2[0], v2[1]) + 1e-9
            n1 = np.array([v1[1] / l1, -v1[0] / l1])
            n2 = np.array([v2[1] / l2, -v2[0] / l2])
            bis = n1 + n2
            blen = math.hypot(bis[0], bis[1])
            if blen < 1e-5:
                off = n1 * radius
            else:
                bis /= blen
                denom = max(float(np.dot(bis, n1)), 1.0 / miter_limit)
                off = bis * min(radius / denom, radius * miter_limit)
            new_pts.append((float(p_cur[0] + off[0]), float(p_cur[1] + off[1])))

        cur_sp = [("M", new_pts[0])]
        for p in new_pts[1:]:
            cur_sp.append(("L", p))
        cur_sp.append(("Z", ()))
        out.append(cur_sp)
    return out


def apply_inkscape_lpe_offset_batch(
    glyph_subpaths_map: Dict[str, List],
    radius: float,
) -> Tuple[Dict[str, List], str]:
    if radius <= 0.1 or not glyph_subpaths_map:
        return glyph_subpaths_map, "none"

    ink_bin = _find_inkscape_binary()
    if not ink_bin:
        return (
            {k: _python_miter_offset_subpaths(v, radius) for k, v in glyph_subpaths_map.items()},
            "python-fallback",
        )

    tmp_dir = tempfile.mkdtemp(prefix="inktype_bold_")
    in_svg = os.path.join(tmp_dir, "in_bold.svg")
    out_svg = os.path.join(tmp_dir, "out_bold.svg")
    try:
        from lxml import etree

        INK_NS = "http://www.inkscape.org/namespaces/inkscape"
        root = etree.Element(
            f"{{{SVG_NS}}}svg",
            nsmap={None: SVG_NS, "inkscape": INK_NS},
            width="2000",
            height="2000",
            viewBox="0 0 2000 2000",
        )
        defs = etree.SubElement(root, f"{{{SVG_NS}}}defs")

        id_to_key = {}
        for idx, (gname, sps) in enumerate(glyph_subpaths_map.items()):
            pid = f"gpath_{idx}"
            lpe_id = f"lpe_off_{idx}"
            id_to_key[pid] = gname

            lpe = etree.SubElement(defs, f"{{{INK_NS}}}path-effect")
            lpe.set("effect", "offset")
            lpe.set("id", lpe_id)
            lpe.set("is_visible", "true")
            lpe.set("lpeversion", "1.3")
            lpe.set("linejoin_type", "miter")
            lpe.set("unit", "px")
            lpe.set("offset", f"{radius:.3f}")
            lpe.set("miter_limit", "3.0")
            lpe.set("attempt_force_join", "false")
            lpe.set("update_on_knot_move", "true")

            d_str = _subpaths_to_svg_d(sps, flip_y=True)
            el = etree.SubElement(root, f"{{{SVG_NS}}}path")
            el.set("id", pid)
            el.set("d", d_str)
            el.set(f"{{{INK_NS}}}original-d", d_str)
            el.set(f"{{{INK_NS}}}path-effect", f"#{lpe_id}")
            el.set("style", "fill:#000000;stroke:none;")

        etree.ElementTree(root).write(in_svg, encoding="utf-8", xml_declaration=True)

        cmd = [
            ink_bin,
            in_svg,
            "--actions=select-all:all;object-to-path;export-plain-svg",
            f"--export-filename={out_svg}",
        ]
        popen_kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "timeout": 25}
        if sys.platform.startswith("win"):
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        proc = subprocess.run(cmd, **popen_kwargs)
        if proc.returncode == 0 and os.path.isfile(out_svg):
            tree = etree.parse(out_svg)
            out_root = tree.getroot()
            result_map = {}
            for el in out_root.iter(f"{{{SVG_NS}}}path"):
                pid = el.get("id", "")
                if pid in id_to_key:
                    d_out = el.get("d", "")
                    sps_dn = parse_svg_path_d(d_out)
                    sps_up = _transform_subpaths(sps_dn, sx=1.0, sy=-1.0)
                    if sps_up:
                        result_map[id_to_key[pid]] = sps_up
            if len(result_map) == len(glyph_subpaths_map):
                return result_map, "inkscape-lpe"
    except Exception:
        pass
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return (
        {k: _python_miter_offset_subpaths(v, radius) for k, v in glyph_subpaths_map.items()},
        "python-fallback",
    )


def _draw_subpaths_to_pen(subpaths, pen, is_ttf: bool):
    target_pen = Cu2QuPen(pen, max_err=1.0, reverse_direction=False) if is_ttf else pen
    for sp in subpaths:
        started = False
        for cmd, coords in sp:
            if cmd == "M":
                if started:
                    target_pen.closePath()
                target_pen.moveTo((round(coords[0]), round(coords[1])))
                started = True
            elif cmd == "L":
                target_pen.lineTo((round(coords[0]), round(coords[1])))
            elif cmd == "C":
                target_pen.curveTo(
                    (round(coords[0]), round(coords[1])),
                    (round(coords[2]), round(coords[3])),
                    (round(coords[4]), round(coords[5])),
                )
            elif cmd == "Z":
                if started:
                    target_pen.closePath()
                    started = False
        if started:
            target_pen.closePath()


def _build_gsub_table(
    font,
    alt_map: Dict[str, List[str]],
    std_ligs: Dict[str, List[Tuple[List[str], str]]],
    disc_ligs: Dict[str, List[Tuple[List[str], str]]],
):
    """
    Membangun tabel OpenType GSUB lengkap:
      - `aalt`, `salt`: AlternateSubst (LookupType 3)
      - `calt`: ChainContextSubst (LookupType 6) untuk rotasi huruf kembar berurutan (OO -> O O.alt1)
      - `liga`: LigatureSubst (LookupType 4) untuk ligatur standar (fi, fl, ffi, ffl, ff, ij)
      - `dlig`: LigatureSubst (LookupType 4) untuk ligatur dekoratif (Th, st, ct, dll.)
    """
    if not alt_map and not std_ligs and not disc_ligs:
        return

    lookups = []
    feature_defs: List[Tuple[str, List[int]]] = []

    # 1. Alternates (aalt, salt) + Contextual Alternates (calt)
    if alt_map:
        # Lookup: AlternateSubst (Type 3)
        alt_sub = otTables.AlternateSubst()
        alt_sub.Format = 1
        alt_sub.alternates = {base: list(alts) for base, alts in alt_map.items()}
        lu_alt = otTables.Lookup()
        lu_alt.LookupType = 3
        lu_alt.LookupFlag = 0
        lu_alt.SubTable = [alt_sub]
        lu_alt.SubTableCount = 1
        alt_idx = len(lookups)
        lookups.append(lu_alt)
        feature_defs.append(("aalt", [alt_idx]))
        feature_defs.append(("salt", [alt_idx]))

        # Lookup: SingleSubst (helper untuk calt: base -> alt1, alt1 -> alt2, dst.)
        single_map = {}
        for base, alts in alt_map.items():
            if alts:
                single_map[base] = alts[0]
        if single_map:
            ss = otTables.SingleSubst()
            ss.mapping = single_map
            lu_ss = otTables.Lookup()
            lu_ss.LookupType = 1
            lu_ss.LookupFlag = 0
            lu_ss.SubTable = [ss]
            lu_ss.SubTableCount = 1
            ss_idx = len(lookups)
            lookups.append(lu_ss)

            # Lookup: ChainContextSubst Format 3 per huruf yang punya alternate
            # Aturan: backtrack [X] + input [X] -> terapkan SingleSubst (X -> X.alt1)
            calt_subtables = []
            for base in sorted(single_map.keys()):
                cc = otTables.ChainContextSubst()
                cc.Format = 3
                cov_back = otTables.Coverage()
                cov_back.glyphs = [base]
                cov_in = otTables.Coverage()
                cov_in.glyphs = [base]
                cc.BacktrackCoverage = [cov_back]
                cc.BacktrackGlyphCount = 1
                cc.InputCoverage = [cov_in]
                cc.InputGlyphCount = 1
                cc.LookAheadCoverage = []
                cc.LookAheadGlyphCount = 0

                rec = otTables.SubstLookupRecord()
                rec.SequenceIndex = 0
                rec.LookupListIndex = ss_idx
                cc.SubstLookupRecord = [rec]
                cc.SubstCount = 1
                calt_subtables.append(cc)

            if calt_subtables:
                lu_calt = otTables.Lookup()
                lu_calt.LookupType = 6
                lu_calt.LookupFlag = 0
                lu_calt.SubTable = calt_subtables
                lu_calt.SubTableCount = len(calt_subtables)
                calt_idx = len(lookups)
                lookups.append(lu_calt)
                feature_defs.append(("calt", [calt_idx]))

    # 2. Ligatures helper (Type 4)
    def _add_lig_feature(tag: str, lig_dict: Dict[str, List[Tuple[List[str], str]]]):
        if not lig_dict:
            return
        ls = otTables.LigatureSubst()
        ls.Format = 1
        ls.ligatures = {}
        for first_g, entries in lig_dict.items():
            # Urutkan ligatur terpanjang lebih dulu (ffi sebelum fi)
            entries_sorted = sorted(entries, key=lambda x: -len(x[0]))
            lig_objs = []
            for comp_list, target_g in entries_sorted:
                lig = otTables.Ligature()
                lig.Component = list(comp_list)
                lig.CompCount = len(comp_list) + 1
                lig.LigGlyph = target_g
                lig_objs.append(lig)
            ls.ligatures[first_g] = lig_objs
        lu = otTables.Lookup()
        lu.LookupType = 4
        lu.LookupFlag = 0
        lu.SubTable = [ls]
        lu.SubTableCount = 1
        lu_idx = len(lookups)
        lookups.append(lu)
        feature_defs.append((tag, [lu_idx]))

    _add_lig_feature("liga", std_ligs)
    _add_lig_feature("dlig", disc_ligs)

    if not feature_defs:
        return

    # Urutkan feature records secara alfabetis sesuai spesifikasi OpenType
    feature_defs.sort(key=lambda x: x[0])

    gsub = newTable("GSUB")
    g = otTables.GSUB()
    g.Version = 0x00010000

    g.LookupList = otTables.LookupList()
    g.LookupList.Lookup = lookups
    g.LookupList.LookupCount = len(lookups)

    feat_records = []
    for tag, lu_idxs in feature_defs:
        fr = otTables.FeatureRecord()
        fr.FeatureTag = tag
        fr.Feature = otTables.Feature()
        fr.Feature.FeatureParams = None
        fr.Feature.LookupListIndex = lu_idxs
        fr.Feature.LookupCount = len(lu_idxs)
        feat_records.append(fr)

    g.FeatureList = otTables.FeatureList()
    g.FeatureList.FeatureRecord = feat_records
    g.FeatureList.FeatureCount = len(feat_records)

    feat_indices = list(range(len(feat_records)))
    script_records = []
    for stag in ("DFLT", "latn"):
        sr = otTables.ScriptRecord()
        sr.ScriptTag = stag
        sr.Script = otTables.Script()
        sr.Script.DefaultLangSys = otTables.DefaultLangSys()
        sr.Script.DefaultLangSys.LookupOrder = None
        sr.Script.DefaultLangSys.ReqFeatureIndex = 0xFFFF
        sr.Script.DefaultLangSys.FeatureIndex = feat_indices
        sr.Script.DefaultLangSys.FeatureCount = len(feat_indices)
        sr.Script.LangSysRecord = []
        sr.Script.LangSysCount = 0
        script_records.append(sr)

    g.ScriptList = otTables.ScriptList()
    g.ScriptList.ScriptRecord = script_records
    g.ScriptList.ScriptCount = len(script_records)

    gsub.table = g
    font["GSUB"] = gsub


def _build_gpos_kerning_table(
    font,
    glyph_order: List[str],
    kerning_pairs: Dict[str, int],
    upm_scale: float,
):
    """Membangun tabel OpenType GPOS (`kern`, PairPos Format 1) dari pasangan kerning."""
    if not kerning_pairs:
        return

    order_idx = {gn: i for i, gn in enumerate(glyph_order)}
    grouped: Dict[str, List[Tuple[str, int]]] = {}

    for pair, val_1000 in kerning_pairs.items():
        if len(pair) != 2 or int(val_1000) == 0:
            continue
        g1 = _char_to_glyph_name(pair[0], 0)
        g2 = _char_to_glyph_name(pair[1], 0)
        if g1 in order_idx and g2 in order_idx:
            val_upm = int(round(float(val_1000) * upm_scale))
            if val_upm != 0:
                grouped.setdefault(g1, []).append((g2, val_upm))

    if not grouped:
        return

    first_glyphs = sorted(grouped.keys(), key=lambda gn: order_idx[gn])
    cov = otTables.Coverage()
    cov.glyphs = first_glyphs

    pair_sets = []
    for g1 in first_glyphs:
        ps = otTables.PairSet()
        recs = []
        for g2, val in sorted(grouped[g1], key=lambda item: order_idx[item[0]]):
            pvr = otTables.PairValueRecord()
            pvr.SecondGlyph = g2
            v1 = otTables.ValueRecord()
            v1.XAdvance = val
            pvr.Value1 = v1
            pvr.Value2 = None
            recs.append(pvr)
        ps.PairValueRecord = recs
        ps.PairValueCount = len(recs)
        pair_sets.append(ps)

    pp = otTables.PairPos()
    pp.Format = 1
    pp.Coverage = cov
    pp.ValueFormat1 = 0x0004  # XAdvance
    pp.ValueFormat2 = 0x0000
    pp.PairSet = pair_sets
    pp.PairSetCount = len(pair_sets)

    lu = otTables.Lookup()
    lu.LookupType = 2
    lu.LookupFlag = 0
    lu.SubTable = [pp]
    lu.SubTableCount = 1

    gpos = newTable("GPOS")
    gp = otTables.GPOS()
    gp.Version = 0x00010000
    gp.LookupList = otTables.LookupList()
    gp.LookupList.Lookup = [lu]
    gp.LookupList.LookupCount = 1

    fr = otTables.FeatureRecord()
    fr.FeatureTag = "kern"
    fr.Feature = otTables.Feature()
    fr.Feature.FeatureParams = None
    fr.Feature.LookupListIndex = [0]
    fr.Feature.LookupCount = 1
    gp.FeatureList = otTables.FeatureList()
    gp.FeatureList.FeatureRecord = [fr]
    gp.FeatureList.FeatureCount = 1

    script_records = []
    for stag in ("DFLT", "latn"):
        sr = otTables.ScriptRecord()
        sr.ScriptTag = stag
        sr.Script = otTables.Script()
        sr.Script.DefaultLangSys = otTables.DefaultLangSys()
        sr.Script.DefaultLangSys.LookupOrder = None
        sr.Script.DefaultLangSys.ReqFeatureIndex = 0xFFFF
        sr.Script.DefaultLangSys.FeatureIndex = [0]
        sr.Script.DefaultLangSys.FeatureCount = 1
        sr.Script.LangSysRecord = []
        sr.Script.LangSysCount = 0
        script_records.append(sr)

    gp.ScriptList = otTables.ScriptList()
    gp.ScriptList.ScriptRecord = script_records
    gp.ScriptList.ScriptCount = len(script_records)

    gpos.table = gp
    font["GPOS"] = gpos


def prepare_normalized_glyphs_1000(glyphs: List, settings: ExportSettings) -> Dict[str, Dict]:
    preset = get_preset(settings.preset_key)
    cap_heights = [g.row_cap_height for g in glyphs if g.row_cap_height > 1e-3]
    ref_caps = [
        (g.bbox[3] - g.bbox[1])
        for g in glyphs
        if g.alt_index == 0 and g.char in ("H", "E", "I", "M", "A", "T", "B", "N")
    ]
    if ref_caps:
        canvas_cap = float(np.median(ref_caps))
    elif cap_heights:
        canvas_cap = float(np.median(cap_heights))
    else:
        canvas_cap = max([g.bbox[3] - g.bbox[1] for g in glyphs] or [100.0])

    scale_to_1000 = float(preset.sCapHeight) / max(canvas_cap, 1e-3)

    prepared: Dict[str, Dict] = {}
    pua_cursor = PUA_START

    for g in glyphs:
        if not g.char:
            continue
        is_lig = len(g.char) > 1
        gname = _char_to_glyph_name(g.char, g.alt_index)
        if gname in prepared:
            k = max(1, g.alt_index + 1)
            while _char_to_glyph_name(g.char, k) in prepared:
                k += 1
            gname = _char_to_glyph_name(g.char, k)

        xmin, ymin, xmax, ymax = g.bbox
        gh_1000 = (ymax - ymin) * scale_to_1000
        natural_ymin_1000 = (ymin - g.row_baseline_y) * scale_to_1000

        target_ymin = compute_target_ymin(
            mode=g.v_align,
            glyph_height=gh_1000,
            preset=preset,
            natural_ymin=natural_ymin_1000,
            y_offset=g.y_offset,
            char=g.char[0],
        )

        tx = -xmin * scale_to_1000
        ty = target_ymin - ymin * scale_to_1000
        sps_1000 = _transform_subpaths(g.subpaths, sx=scale_to_1000, sy=scale_to_1000, tx=tx, ty=ty)

        if is_lig:
            codepoint = pua_cursor
            pua_cursor += 1
        elif g.alt_index == 0:
            codepoint = ord(g.char)
        else:
            codepoint = pua_cursor
            pua_cursor += 1

        prepared[gname] = {
            "char": g.char,
            "is_ligature": is_lig,
            "alt_index": g.alt_index,
            "base_gname": _char_to_glyph_name(g.char, 0),
            "codepoint": codepoint,
            "subpaths_1000": sps_1000,
        }

    if settings.all_caps:
        for ch_up in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            up_name = _char_to_glyph_name(ch_up, 0)
            lo_ch = ch_up.lower()
            lo_name = _char_to_glyph_name(lo_ch, 0)
            if up_name in prepared:
                prepared[lo_name] = {
                    "char": lo_ch,
                    "is_ligature": False,
                    "alt_index": 0,
                    "base_gname": lo_name,
                    "codepoint": ord(lo_ch),
                    "subpaths_1000": prepared[up_name]["subpaths_1000"],
                }

    return prepared


def compile_font(
    glyphs: List,
    settings: ExportSettings,
    output_path: str,
    target_fmt: Optional[str] = None,
    metadata: Optional[Any] = None,
    kerning_pairs: Optional[Dict[str, int]] = None,
) -> Dict:
    if not glyphs:
        raise ValueError("Tidak ada glif untuk diekspor.")

    if target_fmt is None:
        ext = os.path.splitext(output_path)[1].lower().lstrip(".")
        target_fmt = ext if ext in ("ttf", "otf", "woff", "woff2") else "ttf"
    target_fmt = target_fmt.lower().lstrip(".")

    if target_fmt == "woff2" and not is_woff2_supported():
        raise RuntimeError("Ekspor .woff2 membutuhkan modul 'brotli' yang belum tersedia di Python Inkscape ini.")

    is_otf = (target_fmt == "otf")
    outline_fmt = "otf" if is_otf else "ttf"
    upm = get_upm_for_format(outline_fmt)
    upm_scale = get_upm_scale(outline_fmt)
    preset = get_preset(settings.preset_key)

    prepared = prepare_normalized_glyphs_1000(glyphs, settings)

    bold_engine = "none"
    if settings.auto_bold and settings.bold_amount > 0.5:
        raw_map = {gn: info["subpaths_1000"] for gn, info in prepared.items()}
        bold_map, bold_engine = apply_inkscape_lpe_offset_batch(raw_map, float(settings.bold_amount))
        for gn, sps in bold_map.items():
            prepared[gn]["subpaths_1000"] = sps

    if settings.auto_italic and abs(settings.italic_angle) > 0.2:
        shear_x = math.tan(math.radians(float(settings.italic_angle)))
        for gn, info in prepared.items():
            info["subpaths_1000"] = _transform_subpaths(info["subpaths_1000"], shear_x=shear_x)

    bboxes_1000: Dict[str, Tuple[float, float, float, float]] = {}
    for gn, info in prepared.items():
        bb = compute_subpaths_bbox(info["subpaths_1000"])
        info["bbox_1000"] = bb
        if bb is not None and info["alt_index"] == 0 and not info["is_ligature"]:
            bboxes_1000[info["char"]] = bb

    final_metrics = compute_final_metrics(
        preset_key=settings.preset_key,
        glyph_bboxes_1000=bboxes_1000,
        target_fmt=outline_fmt,
        line_gap_override=settings.line_gap,
        space_width_override=settings.word_space,
    )

    is_mono = settings.monospace_fixed or (settings.preset_key == "monospace")
    mono_adv_1000 = preset.space if is_mono else 0

    glyph_order = [".notdef", "space"]
    cmap: Dict[int, str] = {0x20: "space"}
    alt_map: Dict[str, List[str]] = {}
    std_ligs: Dict[str, List[Tuple[List[str], str]]] = {}
    disc_ligs: Dict[str, List[Tuple[List[str], str]]] = {}
    pua_map: List[Tuple[str, str, int]] = []

    for gn, info in prepared.items():
        glyph_order.append(gn)
        cp = info["codepoint"]
        if cp is not None:
            cmap[cp] = gn
        if info["is_ligature"]:
            seq = info["char"]
            comp_gnames = [_char_to_glyph_name(c, 0) for c in seq]
            if all(cg in prepared for cg in comp_gnames):
                target_dict = std_ligs if seq in STANDARD_LIGATURES else disc_ligs
                target_dict.setdefault(comp_gnames[0], []).append((comp_gnames[1:], gn))
            pua_map.append((seq, gn, cp))
        elif info["alt_index"] > 0:
            base = info["base_gname"]
            if base in prepared:
                alt_map.setdefault(base, []).append(gn)
            pua_map.append((info["char"], gn, cp))

    fb = FontBuilder(upm, isTTF=(not is_otf))
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)

    hmtx: Dict[str, Tuple[int, int]] = {}
    glyph_objs = {}

    nd_w = int(round(500 * upm_scale))
    nd_h = int(round(preset.sCapHeight * upm_scale))
    nd_t = max(20, int(round(50 * upm_scale)))
    nd_sps = [
        [("M", (nd_t, 0)), ("L", (nd_w - nd_t, 0)), ("L", (nd_w - nd_t, nd_h)), ("L", (nd_t, nd_h)), ("Z", ())],
        [("M", (nd_t * 2, nd_t)), ("L", (nd_t * 2, nd_h - nd_t)), ("L", (nd_w - nd_t * 2, nd_h - nd_t)), ("L", (nd_w - nd_t * 2, nd_t)), ("Z", ())],
    ]
    nd_sps = correct_contour_directions(nd_sps, outer_ccw=is_otf)
    if is_otf:
        pen = T2CharStringPen(nd_w, None)
        _draw_subpaths_to_pen(nd_sps, pen, is_ttf=False)
        glyph_objs[".notdef"] = pen.getCharString()
    else:
        pen = TTGlyphPen(None)
        _draw_subpaths_to_pen(nd_sps, pen, is_ttf=True)
        glyph_objs[".notdef"] = pen.glyph()
    hmtx[".notdef"] = (nd_w, nd_t)

    sp_adv = final_metrics["spaceWidth"]
    if is_otf:
        pen = T2CharStringPen(sp_adv, None)
        glyph_objs["space"] = pen.getCharString()
    else:
        pen = TTGlyphPen(None)
        glyph_objs["space"] = pen.glyph()
    hmtx["space"] = (sp_adv, 0)

    for gn, info in prepared.items():
        sps_1000 = info["subpaths_1000"]
        bb = info["bbox_1000"]
        if bb is None:
            adv, lsb, sps_final = sp_adv, 0, []
        else:
            gx0, gy0, gx1, gy1 = bb
            gw_1000 = max(gx1 - gx0, 10.0)
            sb_1000 = compute_optical_sidebearing(info["char"][0], preset, settings.sidebearing)

            if is_mono:
                adv_1000 = max(float(mono_adv_1000), gw_1000 + 40.0)
                lsb_1000 = (adv_1000 - gw_1000) * 0.5
            else:
                lsb_1000 = float(sb_1000)
                adv_1000 = gw_1000 + 2.0 * sb_1000

            tx_1000 = lsb_1000 - gx0
            sps_shifted = _transform_subpaths(sps_1000, tx=tx_1000)
            sps_scaled = _transform_subpaths(sps_shifted, sx=upm_scale, sy=upm_scale)
            sps_final = correct_contour_directions(sps_scaled, outer_ccw=is_otf)

            adv = max(1, int(round(adv_1000 * upm_scale)))
            lsb = int(round(lsb_1000 * upm_scale))

        if is_otf:
            pen = T2CharStringPen(adv, None)
            if sps_final:
                _draw_subpaths_to_pen(sps_final, pen, is_ttf=False)
            glyph_objs[gn] = pen.getCharString()
        else:
            pen = TTGlyphPen(None)
            if sps_final:
                _draw_subpaths_to_pen(sps_final, pen, is_ttf=True)
            glyph_objs[gn] = pen.glyph()
        hmtx[gn] = (adv, lsb)

    family_name = (settings.font_name or "MyFont").strip() or "MyFont"
    style_name = settings.style_subfamily
    if metadata is not None:
        metadata.font_family = family_name
        metadata.subfamily = style_name
        ps_name = metadata.ps_name
        full_name = metadata.full_name
        unique_id = metadata.unique_id
        version_str = metadata.version or "Version 1.000"
    else:
        ps_name = "".join(c for c in f"{family_name}-{style_name}" if c.isalnum() or c == "-")[:63] or "MyFont-Regular"
        full_name = family_name if style_name == "Regular" else f"{family_name} {style_name}"
        unique_id = f"1.000;INKT;{ps_name}"
        version_str = "Version 1.000"

    if is_otf:
        fb.setupCFF(
            psName=ps_name,
            fontInfo={"FullName": full_name, "FamilyName": family_name, "Weight": "Bold" if "Bold" in style_name else "Regular"},
            charStringsDict=glyph_objs,
            privateDict={"defaultWidthX": 0, "nominalWidthX": 0},
        )
    else:
        fb.setupGlyf(glyph_objs)

    fb.setupHorizontalMetrics(hmtx)
    fb.setupHorizontalHeader(
        ascent=final_metrics["hheaAscent"],
        descent=final_metrics["hheaDescent"],
        lineGap=final_metrics["hheaLineGap"],
    )

    is_bold_flag = "Bold" in style_name
    is_italic_flag = "Italic" in style_name
    fs_sel = 0x0080
    if is_italic_flag:
        fs_sel |= 0x0001
    if is_bold_flag:
        fs_sel |= 0x0020
    if not is_bold_flag and not is_italic_flag:
        fs_sel |= 0x0040
    mac_style = (1 if is_bold_flag else 0) | (2 if is_italic_flag else 0)

    name_table_dict = {
        "familyName": family_name,
        "styleName": style_name,
        "uniqueFontIdentifier": unique_id,
        "fullName": full_name,
        "version": version_str,
        "psName": ps_name,
    }
    if metadata is not None:
        opt_name_map = {
            "copyright": metadata.copyright,
            "trademark": metadata.trademark,
            "manufacturer": metadata.manufacturer,
            "designer": metadata.designer,
            "description": metadata.description,
            "vendorURL": metadata.vendor_url,
            "designerURL": metadata.designer_url,
            "licenseDescription": metadata.license_desc,
            "licenseInfoURL": metadata.license_url,
            "sampleText": metadata.sample_text,
        }
        for k, v in opt_name_map.items():
            if v:
                name_table_dict[k] = v

    fb.setupNameTable(name_table_dict)

    weight_cls = (
        int(metadata.weight_class)
        if (metadata is not None and not is_bold_flag)
        else (700 if is_bold_flag else 400)
    )
    width_cls = int(metadata.width_class) if metadata is not None else 5
    fs_type = int(metadata.fs_type) if metadata is not None else 0
    vend_id = metadata.clean_vendor_id if metadata is not None else "INKT"

    fb.setupOS2(
        version=4,
        usWeightClass=max(100, min(900, weight_cls)),
        usWidthClass=max(1, min(9, width_cls)),
        fsType=fs_type,
        achVendID=vend_id,
        sTypoAscender=final_metrics["sTypoAscender"],
        sTypoDescender=final_metrics["sTypoDescender"],
        sTypoLineGap=final_metrics["sTypoLineGap"],
        usWinAscent=final_metrics["usWinAscent"],
        usWinDescent=final_metrics["usWinDescent"],
        sxHeight=final_metrics["sxHeight"],
        sCapHeight=final_metrics["sCapHeight"],
        fsSelection=fs_sel,
    )

    fb.setupPost(
        italicAngle=-float(settings.italic_angle) if is_italic_flag else 0.0,
        isFixedPitch=1 if is_mono else 0,
    )
    if not is_otf:
        fb.setupMaxp()

    font = fb.font
    font["head"].macStyle = mac_style

    # GSUB: aalt, salt, calt, liga, dlig
    _build_gsub_table(font, alt_map, std_ligs, disc_ligs)

    # GPOS: kern
    if kerning_pairs:
        _build_gpos_kerning_table(font, glyph_order, kerning_pairs, upm_scale)

    font["OS/2"].recalcAvgCharWidth(font)

    if target_fmt == "woff":
        font.flavor = "woff"
    elif target_fmt == "woff2":
        font.flavor = "woff2"
    else:
        font.flavor = None

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    font.save(output_path)
    font.close()

    return {
        "output_path": output_path,
        "format": target_fmt,
        "upm": upm,
        "style": style_name,
        "glyph_count": len(prepared),
        "alt_count": len(pua_map),
        "ligature_count": sum(len(v) for v in std_ligs.values()) + sum(len(v) for v in disc_ligs.values()),
        "kerning_count": len([v for v in (kerning_pairs or {}).values() if v != 0]),
        "pua_map": pua_map,
        "bold_engine": bold_engine,
        "metrics": final_metrics,
        "file_size": os.path.getsize(output_path),
    }


def generate_browser_test_html(
    glyphs: List,
    settings: ExportSettings,
    lang: str = "id",
    metadata: Optional[Any] = None,
    kerning_pairs: Optional[Dict[str, int]] = None,
) -> str:
    tmp_dir = tempfile.mkdtemp(prefix="inktype_preview_")
    woff_path = os.path.join(tmp_dir, "preview.woff")
    html_path = os.path.join(tmp_dir, "inktype_test.html")

    report = compile_font(
        glyphs,
        settings,
        woff_path,
        target_fmt="woff",
        metadata=metadata,
        kerning_pairs=kerning_pairs,
    )
    with open(woff_path, "rb") as f:
        b64_woff = base64.b64encode(f.read()).decode("ascii")

    # Favicon dari logo khusus InkType bila tersedia
    favicon_tag = ""
    logo_png = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "inktype_logo.png")
    if os.path.isfile(logo_png):
        with open(logo_png, "rb") as lf:
            b64_logo = base64.b64encode(lf.read()).decode("ascii")
        favicon_tag = f'<link rel="icon" type="image/png" href="data:image/png;base64,{b64_logo}"/>'

    pua_buttons = ""
    for ch, gname, cp in report["pua_map"]:
        pua_buttons += (
            f'<button class="alt-btn" onclick="insertAlt({cp})" title="{gname} (U+{cp:04X})">'
            f'<span class="alt-glyph">&#x{cp:04X};</span><small>{gname}</small></button>'
        )

    is_id = (lang == "id")
    title = f"{settings.font_name} ({report['style']})"
    lbl_size = "Ukuran" if is_id else "Size"
    lbl_track = "Jarak" if is_id else "Tracking"
    lbl_pua = "Variasi / Ligatur (PUA)" if is_id else "Alternates / Ligatures (PUA)"
    sample = (
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ\n"
        "abcdefghijklmnopqrstuvwxyz\n"
        "0123456789 . , ! ? ; : - \" ' ( ) & @ #\n"
        "AV To Wa LT fi fl ffi OO TT\n"
        "The quick brown fox jumps over the lazy dog."
    )
    alt_section = f'<div class="alt-bar"><div>{lbl_pua}</div><div class="alt-list">{pua_buttons}</div></div>' if pua_buttons else ""

    html = f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8"/>
<title>{title} — Inktype</title>
{favicon_tag}
<style>
@font-face {{
  font-family: 'InkTypePreviewFont';
  src: url(data:font/woff;base64,{b64_woff}) format('woff');
  font-weight: normal;
  font-style: normal;
}}
body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 20px; background: #1e1e1e; color: #ececec; }}
.bar {{ display: flex; flex-wrap: wrap; gap: 14px; align-items: center; background: #2c2c2c; padding: 12px 16px; border-radius: 8px; margin-bottom: 14px; }}
.title {{ font-weight: 700; font-size: 15px; margin-right: auto; }}
.badge {{ background: #3b82f6; color: #fff; font-size: 11px; padding: 2px 8px; border-radius: 999px; margin-left: 6px; }}
label {{ font-size: 12.5px; display: flex; align-items: center; gap: 6px; }}
textarea {{ width: 100%; min-height: 360px; box-sizing: border-box; padding: 22px; border-radius: 8px; border: 1px solid #444; background: #141414; color: #f8fafc; font-family: 'InkTypePreviewFont', sans-serif; font-size: 56px; line-height: 1.35; resize: vertical; outline: none; font-feature-settings: "kern" 1, "liga" 1, "calt" 1; }}
.alt-bar {{ margin-top: 14px; background: #2c2c2c; padding: 12px 16px; border-radius: 8px; font-size: 12.5px; }}
.alt-list {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }}
.alt-btn {{ background: #1c1c1c; color: #fff; border: 1px solid #444; border-radius: 6px; padding: 5px 10px; cursor: pointer; display: flex; flex-direction: column; align-items: center; }}
.alt-btn:hover {{ border-color: #3b82f6; }}
.alt-glyph {{ font-family: 'InkTypePreviewFont', sans-serif; font-size: 28px; line-height: 1.2; }}
.alt-btn small {{ color: #9ca3af; font-size: 10.5px; }}
</style>
</head>
<body>
<div class="bar">
  <div class="title">{title} <span class="badge">{report['glyph_count']}</span></div>
  <label>{lbl_size} <input id="sz" type="range" min="18" max="140" value="56" oninput="box.style.fontSize=this.value+'px';szv.textContent=this.value+'px'"><span id="szv">56px</span></label>
  <label>{lbl_track} <input id="tr" type="range" min="-5" max="20" value="0" oninput="box.style.letterSpacing=this.value+'px'"></label>
  <label><input type="checkbox" id="f_kern" checked onchange="updFeat()"> kern</label>
  <label><input type="checkbox" id="f_liga" checked onchange="updFeat()"> liga</label>
  <label><input type="checkbox" id="f_dlig" onchange="updFeat()"> dlig</label>
  <label><input type="checkbox" id="f_calt" checked onchange="updFeat()"> calt</label>
  <label><input type="checkbox" id="f_salt" onchange="updFeat()"> salt</label>
</div>
<textarea id="box" spellcheck="false">{sample}</textarea>
{alt_section}
<script>
const box = document.getElementById('box');
const szv = document.getElementById('szv');
function updFeat() {{
  const f = [
    '"kern" ' + (document.getElementById('f_kern').checked ? 1 : 0),
    '"liga" ' + (document.getElementById('f_liga').checked ? 1 : 0),
    '"dlig" ' + (document.getElementById('f_dlig').checked ? 1 : 0),
    '"calt" ' + (document.getElementById('f_calt').checked ? 1 : 0),
    '"salt" ' + (document.getElementById('f_salt').checked ? 1 : 0),
  ];
  box.style.fontFeatureSettings = f.join(', ');
}}
function insertAlt(cp) {{
  const ch = String.fromCodePoint(cp);
  const s = box.selectionStart, e = box.selectionEnd;
  box.value = box.value.slice(0, s) + ch + box.value.slice(e);
  box.focus();
  box.selectionStart = box.selectionEnd = s + ch.length;
}}
</script>
</body>
</html>
"""
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    return html_path
