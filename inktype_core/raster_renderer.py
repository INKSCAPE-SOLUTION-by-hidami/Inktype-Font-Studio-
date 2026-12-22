# -*- coding: utf-8 -*-
"""
raster_renderer.py — Renderer Vektor Pure-NumPy -> GdkPixbuf (v2.3.10)
----------------------------------------------------------------------
Menggambar kurva vektor glif langsung ke buffer RGBA NumPy dengan 2x anti-aliasing
(aturan even-odd) lalu mengonversinya menjadi GdkPixbuf.Pixbuf.
100% bebas dari bug `cairo.Context` foreign struct & `librsvg` di Inkscape 1.3 - 1.5.
"""

import math
from typing import Dict, List, Optional, Tuple
import numpy as np

from .metrics_engine import (
    compute_optical_sidebearing,
    compute_target_ymin,
)


def _subpaths_to_screen_polys(
    subpaths,
    sx: float,
    sy: float,
    tx: float,
    ty: float,
    shear_x: float = 0.0,
    steps: int = 8,
) -> List[np.ndarray]:
    """Konversi subpath kubik Y-up ke poligon layar (Y-down: y = ty - y_up * sy)."""
    polys: List[np.ndarray] = []
    for sp in subpaths:
        pts = []
        cur = (0.0, 0.0)
        start = (0.0, 0.0)
        for cmd, coords in sp:
            if cmd == "M":
                if len(pts) >= 3:
                    polys.append(np.array(pts, dtype=np.float32))
                cur = (coords[0], coords[1])
                start = cur
                x = cur[0] * sx + shear_x * (cur[1] * sy) + tx
                y = ty - cur[1] * sy
                pts = [(x, y)]
            elif cmd == "L":
                cur = (coords[0], coords[1])
                x = cur[0] * sx + shear_x * (cur[1] * sy) + tx
                y = ty - cur[1] * sy
                pts.append((x, y))
            elif cmd == "C":
                x0, y0 = cur
                x1, y1, x2, y2, x3, y3 = coords
                for i in range(1, steps + 1):
                    t = i / float(steps)
                    mt = 1.0 - t
                    ux = (mt ** 3) * x0 + 3 * (mt ** 2) * t * x1 + 3 * mt * (t ** 2) * x2 + (t ** 3) * x3
                    uy = (mt ** 3) * y0 + 3 * (mt ** 2) * t * y1 + 3 * mt * (t ** 2) * y2 + (t ** 3) * y3
                    x = ux * sx + shear_x * (uy * sy) + tx
                    y = ty - uy * sy
                    pts.append((x, y))
                cur = (x3, y3)
            elif cmd == "Z":
                if len(pts) >= 3:
                    polys.append(np.array(pts, dtype=np.float32))
                pts = []
                cur = start
        if len(pts) >= 3:
            polys.append(np.array(pts, dtype=np.float32))
    return polys


def _rasterize_polys_even_odd(
    polys: List[np.ndarray],
    w: int,
    h: int,
    supersample: int = 2,
    dilate_px: float = 0.0,
) -> np.ndarray:
    """
    Merasterisasi daftar poligon tertutup ke alpha mask float32 (h, w) [0..1]
    menggunakan scanline even-odd fill rule + supersampling.
    """
    ss = max(1, int(supersample))
    sw, sh = w * ss, h * ss
    mask = np.zeros((sh, sw), dtype=np.uint8)
    if not polys:
        return np.zeros((h, w), dtype=np.float32)

    edges_x0, edges_y0, edges_x1, edges_y1 = [], [], [], []
    for p in polys:
        if len(p) < 3:
            continue
        p_ss = p * float(ss)
        p_next = np.roll(p_ss, -1, axis=0)
        dy = p_next[:, 1] - p_ss[:, 1]
        valid = np.abs(dy) > 1e-5
        if not np.any(valid):
            continue
        edges_x0.append(p_ss[valid, 0])
        edges_y0.append(p_ss[valid, 1])
        edges_x1.append(p_next[valid, 0])
        edges_y1.append(p_next[valid, 1])

    if not edges_x0:
        return np.zeros((h, w), dtype=np.float32)

    x0 = np.concatenate(edges_x0)
    y0 = np.concatenate(edges_y0)
    x1 = np.concatenate(edges_x1)
    y1 = np.concatenate(edges_y1)

    ymin_all = max(0, int(math.floor(float(min(y0.min(), y1.min())))))
    ymax_all = min(sh - 1, int(math.ceil(float(max(y0.max(), y1.max())))))
    if ymin_all > ymax_all:
        return np.zeros((h, w), dtype=np.float32)

    swap = y0 > y1
    ya = np.where(swap, y1, y0)
    yb = np.where(swap, y0, y1)
    xa = np.where(swap, x1, x0)
    xb = np.where(swap, x0, x1)
    inv_dy = (xb - xa) / (yb - ya)

    for y in range(ymin_all, ymax_all + 1):
        yc = y + 0.5
        hit = (ya <= yc) & (yb > yc)
        if not np.any(hit):
            continue
        xs = xa[hit] + (yc - ya[hit]) * inv_dy[hit]
        xs.sort()
        n_xs = len(xs)
        for k in range(0, n_xs - 1, 2):
            c0 = max(0, int(math.ceil(xs[k] - 0.5)))
            c1 = min(sw, int(math.ceil(xs[k + 1] - 0.5)))
            if c1 > c0:
                mask[y, c0:c1] ^= 1

    # Penebalan kontinu mulus berbasis jarak radial 8-arah + bobot pecahan
    dilate_f = max(0.0, float(dilate_px))
    if dilate_f > 1e-4:
        rad_ss = min(dilate_f * ss, 16.0)
        r_full = int(math.floor(rad_ss))
        frac = min(max(rad_ss - r_full, 0.0), 1.0)
        m = mask.astype(np.float32)

        def _shift_max(arr: np.ndarray, dy: int, dx: int, weight: float = 1.0) -> np.ndarray:
            out = np.zeros_like(arr)
            src_y0 = max(0, -dy)
            src_y1 = arr.shape[0] - max(0, dy)
            dst_y0 = max(0, dy)
            dst_y1 = arr.shape[0] - max(0, -dy)
            src_x0 = max(0, -dx)
            src_x1 = arr.shape[1] - max(0, dx)
            dst_x0 = max(0, dx)
            dst_x1 = arr.shape[1] - max(0, -dx)
            if src_y1 > src_y0 and src_x1 > src_x0:
                out[dst_y0:dst_y1, dst_x0:dst_x1] = arr[src_y0:src_y1, src_x0:src_x1] * weight
            return out

        dirs_8 = [
            (-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
            (-1, -1, 0.7071), (-1, 1, 0.7071), (1, -1, 0.7071), (1, 1, 0.7071),
        ]
        for _ in range(r_full):
            cur_max = m
            for dy, dx, w_d in dirs_8:
                cur_max = np.maximum(cur_max, _shift_max(m, dy, dx, w_d))
            m = cur_max

        if frac > 1e-3:
            cur_max = m
            for dy, dx, w_d in dirs_8:
                cur_max = np.maximum(cur_max, _shift_max(m, dy, dx, frac * w_d))
            m = cur_max

        if ss > 1:
            alpha = m.reshape(h, ss, w, ss).mean(axis=(1, 3)).astype(np.float32)
        else:
            alpha = np.clip(m, 0.0, 1.0).astype(np.float32)
        return alpha

    if ss > 1:
        alpha = mask.reshape(h, ss, w, ss).mean(axis=(1, 3)).astype(np.float32)
    else:
        alpha = mask.astype(np.float32)
    return alpha


def _blend_alpha(buf: np.ndarray, alpha: np.ndarray, rgb: Tuple[int, int, int]) -> None:
    """Alpha-blend warna RGB ke buffer uint8 RGBA (h, w, 4) secara in-place."""
    nz = alpha > 0.001
    if not np.any(nz):
        return
    a = alpha[nz, None]
    fg = np.array(rgb, dtype=np.float32)[None, :]
    bg = buf[nz, :3].astype(np.float32)
    buf[nz, :3] = np.clip(bg * (1.0 - a) + fg * a, 0, 255).astype(np.uint8)


def _draw_hline(buf: np.ndarray, y: int, rgba: Tuple[int, int, int, float], dashed: bool = False) -> None:
    h, w, _ = buf.shape
    if y < 0 or y >= h:
        return
    r, g, b, a = rgba
    if dashed:
        xs = np.arange(w)
        sel = (xs % 8) < 4
        bg = buf[y, sel, :3].astype(np.float32)
        fg = np.array([r, g, b], dtype=np.float32)
        buf[y, sel, :3] = np.clip(bg * (1.0 - a) + fg * a, 0, 255).astype(np.uint8)
    else:
        bg = buf[y, :, :3].astype(np.float32)
        fg = np.array([r, g, b], dtype=np.float32)
        buf[y, :, :3] = np.clip(bg * (1.0 - a) + fg * a, 0, 255).astype(np.uint8)


def rgba_array_to_pixbuf(buf: np.ndarray):
    """Mengonversi numpy array uint8 (h, w, 4) menjadi GdkPixbuf.Pixbuf secara aman."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib

    h, w, _ = buf.shape
    raw_bytes = GLib.Bytes.new(np.ascontiguousarray(buf, dtype=np.uint8).tobytes())
    return GdkPixbuf.Pixbuf.new_from_bytes(
        raw_bytes,
        GdkPixbuf.Colorspace.RGB,
        True,
        8,
        w,
        h,
        w * 4,
    )


def render_glyph_thumb_pixbuf(glyph, is_dark: bool, size: int = 56):
    """Merender 1 kartu thumbnail glif (Tab 1) ke GdkPixbuf."""
    w = h = max(16, int(size))
    bg = (38, 38, 41) if is_dark else (247, 247, 250)
    fg = (238, 240, 245) if is_dark else (28, 30, 36)

    buf = np.empty((h, w, 4), dtype=np.uint8)
    buf[:, :, 0], buf[:, :, 1], buf[:, :, 2], buf[:, :, 3] = bg[0], bg[1], bg[2], 255

    gx0, gy0, gx1, gy1 = glyph.bbox
    gw = max(gx1 - gx0, 1e-3)
    gh = max(gy1 - gy0, 1e-3)
    pad = 6.0
    scale = min((w - 2.0 * pad) / gw, (h - 2.0 * pad) / gh)
    cx = 0.5 * (gx0 + gx1)
    cy = 0.5 * (gy0 + gy1)
    tx = w * 0.5 - cx * scale
    ty = h * 0.5 + cy * scale

    polys = _subpaths_to_screen_polys(glyph.subpaths, scale, scale, tx, ty, steps=6)
    alpha = _rasterize_polys_even_odd(polys, w, h, supersample=2)
    _blend_alpha(buf, alpha, fg)
    return rgba_array_to_pixbuf(buf)


def render_live_preview_pixbuf(
    w: int,
    h: int,
    text: str,
    glyph_by_char: Dict,
    preset,
    scale_1000: float,
    settings,
    kerning_pairs: Dict[str, int],
    selected_uid: Optional[str],
    zoom: float,
    is_dark: bool,
):
    """Merender Pratinjau Langsung (Tab 2) beserta garis metrik ke GdkPixbuf."""
    w = max(64, int(w))
    h = max(64, int(h))
    bg = (30, 30, 33) if is_dark else (252, 252, 255)
    fg_norm = (242, 244, 248) if is_dark else (20, 22, 28)
    fg_sel = (64, 148, 250)

    buf = np.empty((h, w, 4), dtype=np.uint8)
    buf[:, :, 0], buf[:, :, 1], buf[:, :, 2], buf[:, :, 3] = bg[0], bg[1], bg[2], 255

    base_px_per_1000 = min(h * 0.62, 165.0)
    sc = (base_px_per_1000 * zoom) / 1000.0
    mid_metric_1000 = 0.5 * (preset.sCapHeight + preset.sTypoDescender)
    baseline_y = h * 0.52 + mid_metric_1000 * sc

    guides = [
        (preset.sCapHeight, (76, 153, 250, 0.55), True),
        (preset.sxHeight, (51, 199, 158, 0.48), True),
        (0, (245, 122, 64, 0.80), False),
        (preset.sTypoDescender, (184, 122, 245, 0.52), True),
    ]
    for y_val, rgba, dashed in guides:
        sy = int(round(baseline_y - y_val * sc))
        _draw_hline(buf, sy, rgba, dashed=dashed)

    if glyph_by_char:
        shear_x = (
            math.tan(math.radians(settings.italic_angle))
            if (settings.auto_italic and abs(settings.italic_angle) > 0.2)
            else 0.0
        )
        do_bold = settings.auto_bold and settings.bold_amount > 0.5
        dilate_px = min(4.0, max(0.0, float(settings.bold_amount) * sc * 0.32)) if do_bold else 0.0
        ws_1000 = settings.word_space if settings.word_space is not None else preset.space
        is_mono = (settings.preset_key == "monospace")

        pen_x = 24.0
        txt = text or "Abcdefg 123"
        polys_norm: List[np.ndarray] = []
        polys_sel: List[np.ndarray] = []

        for i, ch in enumerate(txt):
            if ch == " ":
                pen_x += ws_1000 * sc
                continue
            g = glyph_by_char.get(ch)
            if g is None:
                pen_x += (ws_1000 * 0.65) * sc
                continue

            gx0, gy0, gx1, gy1 = g.bbox
            gw_1000 = max((gx1 - gx0) * scale_1000, 10.0)
            gh_1000 = max((gy1 - gy0) * scale_1000, 10.0)
            nat_ymin = (gy0 - g.row_baseline_y) * scale_1000
            tymin = compute_target_ymin(g.v_align, gh_1000, preset, nat_ymin, g.y_offset, g.char[0])

            sb_1000 = compute_optical_sidebearing(g.char[0], preset, settings.sidebearing)
            if is_mono:
                adv_1000 = max(float(preset.space), gw_1000 + 40.0)
                lsb_1000 = (adv_1000 - gw_1000) * 0.5
            else:
                lsb_1000 = float(sb_1000)
                adv_1000 = gw_1000 + 2.0 * sb_1000

            s_tot = scale_1000 * sc
            tx = pen_x + (lsb_1000 - gx0 * scale_1000 + shear_x * (tymin - gy0 * scale_1000)) * sc
            ty = baseline_y - (tymin - gy0 * scale_1000) * sc

            if pen_x < w + 80:
                g_polys = _subpaths_to_screen_polys(g.subpaths, s_tot, s_tot, tx, ty, shear_x=shear_x, steps=6)
                if selected_uid is not None and g.uid == selected_uid:
                    polys_sel.extend(g_polys)
                else:
                    polys_norm.extend(g_polys)

            kern_adj = kerning_pairs.get(ch + txt[i + 1], 0) if (i + 1 < len(txt)) else 0
            pen_x += (adv_1000 + kern_adj) * sc

        if polys_norm:
            a_norm = _rasterize_polys_even_odd(polys_norm, w, h, supersample=2, dilate_px=dilate_px)
            _blend_alpha(buf, a_norm, fg_norm)
        if polys_sel:
            a_sel = _rasterize_polys_even_odd(polys_sel, w, h, supersample=2, dilate_px=dilate_px)
            _blend_alpha(buf, a_sel, fg_sel)

    return rgba_array_to_pixbuf(buf)


def render_kerning_pair_pixbuf(
    w: int,
    h: int,
    pair: str,
    glyph_by_char: Dict,
    preset,
    scale_1000: float,
    settings,
    kern_val: int,
    is_dark: bool,
):
    """Merender 2 huruf pasangan kerning (Tab 3) ke GdkPixbuf."""
    w = max(64, int(w))
    h = max(64, int(h))
    bg = (30, 30, 33) if is_dark else (252, 252, 255)
    fg1 = (242, 244, 248) if is_dark else (20, 22, 28)
    fg2 = (64, 148, 250)

    buf = np.empty((h, w, 4), dtype=np.uint8)
    buf[:, :, 0], buf[:, :, 1], buf[:, :, 2], buf[:, :, 3] = bg[0], bg[1], bg[2], 255

    g1 = glyph_by_char.get(pair[0]) if len(pair) == 2 else None
    g2 = glyph_by_char.get(pair[1]) if len(pair) == 2 else None
    if g1 is None or g2 is None:
        return rgba_array_to_pixbuf(buf)

    px_per_1000 = min(h * 0.62, 220.0)
    sc = px_per_1000 / 1000.0
    mid_m = 0.5 * (preset.sCapHeight + preset.sTypoDescender)
    base_y = h * 0.55 + mid_m * sc

    _draw_hline(buf, int(round(base_y)), (245, 122, 64, 0.78), dashed=False)

    sb1 = compute_optical_sidebearing(g1.char[0], preset, settings.sidebearing)
    sb2 = compute_optical_sidebearing(g2.char[0], preset, settings.sidebearing)
    gw1 = max((g1.bbox[2] - g1.bbox[0]) * scale_1000, 10.0)
    gw2 = max((g2.bbox[2] - g2.bbox[0]) * scale_1000, 10.0)
    adv1 = gw1 + 2.0 * sb1
    adv2 = gw2 + 2.0 * sb2
    total_w = (adv1 + kern_val + adv2) * sc
    start_x = (w - total_w) * 0.5
    s_tot = scale_1000 * sc

    for g, pen_x, sb, color in [
        (g1, start_x, sb1, fg1),
        (g2, start_x + (adv1 + kern_val) * sc, sb2, fg2),
    ]:
        gx0, gy0, gx1, gy1 = g.bbox
        gh_1000 = max((gy1 - gy0) * scale_1000, 10.0)
        nat_ymin = (gy0 - g.row_baseline_y) * scale_1000
        tymin = compute_target_ymin(g.v_align, gh_1000, preset, nat_ymin, g.y_offset, g.char[0])
        tx = pen_x + (sb - gx0 * scale_1000) * sc
        ty = base_y - (tymin - gy0 * scale_1000) * sc
        polys = _subpaths_to_screen_polys(g.subpaths, s_tot, s_tot, tx, ty, steps=7)
        alpha = _rasterize_polys_even_odd(polys, w, h, supersample=2)
        _blend_alpha(buf, alpha, color)

    return rgba_array_to_pixbuf(buf)
