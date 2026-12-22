# -*- coding: utf-8 -*-
"""
context_engine.py — "Kacamata Konteks" & Penggabung Vertikal Ketat InkType v2.3
-------------------------------------------------------------------------------
"""

import os
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple
import numpy as np

from .eye_features import CHARSET, extract_features_from_contours, predict_brain_batch
from .metrics_engine import default_vertical_mode
from .svg_parser import RawVectorObject

UPPER_SET = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
LOWER_SET = set("abcdefghijklmnopqrstuvwxyz")
DIGIT_SET = set("0123456789")
EDITABLE_CHARSET = "".join(chr(c) for c in range(33, 127))
PUNCT_SET = set(EDITABLE_CHARSET) - UPPER_SET - LOWER_SET - DIGIT_SET

CASE_TWINS = [
    ("C", "c"), ("K", "k"), ("O", "o"), ("P", "p"),
    ("S", "s"), ("U", "u"), ("V", "v"), ("W", "w"),
    ("X", "x"), ("Z", "z"),
]

FRAGMENT_MAX_HEIGHT_RATIO = 0.35


@dataclass
class DetectedGlyph:
    """Satu glif hasil pemindaian yang siap dikoreksi di Studio dan diekspor."""
    uid: str
    char: str
    alt_index: int
    confidence: float
    row_index: int
    subpaths: List
    polylines: List[np.ndarray]
    bbox: Tuple[float, float, float, float]
    canvas_bbox_ydown: Tuple[float, float, float, float]
    row_baseline_y: float
    row_cap_height: float
    locked: bool = False
    top3: List[Tuple[str, float]] = field(default_factory=list)
    v_align: str = "auto"
    y_offset: float = 0.0
    svg_id: str = ""
    is_inserted: bool = False

    @property
    def is_ligature(self) -> bool:
        return len(self.char or "") > 1

    @property
    def category(self) -> str:
        if self.alt_index > 0:
            return "alt"
        if len(self.char or "") > 1:
            return "punct"
        if self.char in UPPER_SET:
            return "upper"
        if self.char in LOWER_SET:
            return "lower"
        if self.char in DIGIT_SET:
            return "digit"
        return "punct"

    @property
    def needs_review(self) -> bool:
        return (not self.locked) and (self.confidence < 0.75)


def load_brain_chip(brain_path: Optional[str] = None) -> Dict[str, np.ndarray]:
    if brain_path is None:
        brain_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "inktype_brain.npz")
    if not os.path.isfile(brain_path):
        raise FileNotFoundError(f"Chip otak tidak ditemukan: {brain_path}")
    data = {}
    with np.load(brain_path, allow_pickle=False) as z:
        for k in z.files:
            data[k] = z[k]
    return data


def get_brain_metadata(brain: Dict[str, np.ndarray]) -> Dict[str, str]:
    def _s(k, default="-"):
        if k not in brain:
            return default
        v = brain[k]
        return str(v.item() if hasattr(v, "item") else v)

    return {
        "format_version": _s("format_version", "2.2.0"),
        "chip_version": _s("chip_version", "v1.0"),
        "feature_version": _s("feature_version", "v2.2-eye-220"),
        "n_fonts_trained": _s("n_fonts_trained", "0"),
        "train_samples": _s("train_samples", "0"),
        "created_date": _s("created_date", "-"),
    }


def _merge_two_raw(main: RawVectorObject, frag: RawVectorObject) -> RawVectorObject:
    b1, b2 = main.bbox, frag.bbox
    merged_bbox = (min(b1[0], b2[0]), min(b1[1], b2[1]), max(b1[2], b2[2]), max(b1[3], b2[3]))
    d1, d2 = main.canvas_bbox_ydown, frag.canvas_bbox_ydown
    merged_dn = (min(d1[0], d2[0]), min(d1[1], d2[1]), max(d1[2], d2[2]), max(d1[3], d2[3]))
    return RawVectorObject(
        obj_id=main.obj_id,
        subpaths=list(main.subpaths) + list(frag.subpaths),
        polylines=list(main.polylines) + list(frag.polylines),
        bbox=merged_bbox,
        canvas_bbox_ydown=merged_dn,
        smart_batch_char=main.smart_batch_char or frag.smart_batch_char,
        smart_batch_alt=main.smart_batch_alt or frag.smart_batch_alt,
        raw_label=main.raw_label or frag.raw_label,
    )


def merge_strict_vertical_fragments(raw_objects: List[RawVectorObject]) -> List[RawVectorObject]:
    if len(raw_objects) <= 1:
        return list(raw_objects)

    heights = np.array([max(o.bbox[3] - o.bbox[1], 1e-3) for o in raw_objects], dtype=np.float64)
    ref_h = float(np.percentile(heights, 75)) if len(heights) >= 3 else float(np.max(heights))
    ref_h = max(ref_h, 1.0)

    order = sorted(range(len(raw_objects)), key=lambda i: -(raw_objects[i].bbox[3] - raw_objects[i].bbox[1]))
    used = set()
    mains: List[RawVectorObject] = []
    small_orphans: List[RawVectorObject] = []

    for idx in order:
        obj = raw_objects[idx]
        h = obj.bbox[3] - obj.bbox[1]
        if obj.smart_batch_char is not None:
            mains.append(obj)
            used.add(idx)
        elif h >= FRAGMENT_MAX_HEIGHT_RATIO * ref_h:
            mains.append(obj)
            used.add(idx)

    for idx in order:
        if idx in used:
            continue
        frag = raw_objects[idx]
        fx0, fy0, fx1, fy1 = frag.bbox
        fw = max(fx1 - fx0, 1e-3)
        fh = max(fy1 - fy0, 1e-3)
        fcx = 0.5 * (fx0 + fx1)

        best_m = None
        best_dist = 1e18

        for mi, m in enumerate(mains):
            if m.smart_batch_char is not None:
                continue
            mx0, my0, mx1, my1 = m.bbox
            mw = max(mx1 - mx0, 1e-3)
            mh = max(my1 - my0, 1e-3)

            if fh >= FRAGMENT_MAX_HEIGHT_RATIO * mh:
                continue

            tol_x = max(mw * 0.45, fh * 0.8)
            horiz_ok = (fcx >= mx0 - tol_x) and (fcx <= mx1 + tol_x)
            if not horiz_ok:
                continue

            if fy0 >= my1:
                v_gap = fy0 - my1
            elif fy1 <= my0:
                v_gap = my0 - fy1
            else:
                v_gap = 0.0

            if v_gap <= 0.45 * mh:
                dx = abs(fcx - 0.5 * (mx0 + mx1))
                score = v_gap + 0.6 * dx
                if score < best_dist:
                    best_dist = score
                    best_m = mi

        if best_m is not None:
            mains[best_m] = _merge_two_raw(mains[best_m], frag)
            used.add(idx)
        else:
            small_orphans.append(frag)

    orphan_used = set()
    final_orphans: List[RawVectorObject] = []
    for i, a in enumerate(small_orphans):
        if i in orphan_used:
            continue
        ax0, ay0, ax1, ay1 = a.bbox
        aw, ah = max(ax1 - ax0, 1e-3), max(ay1 - ay0, 1e-3)
        acx, acy = 0.5 * (ax0 + ax1), 0.5 * (ay0 + ay1)

        best_j = None
        best_score = 1e18
        for j, b in enumerate(small_orphans):
            if j <= i or j in orphan_used:
                continue
            bx0, by0, bx1, by1 = b.bbox
            bw, bh = max(bx1 - bx0, 1e-3), max(by1 - by0, 1e-3)
            bcx, bcy = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)

            v_gap = max(0.0, max(ay0, by0) - min(ay1, by1))
            dx = abs(acx - bcx)
            if dx <= max(aw, bw) * 0.75 and v_gap <= 0.55 * ref_h:
                sc = v_gap + dx
                if sc < best_score:
                    best_score = sc
                    best_j = j
                continue

            h_gap = max(0.0, max(ax0, bx0) - min(ax1, bx1))
            dy = abs(acy - bcy)
            if (
                dy <= max(ah, bh) * 0.45
                and h_gap <= max(aw, bw) * 1.15
                and max(ah, bh) <= 0.35 * ref_h
                and max(aw, bw) <= 0.25 * ref_h
                and ah >= aw * 0.9
                and bh >= bw * 0.9
            ):
                sc = h_gap + dy
                if sc < best_score:
                    best_score = sc
                    best_j = j

        if best_j is not None:
            final_orphans.append(_merge_two_raw(a, small_orphans[best_j]))
            orphan_used.add(i)
            orphan_used.add(best_j)
        else:
            final_orphans.append(a)
            orphan_used.add(i)

    return mains + final_orphans


def group_into_rows(objects: List[RawVectorObject]) -> List[Tuple[List[RawVectorObject], float, float]]:
    if not objects:
        return []

    heights = [max(o.bbox[3] - o.bbox[1], 1e-3) for o in objects]
    global_ref_h = float(np.percentile(heights, 75)) if len(heights) >= 3 else float(max(heights))
    global_ref_h = max(global_ref_h, 1.0)

    sorted_objs = sorted(objects, key=lambda o: -0.5 * (o.bbox[1] + o.bbox[3]))

    rows: List[List[RawVectorObject]] = []
    row_bands: List[Tuple[float, float]] = []

    for obj in sorted_objs:
        oy0, oy1 = obj.bbox[1], obj.bbox[3]
        ocy = 0.5 * (oy0 + oy1)
        oh = max(oy1 - oy0, 1e-3)

        best_r = None
        best_dist = 1e18
        for ri, (ry0, ry1) in enumerate(row_bands):
            rh = max(ry1 - ry0, global_ref_h * 0.6)
            rcy = 0.5 * (ry0 + ry1)
            overlap = min(oy1, ry1) - max(oy0, ry0)
            if overlap > -0.18 * rh and abs(ocy - rcy) < 0.72 * max(rh, oh):
                d = abs(ocy - rcy)
                if d < best_dist:
                    best_dist = d
                    best_r = ri

        if best_r is None:
            rows.append([obj])
            row_bands.append((oy0, oy1))
        else:
            rows[best_r].append(obj)
            if oh >= 0.45 * global_ref_h:
                ry0, ry1 = row_bands[best_r]
                row_bands[best_r] = (min(ry0, oy0), max(ry1, oy1))

    result = []
    for row in rows:
        row.sort(key=lambda o: o.bbox[0])
        r_heights = np.array([max(o.bbox[3] - o.bbox[1], 1e-3) for o in row], dtype=np.float64)
        tall_mask = r_heights >= (0.45 * float(np.max(r_heights)))
        tall_objs = [o for o, m in zip(row, tall_mask) if m] or row

        ymins = np.array([o.bbox[1] for o in tall_objs], dtype=np.float64)
        ymaxs = np.array([o.bbox[3] for o in tall_objs], dtype=np.float64)
        baseline_y = float(np.percentile(ymins, 55))
        cap_top_y = float(np.percentile(ymaxs, 85))
        cap_h = max(cap_top_y - baseline_y, global_ref_h * 0.75, 1.0)
        result.append((row, baseline_y, cap_h))

    return result


def _allowed_indices_for_mode(mode: str, charset: str) -> np.ndarray:
    m = (mode or "auto").lower()
    if m == "upper":
        allowed = UPPER_SET
    elif m == "lower":
        allowed = LOWER_SET
    elif m == "digit":
        allowed = DIGIT_SET
    elif m == "punct":
        allowed = PUNCT_SET
    else:
        return np.arange(len(charset))
    idxs = [i for i, c in enumerate(charset) if c in allowed]
    return np.array(idxs, dtype=np.int32)


def _align_sequence_row(row_glyphs: List[DetectedGlyph], row_probs: np.ndarray, charset: str, seq: str) -> bool:
    n = len(row_glyphs)
    if n < 5 or len(seq) < 5:
        return False

    char_to_idx = {c: i for i, c in enumerate(charset)}
    in_seq_votes = 0
    order_pairs = 0
    monotonic_pairs = 0
    prev_pos = -1

    for i in range(n):
        top3_idx = np.argsort(row_probs[i])[-3:]
        seq_pos_candidates = [seq.find(charset[k]) for k in top3_idx if charset[k] in seq]
        if seq_pos_candidates:
            in_seq_votes += 1
        best_c = charset[int(np.argmax(row_probs[i]))]
        pos = seq.find(best_c)
        if pos >= 0:
            if prev_pos >= 0:
                order_pairs += 1
                if pos >= prev_pos and (pos - prev_pos) <= 3:
                    monotonic_pairs += 1
            prev_pos = pos

    if in_seq_votes < 0.72 * n:
        return False
    if order_pairs >= 3 and (monotonic_pairs / float(order_pairs)) < 0.68:
        return False

    best_start = 0
    best_start_score = -1e9
    max_start = max(0, len(seq) - min(n, len(seq)))
    for s0 in range(0, max_start + 1):
        sc = 0.0
        for k in range(min(4, n)):
            if s0 + k < len(seq):
                sc += float(row_probs[k, char_to_idx[seq[s0 + k]]])
        if sc > best_start_score:
            best_start_score = sc
            best_start = s0

    cur_pos = best_start
    assigned: List[Tuple[str, float]] = []

    for i in range(n):
        g = row_glyphs[i]
        if g.locked:
            assigned.append((g.char, 1.0))
            p = seq.find(g.char)
            if p >= 0:
                cur_pos = p + 1
            continue

        cands = []
        if 0 <= cur_pos < len(seq):
            ch_next = seq[cur_pos]
            p_next = float(row_probs[i, char_to_idx[ch_next]])
            cands.append(("next", ch_next, p_next, cur_pos + 1))
        if i > 0 and 0 <= (cur_pos - 1) < len(seq):
            ch_dup = seq[cur_pos - 1]
            p_dup = float(row_probs[i, char_to_idx[ch_dup]])
            lookahead_bonus = 0.0
            if i + 1 < n and 0 <= cur_pos < len(seq):
                p_i1_next = float(row_probs[i + 1, char_to_idx[seq[cur_pos]]])
                if p_i1_next > 0.35:
                    lookahead_bonus = 0.35 * p_i1_next
            cands.append(("dup", ch_dup, p_dup + lookahead_bonus, cur_pos))
        if 0 <= (cur_pos + 1) < len(seq):
            ch_skip = seq[cur_pos + 1]
            p_skip = float(row_probs[i, char_to_idx[ch_skip]])
            cands.append(("skip", ch_skip, p_skip * 0.85, cur_pos + 2))

        if not cands:
            best_idx = int(np.argmax(row_probs[i]))
            assigned.append((charset[best_idx], float(row_probs[i, best_idx])))
            continue

        kind, chosen_ch, score, new_pos = max(cands, key=lambda x: x[2])
        raw_p = float(row_probs[i, char_to_idx[chosen_ch]])

        top_idx = int(np.argmax(row_probs[i]))
        top_p = float(row_probs[i, top_idx])
        if raw_p < 0.04 and top_p > 0.88 and charset[top_idx] not in seq:
            assigned.append((charset[top_idx], min(top_p, 0.65)))
        else:
            boosted_conf = min(0.99, max(raw_p, 0.78 if raw_p >= 0.15 else raw_p + 0.35))
            assigned.append((chosen_ch, boosted_conf))
            cur_pos = new_pos

    for i, (ch, conf) in enumerate(assigned):
        if not row_glyphs[i].locked:
            row_glyphs[i].char = ch
            row_glyphs[i].confidence = conf
            row_glyphs[i].v_align = "auto"
    return True


def reindex_alternates(glyphs: List[DetectedGlyph]) -> None:
    seen_counts: Dict[str, int] = {}
    for g in glyphs:
        ch = g.char
        if not ch:
            g.alt_index = 0
            continue
        cnt = seen_counts.get(ch, 0)
        if g.locked and g.alt_index > 0 and cnt == 0:
            seen_counts[ch] = g.alt_index + 1
        else:
            g.alt_index = cnt
            seen_counts[ch] = cnt + 1


def scan_and_classify_objects(
    raw_objects: List[RawVectorObject],
    brain: Dict[str, np.ndarray],
    mode: str = "auto",
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> List[DetectedGlyph]:
    if not raw_objects:
        return []

    if progress_cb:
        progress_cb(0.10, "merging")

    merged = merge_strict_vertical_fragments(raw_objects)
    rows = group_into_rows(merged)

    flat_items: List[Tuple[int, RawVectorObject, float, float]] = []
    for r_idx, (row_objs, base_y, cap_h) in enumerate(rows):
        for o in row_objs:
            flat_items.append((r_idx, o, base_y, cap_h))

    total = len(flat_items)
    if total == 0:
        return []

    feats = np.zeros((total, int(brain["feature_dim"])), dtype=np.float32)
    for i, (r_idx, obj, base_y, cap_h) in enumerate(flat_items):
        feats[i] = extract_features_from_contours(obj.polylines, (base_y, cap_h))
        if progress_cb and (i % 6 == 0 or i == total - 1):
            frac = 0.15 + 0.60 * ((i + 1) / float(total))
            progress_cb(frac, "extracting")

    if progress_cb:
        progress_cb(0.80, "inferring")

    probs, charset = predict_brain_batch(feats, brain)

    allowed = _allowed_indices_for_mode(mode, charset)
    if len(allowed) < len(charset):
        mask = np.zeros(len(charset), dtype=np.float32)
        mask[allowed] = 1.0
        masked_p = probs * mask[None, :]
        s = masked_p.sum(axis=1, keepdims=True)
        probs = np.where(s > 1e-9, masked_p / np.maximum(s, 1e-9), probs)

    glyphs: List[DetectedGlyph] = []
    for i, (r_idx, obj, base_y, cap_h) in enumerate(flat_items):
        p_vec = probs[i]
        top3_idxs = np.argsort(p_vec)[-3:][::-1]
        top3 = [(charset[int(k)], float(p_vec[int(k)])) for k in top3_idxs]

        if obj.smart_batch_char is not None:
            ch = obj.smart_batch_char
            conf = 1.0
            alt_idx = obj.smart_batch_alt
            locked = True
        else:
            best_i = int(top3_idxs[0])
            ch = charset[best_i]
            conf = float(p_vec[best_i])
            alt_idx = 0
            locked = False

        glyphs.append(
            DetectedGlyph(
                uid=f"g_{i}_{obj.obj_id}",
                char=ch,
                alt_index=alt_idx,
                confidence=conf,
                row_index=r_idx,
                subpaths=obj.subpaths,
                polylines=obj.polylines,
                bbox=obj.bbox,
                canvas_bbox_ydown=obj.canvas_bbox_ydown,
                row_baseline_y=base_y,
                row_cap_height=cap_h,
                locked=locked,
                top3=top3,
                v_align="auto",
                y_offset=0.0,
                svg_id=obj.obj_id,
            )
        )

    if progress_cb:
        progress_cb(0.90, "context")

    char_to_idx = {c: i for i, c in enumerate(charset)}
    by_row: Dict[int, List[int]] = {}
    for i, g in enumerate(glyphs):
        by_row.setdefault(g.row_index, []).append(i)

    for r_idx, idxs in by_row.items():
        row_g = [glyphs[i] for i in idxs]
        row_p = probs[idxs]

        aligned = False
        if mode in ("auto", "upper"):
            aligned = _align_sequence_row(row_g, row_p, charset, "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        if (not aligned) and mode in ("auto", "lower"):
            aligned = _align_sequence_row(row_g, row_p, charset, "abcdefghijklmnopqrstuvwxyz")
        if (not aligned) and mode in ("auto", "digit"):
            aligned = _align_sequence_row(row_g, row_p, charset, "0123456789")

        if not aligned and len(row_g) >= 3:
            n_up = sum(1 for g in row_g if g.char in UPPER_SET)
            n_lo = sum(1 for g in row_g if g.char in LOWER_SET)
            n_di = sum(1 for g in row_g if g.char in DIGIT_SET)
            dominant = "upper" if n_up >= max(n_lo, n_di) and n_up >= 0.55 * len(row_g) else (
                "lower" if n_lo >= max(n_up, n_di) and n_lo >= 0.55 * len(row_g) else (
                    "digit" if n_di >= 0.55 * len(row_g) else "mixed"
                )
            )
            for local_i, g in enumerate(row_g):
                if g.locked:
                    continue
                pv = row_p[local_i]
                gh = max(g.bbox[3] - g.bbox[1], 1e-3)
                rel_h = gh / max(g.row_cap_height, 1e-3)

                if dominant == "digit":
                    if g.char in ("O", "o") and pv[char_to_idx["0"]] > 0.12:
                        g.char = "0"
                        g.confidence = max(g.confidence, 0.80)
                    elif g.char in ("I", "l") and pv[char_to_idx["1"]] > 0.12:
                        g.char = "1"
                        g.confidence = max(g.confidence, 0.80)
                elif dominant == "upper":
                    if g.char == "0" and pv[char_to_idx["O"]] > 0.15:
                        g.char = "O"
                    elif g.char == "l" and pv[char_to_idx["I"]] > 0.15:
                        g.char = "I"
                    elif g.char in LOWER_SET and rel_h >= 0.85:
                        up_ch = g.char.upper()
                        if up_ch in char_to_idx and pv[char_to_idx[up_ch]] > 0.12:
                            g.char = up_ch
                elif dominant == "lower":
                    if g.char == "I" and pv[char_to_idx["l"]] > 0.15:
                        g.char = "l"
                    elif g.char in UPPER_SET and rel_h <= 0.82:
                        lo_ch = g.char.lower()
                        if lo_ch in char_to_idx and pv[char_to_idx[lo_ch]] > 0.12:
                            g.char = lo_ch

    reindex_alternates(glyphs)

    if progress_cb:
        progress_cb(1.0, "done")
    return glyphs


def apply_smart_create_row(all_glyphs: List[DetectedGlyph], row_index: int, text_string: str) -> int:
    row_glyphs = [g for g in all_glyphs if g.row_index == row_index]
    raw_chars = [ch for ch in text_string if ch != "\n" and ch != "\r"]
    compact_chars = [ch for ch in raw_chars if ch != " "]
    chars = compact_chars if len(compact_chars) > 0 else raw_chars

    updated = 0
    for g, ch in zip(row_glyphs, chars):
        if ch in EDITABLE_CHARSET:
            g.char = ch
            g.confidence = 1.0
            g.locked = False
            updated += 1

    reindex_alternates(all_glyphs)
    return updated


def summarize_glyphs(glyphs: List[DetectedGlyph]) -> Dict:
    counts = {"total": len(glyphs), "upper": 0, "lower": 0, "digit": 0, "punct": 0, "alt": 0, "review": 0}
    alt_chars: List[str] = []
    for g in glyphs:
        counts[g.category] += 1
        if g.alt_index > 0 and g.char not in alt_chars:
            alt_chars.append(g.char)
        if g.needs_review:
            counts["review"] += 1
    counts["alt_chars"] = alt_chars
    return counts


class GlyphHistoryManager:
    def __init__(self, max_steps: int = 50):
        self.max_steps = max(1, int(max_steps))
        self._undo_stack: List[Tuple[str, List, Optional[str]]] = []
        self._redo_stack: List[Tuple[str, List, Optional[str]]] = []
        self._last_coalesce_key: Optional[str] = None
        self._last_coalesce_ts: float = 0.0

    @staticmethod
    def _capture(glyphs: List[DetectedGlyph], selected_uid: Optional[str]):
        snap = [
            (g, g.char, g.alt_index, g.confidence, g.locked, g.v_align, g.y_offset, g.row_index)
            for g in glyphs
        ]
        return snap, selected_uid

    @staticmethod
    def _restore(snap: List) -> List[DetectedGlyph]:
        restored: List[DetectedGlyph] = []
        for g, ch, alt_idx, conf, locked, v_align, y_off, r_idx in snap:
            g.char = ch
            g.alt_index = alt_idx
            g.confidence = conf
            g.locked = locked
            g.v_align = v_align
            g.y_offset = y_off
            g.row_index = r_idx
            restored.append(g)
        return restored

    def push(
        self,
        glyphs: List[DetectedGlyph],
        selected_uid: Optional[str],
        label: str,
        coalesce_key: Optional[str] = None,
        coalesce_window: float = 1.5,
    ) -> None:
        now = time.monotonic()
        if (
            coalesce_key is not None
            and coalesce_key == self._last_coalesce_key
            and (now - self._last_coalesce_ts) <= coalesce_window
            and self._undo_stack
        ):
            self._last_coalesce_ts = now
            self._redo_stack.clear()
            return

        snap, sel = self._capture(glyphs, selected_uid)
        self._undo_stack.append((label, snap, sel))
        if len(self._undo_stack) > self.max_steps:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._last_coalesce_key = coalesce_key
        self._last_coalesce_ts = now

    @property
    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    @property
    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    @property
    def next_undo_label(self) -> str:
        return self._undo_stack[-1][0] if self._undo_stack else ""

    @property
    def next_redo_label(self) -> str:
        return self._redo_stack[-1][0] if self._redo_stack else ""

    def undo(
        self, current_glyphs: List[DetectedGlyph], current_selected_uid: Optional[str]
    ) -> Optional[Tuple[List[DetectedGlyph], Optional[str], str]]:
        if not self._undo_stack:
            return None
        label, prev_snap, prev_sel = self._undo_stack.pop()
        cur_snap, cur_sel = self._capture(current_glyphs, current_selected_uid)
        self._redo_stack.append((label, cur_snap, cur_sel))
        self._last_coalesce_key = None
        restored = self._restore(prev_snap)
        return restored, prev_sel, label

    def redo(
        self, current_glyphs: List[DetectedGlyph], current_selected_uid: Optional[str]
    ) -> Optional[Tuple[List[DetectedGlyph], Optional[str], str]]:
        if not self._redo_stack:
            return None
        label, next_snap, next_sel = self._redo_stack.pop()
        cur_snap, cur_sel = self._capture(current_glyphs, current_selected_uid)
        self._undo_stack.append((label, cur_snap, cur_sel))
        self._last_coalesce_key = None
        restored = self._restore(next_snap)
        return restored, next_sel, label
