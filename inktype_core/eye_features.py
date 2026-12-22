# -*- coding: utf-8 -*-
"""
eye_features.py — "Mata" Ekstraktor Fitur Vektor untuk InkType Font Studio v2.2
100% Pure Python + NumPy (zero OpenCV / SciPy / PIL / PyTorch runtime dependency).

Mengubah kontur poligon vektor (dari SVG Inkscape maupun fontTools) menjadi
vektor fitur 220-dimensi:
  - 128 dim: Signed HOG (4x4 sel x 8 arah gradien, ter-normalisasi)
  -  64 dim: Peta kepadatan spasial 8x8 (dari rasterisasi anti-alias 64x64 -> 32x32)
  -  28 dim: Topologi vektor asli (lubang, komponen, posisi titik/lubang),
             geometri bentuk (aspek, simetri, pusat massa), & anatomi baris.
"""

import math
import numpy as np

FEATURE_VERSION = "v2.2-eye-220"
FEATURE_DIM = 220

CHARSET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
    "0123456789"
    ".,!?;:-\"'()[]/&@#%+$*=_~^<>"
)


def _signed_area(pts):
    """Luas bertanda poligon 2D (shoelace formula)."""
    x = pts[:, 0]
    y = pts[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def _point_in_polygon(px, py, poly):
    """Uji titik di dalam poligon (ray-casting even-odd)."""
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


def _clean_contours(contours):
    """Normalisasi daftar kontur menjadi list of float32 ndarray (N, 2) minimal 3 titik."""
    cleaned = []
    for c in contours:
        arr = np.asarray(c, dtype=np.float32)
        if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] < 3:
            continue
        # Hapus titik duplikat berurutan
        diff = np.diff(arr, axis=0, append=arr[:1])
        keep = (diff[:, 0] ** 2 + diff[:, 1] ** 2) > 1e-10
        arr = arr[keep]
        if arr.shape[0] >= 3 and abs(_signed_area(arr)) > 1e-6:
            cleaned.append(arr)
    return cleaned


def analyze_topology(contours, bbox):
    """
    Analisis topologi vektor murni via penyarangan poligon (nesting parity):
      - Kedalaman genap (0, 2, ...) = kontur luar (solid)
      - Kedalaman ganjil (1, 3, ...) = lubang (hole)
    Mengembalikan statistik lubang & komponen terpisah secara deterministik.
    """
    xmin, ymin, xmax, ymax = bbox
    w = max(xmax - xmin, 1e-6)
    h = max(ymax - ymin, 1e-6)

    n = len(contours)
    if n == 0:
        return {
            "n_holes": 0, "n_outer": 0,
            "hole_x_mean": 0.5, "hole_y_mean": 0.5, "hole_y_spread": 0.0,
            "hole_area_ratio": 0.0, "small_comp_ratio": 0.0, "small_comp_y": 0.5,
            "perimeter": 0.0,
        }

    areas = np.array([abs(_signed_area(c)) for c in contours], dtype=np.float64)
    bboxes = np.array(
        [[c[:, 0].min(), c[:, 1].min(), c[:, 0].max(), c[:, 1].max()] for c in contours],
        dtype=np.float64,
    )
    centroids = np.array([c.mean(axis=0) for c in contours], dtype=np.float64)

    # Filter kontur mikro noise (< 0.25% dari luas kontur terbesar)
    max_area = float(areas.max()) if n > 0 else 0.0
    valid_idx = [i for i in range(n) if areas[i] >= max_area * 0.0025]
    if not valid_idx:
        valid_idx = [int(np.argmax(areas))]

    # Hitung kedalaman penyarangan tiap kontur
    depths = {}
    for i in valid_idx:
        # Gunakan satu titik pada tepi kontur i (sedikit digeser ke dalam/centroid,
        # paling aman pakai titik puncak/vertex pertama karena kontur font tidak berpotongan)
        px, py = float(contours[i][0, 0]), float(contours[i][0, 1])
        d = 0
        for j in valid_idx:
            if i == j or areas[j] <= areas[i]:
                continue
            bx0, by0, bx1, by1 = bboxes[j]
            if bx0 <= px <= bx1 and by0 <= py <= by1:
                if _point_in_polygon(px, py, contours[j]):
                    d += 1
        depths[i] = d

    outer_idx = [i for i in valid_idx if depths[i] % 2 == 0]
    hole_idx = [i for i in valid_idx if depths[i] % 2 == 1]

    n_outer = len(outer_idx)
    n_holes = len(hole_idx)

    total_outer_area = sum(areas[i] for i in outer_idx) + 1e-9
    total_hole_area = sum(areas[i] for i in hole_idx)
    hole_area_ratio = float(np.clip(total_hole_area / total_outer_area, 0.0, 1.0))

    if n_holes > 0:
        hx = [(centroids[i, 0] - xmin) / w for i in hole_idx]
        hy = [(centroids[i, 1] - ymin) / h for i in hole_idx]
        hole_x_mean = float(np.mean(hx))
        hole_y_mean = float(np.mean(hy))
        hole_y_spread = float(np.max(hy) - np.min(hy)) if n_holes > 1 else 0.0
    else:
        hole_x_mean = 0.5
        hole_y_mean = 0.5
        hole_y_spread = 0.0

    # Statistik potongan terkecil (krusial untuk membedakan i,j [titik atas] vs !,? [titik bawah])
    if n_outer >= 2:
        outer_heights = [(bboxes[i, 3] - bboxes[i, 1]) for i in outer_idx]
        smallest_pos = int(np.argmin(outer_heights))
        si = outer_idx[smallest_pos]
        small_comp_ratio = float(np.clip(outer_heights[smallest_pos] / h, 0.0, 1.0))
        small_cy = 0.5 * (bboxes[si, 1] + bboxes[si, 3])
        small_comp_y = float(np.clip((small_cy - ymin) / h, 0.0, 1.0))
    else:
        small_comp_ratio = 0.0
        small_comp_y = 0.5

    # Total keliling vektor
    perimeter = 0.0
    for i in valid_idx:
        c = contours[i]
        d = np.diff(c, axis=0, append=c[:1])
        perimeter += float(np.sum(np.hypot(d[:, 0], d[:, 1])))

    return {
        "n_holes": n_holes,
        "n_outer": n_outer,
        "hole_x_mean": hole_x_mean,
        "hole_y_mean": hole_y_mean,
        "hole_y_spread": hole_y_spread,
        "hole_area_ratio": hole_area_ratio,
        "small_comp_ratio": small_comp_ratio,
        "small_comp_y": small_comp_y,
        "perimeter": perimeter,
    }


def rasterize_contours_aa32(contours, bbox):
    """
    Rasterisasi scanline even-odd vektor murni ke kanvas 64x64 lalu
    downsampling 2x2 menjadi gambar anti-alias 32x32 (float32, 0..1).
    Menjaga rasio aspek di dalam kotak aktif 26x26 (margin 3 px).
    Koordinat hasil: baris 0 = atas (ymax), baris 31 = bawah (ymin).
    """
    xmin, ymin, xmax, ymax = bbox
    w = max(xmax - xmin, 1e-6)
    h = max(ymax - ymin, 1e-6)

    # Petakan ke grid 64x64 dengan kotak aktif 52x52 (margin 6 px)
    active = 52.0
    scale = active / max(w, h)
    ox = (64.0 - w * scale) * 0.5
    oy = (64.0 - h * scale) * 0.5

    # Kumpulkan seluruh segmen (x1, y1, x2, y2) dalam ruang piksel 64x64 (Y-down: atas=0)
    seg_x1, seg_y1, seg_x2, seg_y2 = [], [], [], []
    for c in contours:
        px = (c[:, 0] - xmin) * scale + ox
        py = 64.0 - ((c[:, 1] - ymin) * scale + oy)
        seg_x1.append(px)
        seg_y1.append(py)
        seg_x2.append(np.roll(px, -1))
        seg_y2.append(np.roll(py, -1))

    if not seg_x1:
        return np.zeros((32, 32), dtype=np.float32)

    x1 = np.concatenate(seg_x1)
    y1 = np.concatenate(seg_y1)
    x2 = np.concatenate(seg_x2)
    y2 = np.concatenate(seg_y2)

    # Hindari segmen horizontal murni
    dy = y2 - y1
    non_horiz = np.abs(dy) > 1e-7
    x1, y1, x2, y2, dy = x1[non_horiz], y1[non_horiz], x2[non_horiz], y2[non_horiz], dy[non_horiz]
    if x1.size == 0:
        return np.zeros((32, 32), dtype=np.float32)

    # Pastikan y_lo < y_hi untuk uji cepat scanline
    swap = y1 > y2
    ylo = np.where(swap, y2, y1)
    yhi = np.where(swap, y1, y2)
    inv_dy = (x2 - x1) / dy

    # 64 garis pindai (pusat piksel 0.5 .. 63.5)
    ys = np.arange(64, dtype=np.float32) + 0.5
    img64 = np.zeros((64, 64), dtype=np.uint8)

    # Vektorisasi per baris scanline
    for row_idx in range(64):
        yc = ys[row_idx]
        active_seg = (ylo <= yc) & (yhi > yc)
        if not np.any(active_seg):
            continue
        xs = x1[active_seg] + (yc - y1[active_seg]) * inv_dy[active_seg]
        xs.sort()
        # Pasangkan even-odd: [xs[0]..xs[1]], [xs[2]..xs[3]], ...
        m = (xs.size // 2) * 2
        for k in range(0, m, 2):
            c0 = int(math.ceil(xs[k] - 0.5))
            c1 = int(math.floor(xs[k + 1] - 0.5)) + 1
            if c0 < 0:
                c0 = 0
            if c1 > 64:
                c1 = 64
            if c1 > c0:
                img64[row_idx, c0:c1] ^= 1

    # Box-downsample 64x64 -> 32x32 (anti-aliased float32)
    img32 = img64.reshape(32, 2, 32, 2).mean(axis=(1, 3)).astype(np.float32)
    return img32


def compute_signed_hog_4x4x8(img32):
    """
    Signed HOG pada citra 32x32:
      - Gradien Sobel 3x3
      - 8 bin arah bertanda (0..360 derajat) dengan interpolasi lunak antar-bin
      - 4x4 sel (masing-masing 8x8 piksel) -> 128 fitur
      - Normalisasi L2 per sel (blend) + L2 global + power-root
    """
    p = np.pad(img32, 1, mode="constant", constant_values=0.0)
    gx = (
        -p[:-2, :-2] + p[:-2, 2:]
        - 2.0 * p[1:-1, :-2] + 2.0 * p[1:-1, 2:]
        - p[2:, :-2] + p[2:, 2:]
    )
    gy = (
        -p[:-2, :-2] - 2.0 * p[:-2, 1:-1] - p[:-2, 2:]
        + p[2:, :-2] + 2.0 * p[2:, 1:-1] + p[2:, 2:]
    )

    mag = np.hypot(gx, gy)
    ang = np.arctan2(gy, gx)  # -pi .. pi
    ang = np.where(ang < 0.0, ang + 2.0 * math.pi, ang)

    # Petakan ke 8 bin (0..8) dengan interpolasi linear
    bin_f = ang * (8.0 / (2.0 * math.pi))
    b0 = np.floor(bin_f).astype(np.int32) % 8
    b1 = (b0 + 1) % 8
    w1 = bin_f - np.floor(bin_f)
    w0 = 1.0 - w1

    # Akumulasi ke 4x4 sel x 8 bin
    hog = np.zeros((4, 4, 8), dtype=np.float32)
    for cy in range(4):
        y0, y1 = cy * 8, (cy + 1) * 8
        for cx in range(4):
            x0, x1 = cx * 8, (cx + 1) * 8
            m_cell = mag[y0:y1, x0:x1].ravel()
            b0_cell = b0[y0:y1, x0:x1].ravel()
            b1_cell = b1[y0:y1, x0:x1].ravel()
            w0_cell = w0[y0:y1, x0:x1].ravel()
            w1_cell = w1[y0:y1, x0:x1].ravel()
            hist = np.bincount(b0_cell, weights=m_cell * w0_cell, minlength=8)
            hist += np.bincount(b1_cell, weights=m_cell * w1_cell, minlength=8)
            hog[cy, cx, :] = hist[:8]

    flat = hog.ravel()
    norm = float(np.linalg.norm(flat)) + 1e-6
    flat = flat / norm
    # RootHOG (Hellinger) menstabilkan kontras goresan tipis vs tebal
    flat = np.sqrt(np.maximum(flat, 0.0))
    return flat.astype(np.float32)


def extract_features_from_contours(contours, row_metrics=None):
    """
    Ekstraksi fitur 220-dimensi dari daftar kontur vektor (koordinat Y-up).

    Args:
        contours: List of array-like (N, 2) berisi titik poligon tertutup (Y-up).
        row_metrics: Opsional tuple (baseline_y, cap_height) dari baris glif di kanvas.

    Returns:
        np.ndarray shape (220,) dtype float32.
    """
    cleaned = _clean_contours(contours)
    if not cleaned:
        return np.zeros(FEATURE_DIM, dtype=np.float32)

    all_pts = np.vstack(cleaned)
    xmin = float(all_pts[:, 0].min())
    ymin = float(all_pts[:, 1].min())
    xmax = float(all_pts[:, 0].max())
    ymax = float(all_pts[:, 1].max())
    bbox = (xmin, ymin, xmax, ymax)
    w = max(xmax - xmin, 1e-6)
    h = max(ymax - ymin, 1e-6)

    # 1. Rasterisasi anti-alias 32x32
    img32 = rasterize_contours_aa32(cleaned, bbox)

    # 2. Signed HOG (128 dim)
    hog_feat = compute_signed_hog_4x4x8(img32)

    # 3. Coarse 8x8 spatial density (64 dim)
    density8 = img32.reshape(8, 4, 8, 4).mean(axis=(1, 3)).ravel().astype(np.float32)

    # 4. Topologi vektor asli
    topo = analyze_topology(cleaned, bbox)
    nh = topo["n_holes"]
    nc = topo["n_outer"]

    # 5. Geometri bentuk & simetri dari img32
    ink_sum = float(img32.sum())
    if ink_sum > 1e-5:
        ys_grid, xs_grid = np.mgrid[0:32, 0:32]
        com_x = float((xs_grid * img32).sum() / ink_sum) / 31.0
        # Y-up: baris 0 di img32 adalah atas (1.0), baris 31 adalah bawah (0.0)
        com_y = 1.0 - (float((ys_grid * img32).sum() / ink_sum) / 31.0)
        # Simetri horizontal & vertikal (cosine similarity)
        denom = float(np.sum(img32 * img32)) + 1e-6
        sym_x = float(np.sum(img32 * img32[:, ::-1]) / denom)
        sym_y = float(np.sum(img32 * img32[::-1, :]) / denom)
    else:
        com_x, com_y, sym_x, sym_y = 0.5, 0.5, 0.0, 0.0

    # Rasio isi tinta terhadap kotak ketat glif
    active = 26.0
    scale = active / max(w, h)
    tight_pix_area = max((w * scale) * (h * scale), 1.0)
    fill_ratio = float(np.clip(ink_sum / tight_pix_area, 0.0, 1.0))

    log_aspect = float(np.clip(math.log((w + 1e-6) / (h + 1e-6)), -2.5, 2.5) / 2.5)
    bbox_area = max(w * h, 1e-6)
    perimeter_norm = float(np.clip(topo["perimeter"] / (4.0 * math.sqrt(bbox_area) + 1e-6), 0.0, 5.0) / 5.0)

    # 6. Anatomi posisi baris
    if row_metrics is not None and row_metrics[1] > 1e-6:
        base_y, cap_h = float(row_metrics[0]), float(row_metrics[1])
        has_row = 1.0
        rel_height = float(np.clip(h / cap_h, 0.0, 2.0) / 2.0)
        rel_bottom = float(np.clip((ymin - base_y) / cap_h, -0.8, 1.5))
        rel_top = float(np.clip((ymax - base_y) / cap_h, -0.5, 1.8))
        rel_center_y = float(np.clip(((ymin + ymax) * 0.5 - base_y) / cap_h, -0.5, 1.5))
        rel_width = float(np.clip(w / cap_h, 0.0, 2.0) / 2.0)
    else:
        has_row = 0.0
        rel_height = 0.5
        rel_bottom = 0.0
        rel_top = 0.8
        rel_center_y = 0.4
        rel_width = 0.4

    extra = np.array([
        min(nh, 4) / 4.0,
        1.0 if nh == 0 else 0.0,
        1.0 if nh == 1 else 0.0,
        1.0 if nh == 2 else 0.0,
        1.0 if nh >= 3 else 0.0,
        min(nc, 4) / 4.0,
        1.0 if nc == 1 else 0.0,
        1.0 if nc == 2 else 0.0,
        1.0 if nc >= 3 else 0.0,
        topo["hole_x_mean"],
        topo["hole_y_mean"],
        topo["hole_y_spread"],
        topo["hole_area_ratio"],
        topo["small_comp_ratio"],
        topo["small_comp_y"],
        log_aspect,
        fill_ratio,
        perimeter_norm,
        com_x,
        com_y,
        sym_x,
        sym_y,
        has_row,
        rel_height,
        rel_bottom,
        rel_top,
        rel_center_y,
        rel_width,
    ], dtype=np.float32)

    return np.concatenate([hog_feat, density8, extra], axis=0)


def predict_brain_batch(X, brain_npz):
    """
    Inferensi murni NumPy menggunakan Chip Otak 8-bit (`inktype_brain.npz`).
    Mendukung arsitektur dinamis (self-describing metadata di dalam chip).

    Args:
        X: np.ndarray shape (N, D) fitur dari `extract_features_from_contours`.
        brain_npz: hasil `np.load("inktype_brain.npz", allow_pickle=False)` atau dict.

    Returns:
        probs: np.ndarray shape (N, num_classes) probabilitas softmax.
        charset: str daftar karakter sesuai urutan indeks kolom.
    """
    X = np.asarray(X, dtype=np.float32)
    if X.ndim == 1:
        X = X[None, :]

    mean = brain_npz["feat_mean"].astype(np.float32)
    std = brain_npz["feat_std"].astype(np.float32)
    h = (X - mean) / (std + 1e-6)

    n_layers = int(brain_npz["n_layers"])
    for idx in range(n_layers):
        Wq = brain_npz[f"W{idx}_q"].astype(np.float32)
        Ws = brain_npz[f"W{idx}_scale"].astype(np.float32)
        b = brain_npz[f"b{idx}"].astype(np.float32)
        W = Wq * Ws
        h = h @ W + b
        if idx < n_layers - 1:
            # GELU aproksimasi cepat atau ReLU sesuai metadata chip
            act = str(brain_npz["activation"]) if "activation" in brain_npz else "relu"
            if act == "gelu":
                h = 0.5 * h * (1.0 + np.tanh(0.7978845608 * (h + 0.044715 * (h ** 3))))
            else:
                h = np.maximum(h, 0.0)

    # Softmax stabil secara numerik
    h = h - np.max(h, axis=1, keepdims=True)
    exp_h = np.exp(h)
    probs = exp_h / (np.sum(exp_h, axis=1, keepdims=True) + 1e-12)
    charset = str(brain_npz["charset"])
    return probs, charset
