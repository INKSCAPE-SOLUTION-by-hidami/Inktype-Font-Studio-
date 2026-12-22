# -*- coding: utf-8 -*-
"""
svg_parser.py — Pembaca Vektor SVG Inkscape, Pre-Flight Sanitizer & Penanda Kanvas (v2.3)
-----------------------------------------------------------------------------------------
Fitur v2.3:
 - Kompatibel lintas versi Inkscape 1.3.x - 1.5.x (inkex + fallback pure-Python).
 - Pre-Flight Sanitizer untuk hasil Trace Bitmap (tutup open paths, hapus speckles mikro).
 - Deteksi objek <text> mentah yang belum di-Object to Path.
 - Anti-Tabrakan pada Label Penanda Biru di kanvas (vertical staggering + auto-scale).
 - Penambahan Inkscape Guides horizontal untuk baseline tiap baris.
"""

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import numpy as np

from .eye_features import CHARSET

SVG_NS = "http://www.w3.org/2000/svg"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
SODIPODI_NS = "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"

LABELS_LAYER_ID = "inktype_canvas_labels_layer"
LABELS_LAYER_NAME = "InkType Labels"


@dataclass
class RawVectorObject:
    """Satu objek vektor mentah hasil ekstraksi dari kanvas Inkscape (koordinat Y-up)."""
    obj_id: str
    subpaths: List[List[Tuple[str, Tuple[float, ...]]]]
    polylines: List[np.ndarray]
    bbox: Tuple[float, float, float, float]  # (xmin, ymin, xmax, ymax) in Y-up
    canvas_bbox_ydown: Tuple[float, float, float, float]  # (xmin, ymin, xmax, ymax) in SVG Y-down
    smart_batch_char: Optional[str] = None
    smart_batch_alt: int = 0
    raw_label: str = ""


def parse_smart_batch_label(label: str) -> Tuple[Optional[str], int]:
    """Mengurai nama objek dari panel Layers and Objects Inkscape untuk Smart Batch."""
    if not label:
        return None, 0
    s = label.strip()
    if not s:
        return None, 0

    if re.match(r"^(path|rect|circle|ellipse|polygon|polyline|g|use|text|tspan|layer)\d*$", s, re.I):
        return None, 0

    alt_idx = 0
    m_alt = re.match(r"^(.+?)[\._\-]alt(\d+)$", s, re.I)
    if m_alt:
        s = m_alt.group(1).strip()
        alt_idx = max(1, int(m_alt.group(2)))

    if s.lower().startswith("glyph:"):
        s = s[6:].strip()
    elif s.lower().startswith("liga:") or s.lower().startswith("dlig:"):
        s = s[5:].strip()
    elif s.startswith("#") and 2 <= len(s) <= 5:
        s = s[1:]

    if len(s) == 1 and (s in CHARSET or (33 <= ord(s) <= 126)):
        return s, alt_idx
    # Ligatur multi-karakter (2-4 huruf ASCII, misal fi, fl, ffi, ffl, Th, st)
    if 2 <= len(s) <= 4 and s.isalpha() and s.isascii():
        return s, alt_idx
    return None, 0


def flatten_subpaths_to_polylines(
    subpaths: List[List[Tuple[str, Tuple[float, ...]]]], steps: int = 8
) -> List[np.ndarray]:
    """Meratakan daftar subpath kubik menjadi poligon 2D float32 untuk ekstraksi fitur."""
    polylines = []
    for sp in subpaths:
        pts = []
        cur = (0.0, 0.0)
        start = (0.0, 0.0)
        for cmd, coords in sp:
            if cmd == "M":
                if len(pts) >= 3:
                    polylines.append(np.array(pts, dtype=np.float32))
                cur = (coords[0], coords[1])
                start = cur
                pts = [cur]
            elif cmd == "L":
                cur = (coords[0], coords[1])
                pts.append(cur)
            elif cmd == "C":
                x0, y0 = cur
                x1, y1, x2, y2, x3, y3 = coords
                for i in range(1, steps + 1):
                    t = i / float(steps)
                    mt = 1.0 - t
                    x = (mt ** 3) * x0 + 3 * (mt ** 2) * t * x1 + 3 * mt * (t ** 2) * x2 + (t ** 3) * x3
                    y = (mt ** 3) * y0 + 3 * (mt ** 2) * t * y1 + 3 * mt * (t ** 2) * y2 + (t ** 3) * y3
                    pts.append((x, y))
                cur = (x3, y3)
            elif cmd == "Z":
                if len(pts) >= 3:
                    polylines.append(np.array(pts, dtype=np.float32))
                pts = []
                cur = start
        if len(pts) >= 3:
            polylines.append(np.array(pts, dtype=np.float32))
    return polylines


def compute_subpaths_bbox(subpaths: List[List[Tuple[str, Tuple[float, ...]]]]) -> Optional[Tuple[float, float, float, float]]:
    """Menghitung bounding box akurat dari poligon yang diratakan."""
    polys = flatten_subpaths_to_polylines(subpaths, steps=10)
    if not polys:
        return None
    pts = np.vstack(polys)
    return (
        float(pts[:, 0].min()),
        float(pts[:, 1].min()),
        float(pts[:, 0].max()),
        float(pts[:, 1].max()),
    )


def _apply_affine_pt(x: float, y: float, m: Tuple[float, float, float, float, float, float]) -> Tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _mat_mul(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def parse_svg_transform(transform_str: str) -> Tuple[float, float, float, float, float, float]:
    """Mengurai atribut transform SVG (matrix, translate, scale, rotate, skewX, skewY)."""
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not transform_str:
        return m
    for kind, args_str in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", transform_str):
        nums = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", args_str)]
        t = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if kind == "matrix" and len(nums) == 6:
            t = tuple(nums)
        elif kind == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) > 1 else 0.0
            t = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif kind == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            t = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif kind == "rotate" and len(nums) >= 1:
            ang = math.radians(nums[0])
            ca, sa = math.cos(ang), math.sin(ang)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                t = _mat_mul((1, 0, 0, 1, cx, cy), _mat_mul((ca, sa, -sa, ca, 0, 0), (1, 0, 0, 1, -cx, -cy)))
            else:
                t = (ca, sa, -sa, ca, 0.0, 0.0)
        elif kind == "skewX" and len(nums) >= 1:
            t = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif kind == "skewY" and len(nums) >= 1:
            t = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        m = _mat_mul(m, t)
    return m


def _arc_to_cubics(x1, y1, rx, ry, phi_deg, large_arc, sweep, x2, y2):
    """Konversi busur elips SVG (A/a) menjadi daftar segmen kubik Bézier."""
    if abs(x1 - x2) < 1e-9 and abs(y1 - y2) < 1e-9:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx < 1e-9 or ry < 1e-9:
        return [("L", (x2, y2))]
    phi = math.radians(phi_deg % 360.0)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x1 - x2) * 0.5, (y1 - y2) * 0.5
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2

    lam = (x1p ** 2) / (rx ** 2) + (y1p ** 2) / (ry ** 2)
    if lam > 1.0:
        s = math.sqrt(lam)
        rx *= s
        ry *= s

    num = max(0.0, (rx * ry) ** 2 - (rx * y1p) ** 2 - (ry * x1p) ** 2)
    den = max(1e-12, (rx * y1p) ** 2 + (ry * x1p) ** 2)
    coef = math.sqrt(num / den)
    if large_arc == sweep:
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)
    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) * 0.5
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) * 0.5

    def vec_angle(ux, uy, vx, vy):
        dot = ux * vx + uy * vy
        nrm = max(1e-12, math.hypot(ux, uy) * math.hypot(vx, vy))
        ang = math.acos(max(-1.0, min(1.0, dot / nrm)))
        if ux * vy - uy * vx < 0:
            ang = -ang
        return ang

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = vec_angle(1.0, 0.0, ux, uy)
    dtheta = vec_angle(ux, uy, vx, vy)
    if not sweep and dtheta > 0:
        dtheta -= 2.0 * math.pi
    elif sweep and dtheta < 0:
        dtheta += 2.0 * math.pi

    n_seg = max(1, int(math.ceil(abs(dtheta) / (math.pi * 0.5))))
    delta = dtheta / n_seg
    alpha = (4.0 / 3.0) * math.tan(delta * 0.25)

    out = []
    for i in range(n_seg):
        t1 = theta1 + i * delta
        t2 = t1 + delta
        c1, s1 = math.cos(t1), math.sin(t1)
        c2, s2 = math.cos(t2), math.sin(t2)
        p1x, p1y = c1 - alpha * s1, s1 + alpha * c1
        p2x, p2y = c2 + alpha * s2, s2 - alpha * c2
        p3x, p3y = c2, s2

        def to_world(px, py):
            wx = cos_p * (px * rx) - sin_p * (py * ry) + cx
            wy = sin_p * (px * rx) + cos_p * (py * ry) + cy
            return wx, wy

        w1 = to_world(p1x, p1y)
        w2 = to_world(p2x, p2y)
        w3 = to_world(p3x, p3y)
        out.append(("C", (w1[0], w1[1], w2[0], w2[1], w3[0], w3[1])))
    return out


_TOKEN_RE = re.compile(r"[MmZzLlHhVvCcSsQqTtAa]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?")


def parse_svg_path_d(d_str: str) -> List[List[Tuple[str, Tuple[float, ...]]]]:
    """Parser SVG path d lengkap -> daftar subpath kubik dalam koordinat SVG asli (Y-down)."""
    tokens = _TOKEN_RE.findall(d_str or "")
    subpaths = []
    cur_sp = []
    i = 0
    n = len(tokens)
    cmd = None
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    last_ctrl = None
    last_cmd = ""

    def next_f():
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    while i < n:
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
        elif cmd is None:
            break

        if cmd in ("M", "m"):
            if cur_sp:
                subpaths.append(cur_sp)
                cur_sp = []
            x, y = next_f(), next_f()
            if cmd == "m":
                x += cx
                y += cy
            cx, cy = x, y
            sx, sy = x, y
            cur_sp.append(("M", (cx, cy)))
            last_ctrl = None
            last_cmd = cmd
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            x, y = next_f(), next_f()
            if cmd == "l":
                x += cx
                y += cy
            cx, cy = x, y
            cur_sp.append(("L", (cx, cy)))
            last_ctrl = None
            last_cmd = cmd
        elif cmd in ("H", "h"):
            x = next_f()
            if cmd == "h":
                x += cx
            cx = x
            cur_sp.append(("L", (cx, cy)))
            last_ctrl = None
            last_cmd = cmd
        elif cmd in ("V", "v"):
            y = next_f()
            if cmd == "v":
                y += cy
            cy = y
            cur_sp.append(("L", (cx, cy)))
            last_ctrl = None
            last_cmd = cmd
        elif cmd in ("C", "c"):
            x1, y1, x2, y2, x3, y3 = next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
            if cmd == "c":
                x1 += cx; y1 += cy; x2 += cx; y2 += cy; x3 += cx; y3 += cy
            cur_sp.append(("C", (x1, y1, x2, y2, x3, y3)))
            last_ctrl = (x2, y2)
            cx, cy = x3, y3
            last_cmd = cmd
        elif cmd in ("S", "s"):
            x2, y2, x3, y3 = next_f(), next_f(), next_f(), next_f()
            if cmd == "s":
                x2 += cx; y2 += cy; x3 += cx; y3 += cy
            if last_cmd in ("C", "c", "S", "s") and last_ctrl is not None:
                x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
            else:
                x1, y1 = cx, cy
            cur_sp.append(("C", (x1, y1, x2, y2, x3, y3)))
            last_ctrl = (x2, y2)
            cx, cy = x3, y3
            last_cmd = cmd
        elif cmd in ("Q", "q"):
            qx, qy, x3, y3 = next_f(), next_f(), next_f(), next_f()
            if cmd == "q":
                qx += cx; qy += cy; x3 += cx; y3 += cy
            x1 = cx + (2.0 / 3.0) * (qx - cx)
            y1 = cy + (2.0 / 3.0) * (qy - cy)
            x2 = x3 + (2.0 / 3.0) * (qx - x3)
            y2 = y3 + (2.0 / 3.0) * (qy - y3)
            cur_sp.append(("C", (x1, y1, x2, y2, x3, y3)))
            last_ctrl = (qx, qy)
            cx, cy = x3, y3
            last_cmd = cmd
        elif cmd in ("T", "t"):
            x3, y3 = next_f(), next_f()
            if cmd == "t":
                x3 += cx; y3 += cy
            if last_cmd in ("Q", "q", "T", "t") and last_ctrl is not None:
                qx, qy = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
            else:
                qx, qy = cx, cy
            x1 = cx + (2.0 / 3.0) * (qx - cx)
            y1 = cy + (2.0 / 3.0) * (qy - cy)
            x2 = x3 + (2.0 / 3.0) * (qx - x3)
            y2 = y3 + (2.0 / 3.0) * (qy - y3)
            cur_sp.append(("C", (x1, y1, x2, y2, x3, y3)))
            last_ctrl = (qx, qy)
            cx, cy = x3, y3
            last_cmd = cmd
        elif cmd in ("A", "a"):
            rx, ry, rot = next_f(), next_f(), next_f()
            large_arc = int(next_f()) != 0
            sweep = int(next_f()) != 0
            x2, y2 = next_f(), next_f()
            if cmd == "a":
                x2 += cx; y2 += cy
            segs = _arc_to_cubics(cx, cy, rx, ry, rot, large_arc, sweep, x2, y2)
            cur_sp.extend(segs)
            cx, cy = x2, y2
            last_ctrl = None
            last_cmd = cmd
        elif cmd in ("Z", "z"):
            cur_sp.append(("Z", ()))
            subpaths.append(cur_sp)
            cur_sp = []
            cx, cy = sx, sy
            last_ctrl = None
            last_cmd = cmd
            cmd = None
        else:
            break

    if cur_sp:
        cur_sp.append(("Z", ()))
        subpaths.append(cur_sp)
    return subpaths


def _shape_element_to_subpaths_ydown(elem) -> List[List[Tuple[str, Tuple[float, ...]]]]:
    tag = elem.tag.split("}")[-1] if isinstance(elem.tag, str) else ""
    if tag == "path":
        return parse_svg_path_d(elem.get("d", ""))
    elif tag == "rect":
        x = float(elem.get("x", 0.0))
        y = float(elem.get("y", 0.0))
        w = float(elem.get("width", 0.0))
        h = float(elem.get("height", 0.0))
        if w <= 0 or h <= 0:
            return []
        return [[("M", (x, y)), ("L", (x + w, y)), ("L", (x + w, y + h)), ("L", (x, y + h)), ("Z", ())]]
    elif tag in ("circle", "ellipse"):
        cx = float(elem.get("cx", 0.0))
        cy = float(elem.get("cy", 0.0))
        if tag == "circle":
            rx = ry = float(elem.get("r", 0.0))
        else:
            rx = float(elem.get("rx", 0.0))
            ry = float(elem.get("ry", 0.0))
        if rx <= 0 or ry <= 0:
            return []
        k = 0.5522847498307936
        kx, ky = rx * k, ry * k
        return [[
            ("M", (cx + rx, cy)),
            ("C", (cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry)),
            ("C", (cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy)),
            ("C", (cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry)),
            ("C", (cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy)),
            ("Z", ()),
        ]]
    elif tag in ("polygon", "polyline"):
        pts_str = elem.get("points", "")
        nums = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", pts_str)]
        if len(nums) < 6:
            return []
        sp = [("M", (nums[0], nums[1]))]
        for k in range(2, len(nums) - 1, 2):
            sp.append(("L", (nums[k], nums[k + 1])))
        sp.append(("Z", ()))
        return [sp]
    return []


def _transform_subpaths_to_yup(subpaths_ydown, matrix) -> Tuple[List, List]:
    sp_yup = []
    sp_ydown = []
    for sp in subpaths_ydown:
        cur_up = []
        cur_dn = []
        for cmd, coords in sp:
            if cmd in ("M", "L"):
                wx, wy = _apply_affine_pt(coords[0], coords[1], matrix)
                cur_dn.append((cmd, (wx, wy)))
                cur_up.append((cmd, (wx, -wy)))
            elif cmd == "C":
                w1 = _apply_affine_pt(coords[0], coords[1], matrix)
                w2 = _apply_affine_pt(coords[2], coords[3], matrix)
                w3 = _apply_affine_pt(coords[4], coords[5], matrix)
                cur_dn.append(("C", (w1[0], w1[1], w2[0], w2[1], w3[0], w3[1])))
                cur_up.append(("C", (w1[0], -w1[1], w2[0], -w2[1], w3[0], -w3[1])))
            elif cmd == "Z":
                cur_dn.append(("Z", ()))
                cur_up.append(("Z", ()))
        if cur_up:
            sp_yup.append(cur_up)
            sp_ydown.append(cur_dn)
    return sp_yup, sp_ydown


def _get_element_world_matrix(elem) -> Tuple[float, float, float, float, float, float]:
    """Menghitung transformasi komposit dari root SVG hingga elemen (Inkscape 1.3 - 1.5)."""
    if hasattr(elem, "composed_transform"):
        try:
            tr = elem.composed_transform()
            return (float(tr.a), float(tr.b), float(tr.c), float(tr.d), float(tr.e), float(tr.f))
        except Exception:
            pass
    chain = []
    cur = elem
    while cur is not None:
        t_str = cur.get("transform", "")
        if t_str:
            chain.append(parse_svg_transform(t_str))
        cur = cur.getparent() if hasattr(cur, "getparent") else None
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for tm in reversed(chain):
        m = _mat_mul(m, tm)
    return m


def _collect_group_subpaths_yup(group_elem) -> Tuple[List, List]:
    all_up, all_dn = [], []
    for child in group_elem:
        tag = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
        if tag == "g":
            u, d = _collect_group_subpaths_yup(child)
            all_up.extend(u)
            all_dn.extend(d)
        elif tag in ("path", "rect", "circle", "ellipse", "polygon", "polyline"):
            raw = _shape_element_to_subpaths_ydown(child)
            if raw:
                mat = _get_element_world_matrix(child)
                u, d = _transform_subpaths_to_yup(raw, mat)
                all_up.extend(u)
                all_dn.extend(d)
    return all_up, all_dn


def sanitize_subpaths(
    subpaths: List[List[Tuple[str, Tuple[float, ...]]]],
    min_area_ratio: float = 0.0012,
) -> List[List[Tuple[str, Tuple[float, ...]]]]:
    """
    Pre-Flight Sanitizer untuk hasil Trace Bitmap & path mentah:
    1. Menutup kurva terbuka (open paths) secara otomatis dengan perintah Z.
    2. Menghapus subpath debu mikroskopis (speckles) di bawah ambang luas minimum.
    """
    if not subpaths:
        return []

    closed_sps = []
    areas = []
    bboxes = []
    for sp in subpaths:
        if not sp:
            continue
        cur = list(sp)
        if cur[-1][0] != "Z":
            cur.append(("Z", ()))
        polys = flatten_subpaths_to_polylines([cur], steps=6)
        if not polys:
            continue
        pts = polys[0]
        x, y = pts[:, 0], pts[:, 1]
        area = abs(0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)))
        closed_sps.append(cur)
        areas.append(area)
        bboxes.append((float(x.min()), float(y.min()), float(x.max()), float(y.max())))

    if not closed_sps:
        return []
    if len(closed_sps) == 1:
        return closed_sps

    gx0 = min(b[0] for b in bboxes)
    gy0 = min(b[1] for b in bboxes)
    gx1 = max(b[2] for b in bboxes)
    gy1 = max(b[3] for b in bboxes)
    total_box_area = max((gx1 - gx0) * (gy1 - gy0), 1e-3)
    min_area = max(1e-4, total_box_area * min_area_ratio)

    cleaned = [sp for sp, a in zip(closed_sps, areas) if a >= min_area]
    if not cleaned:
        best_idx = int(np.argmax(areas))
        return [closed_sps[best_idx]]
    return cleaned


def inspect_selection_warnings(elements: List) -> Dict[str, int]:
    """Mendeteksi objek <text> mentah yang belum dikonversi ke Path (Object to Path)."""
    raw_text_count = 0
    for elem in elements:
        tag = elem.tag.split("}")[-1] if isinstance(elem.tag, str) else ""
        if tag in ("text", "flowRoot"):
            raw_text_count += 1
        elif tag == "g":
            for child in elem.iter():
                ctag = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
                if ctag in ("text", "flowRoot"):
                    raw_text_count += 1
                    break
    return {"raw_text_count": raw_text_count}


def extract_selected_objects(elements: List) -> List[RawVectorObject]:
    """Mengekstrak objek vektor terseleksi (Inkscape 1.3 - 1.5) + Pre-Flight Sanitizer."""
    results: List[RawVectorObject] = []
    for idx, elem in enumerate(elements):
        tag = elem.tag.split("}")[-1] if isinstance(elem.tag, str) else ""
        if tag == "g":
            sp_up, sp_dn = _collect_group_subpaths_yup(elem)
        elif tag in ("path", "rect", "circle", "ellipse", "polygon", "polyline"):
            raw = _shape_element_to_subpaths_ydown(elem)
            if not raw:
                continue
            mat = _get_element_world_matrix(elem)
            sp_up, sp_dn = _transform_subpaths_to_yup(raw, mat)
        else:
            continue

        sp_up = sanitize_subpaths(sp_up)
        if not sp_up:
            continue

        polys_up = flatten_subpaths_to_polylines(sp_up, steps=8)
        if not polys_up:
            continue

        pts_up = np.vstack(polys_up)
        bbox_up = (
            float(pts_up[:, 0].min()),
            float(pts_up[:, 1].min()),
            float(pts_up[:, 0].max()),
            float(pts_up[:, 1].max()),
        )
        bbox_dn = (bbox_up[0], -bbox_up[3], bbox_up[2], -bbox_up[1])

        raw_label = elem.get(f"{{{INKSCAPE_NS}}}label") or ""
        sb_char, sb_alt = parse_smart_batch_label(raw_label)
        obj_id = elem.get("id") or f"obj_{idx}"

        results.append(
            RawVectorObject(
                obj_id=obj_id,
                subpaths=sp_up,
                polylines=polys_up,
                bbox=bbox_up,
                canvas_bbox_ydown=bbox_dn,
                smart_batch_char=sb_char,
                smart_batch_alt=sb_alt,
                raw_label=raw_label,
            )
        )
    return results


def remove_canvas_labels_layer(svg_root) -> None:
    """Menghapus layer penanda 'InkType Labels' dan Inkscape Guides buatan InkType bila ada."""
    if svg_root is None:
        return
    for child in list(svg_root):
        if child.get("id") == LABELS_LAYER_ID or child.get(f"{{{INKSCAPE_NS}}}label") == LABELS_LAYER_NAME:
            svg_root.remove(child)
        elif child.tag == f"{{{SODIPODI_NS}}}namedview":
            for gnode in list(child):
                if gnode.tag == f"{{{SODIPODI_NS}}}guide" and (gnode.get("id") or "").startswith("inktype_guide_"):
                    child.remove(gnode)


def apply_canvas_labels_layer(svg_root, glyphs: List, add_guides: bool = True) -> None:
    """
    Membuat/memperbarui layer terkunci 'InkType Labels' di kanvas Inkscape dengan:
    - Algoritma Anti-Tabrakan bounding-box (vertical staggering + auto-scale)
    - Garis bantu biru horizontal (Inkscape Guides) untuk baseline tiap baris
    """
    if svg_root is None:
        return
    remove_canvas_labels_layer(svg_root)
    if not glyphs:
        return

    from lxml import etree

    layer = etree.SubElement(svg_root, f"{{{SVG_NS}}}g")
    layer.set("id", LABELS_LAYER_ID)
    layer.set(f"{{{INKSCAPE_NS}}}groupmode", "layer")
    layer.set(f"{{{INKSCAPE_NS}}}label", LABELS_LAYER_NAME)
    layer.set(f"{{{SODIPODI_NS}}}insensitive", "true")

    ordered = sorted(
        enumerate(glyphs),
        key=lambda item: (round(item[1].canvas_bbox_ydown[3], 1), item[1].canvas_bbox_ydown[0]),
    )
    placed_boxes: List[Tuple[float, float, float, float]] = []

    for idx, g in ordered:
        bx0, by0, bx1, by1 = g.canvas_bbox_ydown
        h = max(by1 - by0, 1.0)
        font_sz = max(4.0, min(h * 0.24, 18.0))
        cx = (bx0 + bx1) * 0.5
        ty = by1 + font_sz * 1.15

        label_txt = f"[{g.char}]" if g.alt_index == 0 else f"[{g.char}.{g.alt_index}]"
        est_w = max(font_sz * 1.2, len(label_txt) * font_sz * 0.62)

        for attempt in range(4):
            lx0, lx1 = cx - est_w * 0.52, cx + est_w * 0.52
            ly0, ly1 = ty - font_sz * 0.9, ty + font_sz * 0.2
            collided = any(
                not (lx1 < px0 or lx0 > px1 or ly1 < py0 or ly0 > py1)
                for (px0, py0, px1, py1) in placed_boxes
            )
            if not collided:
                break
            if attempt < 2:
                ty += font_sz * 1.15
            else:
                font_sz = max(3.5, font_sz * 0.82)
                est_w = max(font_sz * 1.2, len(label_txt) * font_sz * 0.62)
                ty += font_sz * 1.10

        placed_boxes.append((cx - est_w * 0.52, ty - font_sz * 0.9, cx + est_w * 0.52, ty + font_sz * 0.2))
        color = "#d97706" if (g.confidence < 0.75 and not g.locked) else "#2563eb"

        txt = etree.SubElement(layer, f"{{{SVG_NS}}}text")
        txt.set("id", f"inktype_lbl_{idx}")
        txt.set("x", f"{cx:.2f}")
        txt.set("y", f"{ty:.2f}")
        txt.set("text-anchor", "middle")
        txt.set(
            "style",
            f"font-family:sans-serif;font-size:{font_sz:.2f}px;font-weight:bold;"
            f"fill:{color};fill-opacity:0.85;stroke:none;",
        )
        txt.text = label_txt

    if add_guides:
        namedview = svg_root.find(f"{{{SODIPODI_NS}}}namedview")
        if namedview is not None:
            seen_rows: Dict[int, float] = {}
            for g in glyphs:
                if g.row_index not in seen_rows:
                    seen_rows[g.row_index] = g.row_baseline_y
            for r_idx, base_yup in sorted(seen_rows.items()):
                base_ydown = -base_yup
                guide = etree.SubElement(namedview, f"{{{SODIPODI_NS}}}guide")
                guide.set("id", f"inktype_guide_row_{r_idx}")
                guide.set("position", f"0,{base_ydown:.2f}")
                guide.set("orientation", "0,1")
                guide.set(f"{{{INKSCAPE_NS}}}label", f"Baseline R{r_idx + 1}")
                guide.set(f"{{{INKSCAPE_NS}}}color", "rgb(37,99,235)")


def extract_objects_from_svg_bytes(svg_bytes: bytes) -> List[RawVectorObject]:
    """
    Mengurai potongan XML SVG dari clipboard Inkscape (Ctrl+C / Copy)
    menjadi daftar RawVectorObject siap pindai.
    """
    if not svg_bytes:
        return []
    try:
        from lxml import etree
        parser = etree.XMLParser(recover=True, remove_comments=True)
        root = etree.fromstring(svg_bytes, parser=parser)
    except Exception:
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(svg_bytes)
        except Exception:
            return []

    if root is None:
        return []

    skip_tags = {"defs", "metadata", "namedview", "title", "desc", "style"}
    drawable_tags = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "g"}
    elements = []

    def _collect(node):
        for child in node:
            tag = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
            if tag in skip_tags or tag not in drawable_tags:
                continue
            if tag == "g":
                gmode = child.get(f"{{{INKSCAPE_NS}}}groupmode", "")
                if gmode == "layer":
                    _collect(child)
                    continue
            elements.append(child)

    _collect(root)
    if not elements:
        return []
    return extract_selected_objects(elements)
