# -*- coding: utf-8 -*-
"""
ui_studio.py — Jendela Studio 3 Tab Inktype Font Studio v2.3.11
"""

import hashlib
import json
import math
import os
from pathlib import Path
import sys
import threading
import webbrowser
from typing import Dict, List, Optional

# Daftarkan Windows AppUserModelID SEBELUM GTK dimuat agar ikon Taskbar Windows muncul benar
if sys.platform.startswith("win"):
    try:
        import ctypes
        from ctypes import wintypes
        _sh = ctypes.windll.shell32
        _sh.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        _sh.SetCurrentProcessExplicitAppUserModelID("org.inktype.fontstudio")
    except Exception:
        pass

try:
    import cairo
except Exception:
    cairo = None
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from .context_engine import (
    DetectedGlyph,
    EDITABLE_CHARSET,
    GlyphHistoryManager,
    apply_smart_create_row,
    get_brain_metadata,
    load_brain_chip,
    reindex_alternates,
    scan_and_classify_objects,
    summarize_glyphs,
)
from .svg_parser import extract_objects_from_svg_bytes
from .font_compiler import (
    ExportSettings,
    compile_font,
    generate_browser_test_html,
    get_supported_export_formats,
    suggest_export_filename,
)
from .metrics_engine import (
    DEFAULT_PRESET_KEY,
    PRESET_ORDER,
    STYLE_PRESETS,
    compute_optical_sidebearing,
    compute_target_ymin,
    get_preset,
)
from .project_io import (
    CLASSIC_KERNING_PAIRS,
    FS_TYPE_OPTIONS,
    WIDTH_CLASS_OPTIONS,
    FontMetadata,
    apply_creator_profile_to_metadata,
    load_inktype_project,
    save_creator_profile,
    save_inktype_project,
)
from .raster_renderer import (
    render_glyph_thumb_pixbuf,
    render_kerning_pair_pixbuf,
    render_live_preview_pixbuf,
)
from .session_ipc import (
    acquire_session_lock,
    consume_append_payload,
    deserialize_glyphs,
    focus_inkscape_window,
    log_error,
    release_session_lock,
)
from .theme_i18n import (
    I18NManager,
    set_windows_app_id,
    apply_inkscape_theme_and_icon,
    build_translate_button,
    load_inkscape_logo_pixbuf,
    load_tab_icon_pixbuf,
)
from .win_dialog import show_save_font_dialog

CAIRO_EVEN_ODD = getattr(cairo, "FILL_RULE_EVEN_ODD", 1) if cairo is not None else 1
CAIRO_JOIN_MITER = getattr(cairo, "LINE_JOIN_MITER", 0) if cairo is not None else 0


def _safe_set_even_odd(cr) -> None:
    try:
        cr.set_fill_rule(CAIRO_EVEN_ODD)
    except Exception:
        try:
            cr.set_fill_rule(1)
        except Exception:
            pass


def _safe_set_miter_join(cr) -> None:
    try:
        cr.set_line_join(CAIRO_JOIN_MITER)
    except Exception:
        try:
            cr.set_line_join(0)
        except Exception:
            pass


def _cairo_trace_subpaths(cr, subpaths, sx, sy, tx, ty, shear_x=0.0):
    for sp in subpaths:
        for cmd, coords in sp:
            if cmd == "M":
                x = coords[0] * sx + shear_x * (coords[1] * sy) + tx
                y = ty - coords[1] * sy
                cr.move_to(x, y)
            elif cmd == "L":
                x = coords[0] * sx + shear_x * (coords[1] * sy) + tx
                y = ty - coords[1] * sy
                cr.line_to(x, y)
            elif cmd == "C":
                x1 = coords[0] * sx + shear_x * (coords[1] * sy) + tx
                y1 = ty - coords[1] * sy
                x2 = coords[2] * sx + shear_x * (coords[3] * sy) + tx
                y2 = ty - coords[3] * sy
                x3 = coords[4] * sx + shear_x * (coords[5] * sy) + tx
                y3 = ty - coords[5] * sy
                cr.curve_to(x1, y1, x2, y2, x3, y3)
            elif cmd == "Z":
                cr.close_path()


class GlyphThumbArea(Gtk.Image):
    """Thumbnail glif berbasis GdkPixbuf (pure-NumPy rasterizer, 100% tampil di Inkscape 1.3-1.5)."""

    def __init__(self, glyph: DetectedGlyph, is_dark: bool, size: int = 56):
        super().__init__()
        self.set_size_request(size, size)
        try:
            pb = render_glyph_thumb_pixbuf(glyph, is_dark=is_dark, size=size)
            self.set_from_pixbuf(pb)
        except Exception as exc:
            log_error("GlyphThumbArea.__init__", exc)


class StudioWindow(Gtk.Window):
    """Jendela Studio 3 Tab Inktype Font Studio v2.3.11."""

    def __init__(
        self,
        glyphs: List[DetectedGlyph],
        brain: Dict,
        i18n: I18NManager,
        font_name: str = "MyFont",
        show_canvas_labels: bool = True,
        payload_path: Optional[str] = None,
        open_project_path: Optional[str] = None,
    ):
        super().__init__(title=i18n.t("app_title"))
        self.glyphs = glyphs
        self.brain = brain
        self.brain_meta = get_brain_metadata(brain)
        self.i18n = i18n
        self.show_canvas_labels = show_canvas_labels
        self.payload_path = payload_path
        self.has_exported = False
        self.discarded = False
        self.is_exporting = False
        self._dirty_edits = False
        self._is_fresh_canvas_session = bool(glyphs)
        self._ipc_timer_id: Optional[int] = None
        self._clip_timer_id: Optional[int] = None
        self._clip_baseline_hash: str = ""
        self._clip_ticks: int = 0

        acquire_session_lock()

        self.history = GlyphHistoryManager(max_steps=50)
        self.active_filter: str = "all"

        self.metadata = FontMetadata(font_family=font_name or "MyFont")
        apply_creator_profile_to_metadata(self.metadata)

        self.kerning_pairs: Dict[str, int] = {}
        self.kerning_list: List[str] = list(CLASSIC_KERNING_PAIRS)
        self.selected_kern_pair: str = self.kerning_list[0]

        self._pan_dragging = False
        self._pan_start_x = 0.0
        self._pan_start_hadj = 0.0

        preset = get_preset(DEFAULT_PRESET_KEY)
        self.settings = ExportSettings(
            font_name=font_name or "MyFont",
            preset_key=DEFAULT_PRESET_KEY,
            sidebearing=preset.H_lsb,
            word_space=preset.space,
            line_gap=preset.sTypoLineGap,
            all_caps=False,
            auto_italic=False,
            italic_angle=12.0,
            auto_bold=False,
            bold_amount=18.0,
        )
        self.selected_glyph_uid: Optional[str] = None
        self.preview_text: str = "AV To Wa LT Abcdefg 0123 !?"
        self.preview_zoom: float = 1.0

        self.set_default_size(1000, 680)
        self.set_position(Gtk.WindowPosition.CENTER)
        apply_inkscape_theme_and_icon(self, i18n.is_dark)

        self._syncing_controls = False
        self._build_ui()
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("delete-event", self._on_delete_event)
        self.connect("key-press-event", self._on_key_press)
        self.connect("button-press-event", self._on_window_bg_click)
        self.i18n.subscribe(self._refresh_i18n)

        self._rebuild_tab1_content()
        self._rebuild_valign_strip()
        self._rebuild_kerning_list()
        self._update_style_badge()
        self._update_undo_buttons()

        if open_project_path and os.path.isfile(open_project_path):
            GLib.idle_add(self._load_project_from_path, open_project_path)

        self._ipc_timer_id = GLib.timeout_add(700, self._poll_append_ipc)

    def _make_tab_header(self, icon_filename: str, label_widget: Gtk.Label) -> Gtk.Box:
        """Membuat kepala tab dengan ikon SVG adaptif tema + teks label."""
        hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pb = load_tab_icon_pixbuf(icon_filename, is_dark=self.i18n.is_dark, size=16)
        if pb is not None:
            hb.pack_start(Gtk.Image.new_from_pixbuf(pb), False, False, 0)
        hb.pack_start(label_widget, False, False, 0)
        hb.show_all()
        return hb

    def _merge_incoming_glyphs(self, incoming: List[DetectedGlyph]) -> None:
        """Menggabungkan glif susulan (dari Append IPC atau Clipboard Ctrl+C) ke seksi Sisipan."""
        if not incoming:
            return
        self._push_history("Append")
        by_svg_id = {
            getattr(g, "svg_id", ""): g
            for g in self.glyphs
            if getattr(g, "svg_id", "")
        }
        max_row = max([g.row_index for g in self.glyphs] or [-1])
        existing_ins_rows = [g.row_index for g in self.glyphs if getattr(g, "is_inserted", False)]
        ins_row = existing_ins_rows[0] if existing_ins_rows else (max_row + 1)
        added = 0
        updated = 0

        for new_g in incoming:
            sid = getattr(new_g, "svg_id", "")
            if sid and sid in by_svg_id:
                target = by_svg_id[sid]
                target.subpaths = new_g.subpaths
                target.polylines = new_g.polylines
                target.bbox = new_g.bbox
                target.canvas_bbox_ydown = new_g.canvas_bbox_ydown
                updated += 1
            else:
                new_g.is_inserted = True
                new_g.row_index = ins_row
                self.glyphs.append(new_g)
                if sid:
                    by_svg_id[sid] = new_g
                added += 1

        reindex_alternates(self.glyphs)
        self._rebuild_tab1_content()
        self._rebuild_valign_strip()
        self._queue_preview_redraw()
        self._redraw_kerning_canvas()
        self.lbl_export_status.set_text(
            self.i18n.t("st_append_status", added=added, updated=updated)
        )
        self.present()

    def _poll_append_ipc(self) -> bool:
        try:
            incoming = consume_append_payload()
            if incoming:
                self._merge_incoming_glyphs(incoming)
        except Exception as exc:
            log_error("StudioWindow._poll_append_ipc", exc)
        return True

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.get_style_context().add_class("inktype-header")
        logo_pb = load_inkscape_logo_pixbuf(size=24)
        if logo_pb is not None:
            header.pack_start(Gtk.Image.new_from_pixbuf(logo_pb), False, False, 0)
        self.lbl_title = Gtk.Label(label=self.i18n.t("app_title"))
        self.lbl_title.get_style_context().add_class("inktype-title")
        self.lbl_title.set_xalign(0.0)
        header.pack_start(self.lbl_title, True, True, 0)

        self.btn_translate = build_translate_button(self.i18n)
        header.pack_end(self.btn_translate, False, False, 0)

        self.btn_save_proj = Gtk.Button()
        self.btn_save_proj.get_style_context().add_class("inktype-undo-btn")
        self.btn_save_proj.connect("clicked", self._on_save_project_clicked)
        header.pack_end(self.btn_save_proj, False, False, 0)

        self.btn_redo = Gtk.Button(label=self.i18n.t("st_btn_redo"))
        self.btn_redo.get_style_context().add_class("inktype-undo-btn")
        self.btn_redo.set_sensitive(False)
        self.btn_redo.connect("clicked", lambda _b: self._do_redo())
        header.pack_end(self.btn_redo, False, False, 0)

        self.btn_undo = Gtk.Button(label=self.i18n.t("st_btn_undo"))
        self.btn_undo.get_style_context().add_class("inktype-undo-btn")
        self.btn_undo.set_sensitive(False)
        self.btn_undo.connect("clicked", lambda _b: self._do_undo())
        header.pack_end(self.btn_undo, False, False, 0)
        root.pack_start(header, False, False, 0)

        self.notebook = Gtk.Notebook()
        self.notebook.set_border_width(8)
        root.pack_start(self.notebook, True, True, 0)

        self.lbl_tab1 = Gtk.Label()
        self.lbl_tab2 = Gtk.Label()
        self.lbl_tab3 = Gtk.Label()

        self.tab1_box = self._build_tab1()
        self.tab2_box = self._build_tab2()
        self.tab3_box = self._build_tab3()

        tab1_hdr = self._make_tab_header("tab_glyphs.svg", self.lbl_tab1)
        tab2_hdr = self._make_tab_header("tab_metrics.svg", self.lbl_tab2)
        tab3_hdr = self._make_tab_header("tab_kerning.svg", self.lbl_tab3)

        self.notebook.append_page(self.tab1_box, tab1_hdr)
        self.notebook.append_page(self.tab2_box, tab2_hdr)
        self.notebook.append_page(self.tab3_box, tab3_hdr)
        self.notebook.connect("switch-page", self._on_tab_switched)

        self._refresh_i18n()

    def _build_tab1(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)

        flt_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_filter = Gtk.Label()
        flt_bar.pack_start(self.lbl_filter, False, False, 2)

        self.filter_buttons: Dict[str, Gtk.ToggleButton] = {}
        for fkey in ("all", "review", "alt", "upper", "lower", "digit", "punct"):
            tb = Gtk.ToggleButton()
            tb.set_active(fkey == "all")
            tb.connect("toggled", self._on_filter_toggled, fkey)
            self.filter_buttons[fkey] = tb
            flt_bar.pack_start(tb, False, False, 0)
        box.pack_start(flt_bar, False, False, 0)

        self.tab1_overlay = Gtk.Overlay()
        self.tab1_scroll = Gtk.ScrolledWindow()
        self.tab1_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.rows_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.rows_container.set_border_width(4)
        self.tab1_scroll.add(self.rows_container)
        self.tab1_overlay.add(self.tab1_scroll)

        # Tombol melayang '+' di pojok kanan bawah (layer paling depan) untuk sisip dari Inkscape
        self.btn_fab_insert = Gtk.Button(label="+")
        self.btn_fab_insert.get_style_context().add_class("inktype-fab")
        self.btn_fab_insert.set_halign(Gtk.Align.END)
        self.btn_fab_insert.set_valign(Gtk.Align.END)
        self.btn_fab_insert.set_margin_end(14)
        self.btn_fab_insert.set_margin_bottom(14)
        self.btn_fab_insert.connect("clicked", self._on_fab_insert_clicked)
        self.tab1_overlay.add_overlay(self.btn_fab_insert)

        box.pack_start(self.tab1_overlay, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        self.btn_next_tab2 = Gtk.Button()
        self.btn_next_tab2.get_style_context().add_class("inktype-primary")
        self.btn_next_tab2.connect("clicked", lambda _b: self.notebook.set_current_page(1))
        foot.pack_end(self.btn_next_tab2, False, False, 0)
        box.pack_start(foot, False, False, 0)
        return box

    def _update_filter_labels(self):
        t = self.i18n.t
        s = summarize_glyphs(self.glyphs)
        self.lbl_tab1.set_text(t("st_tab1", n=s["total"]))
        self.filter_buttons["all"].set_label(t("st_filter_all", n=s["total"]))
        self.filter_buttons["review"].set_label(t("st_filter_review", n=s["review"]))
        self.filter_buttons["alt"].set_label(t("st_filter_alt", n=s["alt"]))
        self.filter_buttons["upper"].set_label(t("st_filter_upper", n=s["upper"]))
        self.filter_buttons["lower"].set_label(t("st_filter_lower", n=s["lower"]))
        self.filter_buttons["digit"].set_label(t("st_filter_digit", n=s["digit"]))
        self.filter_buttons["punct"].set_label(t("st_filter_punct", n=s["punct"]))

    def _on_filter_toggled(self, btn, fkey):
        if self._syncing_controls:
            return
        if not btn.get_active():
            if self.active_filter == fkey:
                self._syncing_controls = True
                btn.set_active(True)
                self._syncing_controls = False
            return
        self.active_filter = fkey
        self._syncing_controls = True
        for k, b in self.filter_buttons.items():
            b.set_active(k == fkey)
        self._syncing_controls = False
        self._rebuild_tab1_content()

    def _glyph_matches_filter(self, g: DetectedGlyph) -> bool:
        f = self.active_filter
        if f == "all":
            return True
        if f == "review":
            return g.needs_review
        if f == "alt":
            return g.alt_index > 0
        return g.category == f

    def _rebuild_tab1_content(self):
        vadj = self.tab1_scroll.get_vadjustment() if hasattr(self, "tab1_scroll") else None
        saved_scroll = vadj.get_value() if vadj is not None else 0.0

        for child in list(self.rows_container.get_children()):
            self.rows_container.remove(child)

        self._update_filter_labels()
        t = self.i18n.t

        rows_map: Dict[int, List[DetectedGlyph]] = {}
        for g in self.glyphs:
            rows_map.setdefault(g.row_index, []).append(g)

        for r_idx in sorted(rows_map.keys()):
            row_all = rows_map[r_idx]
            row_vis = [g for g in row_all if self._glyph_matches_filter(g)]
            if not row_vis:
                continue

            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            sec.get_style_context().add_class("inktype-section")

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            is_ins_row = any(getattr(g, "is_inserted", False) for g in row_all)
            row_title = (
                t("st_row_inserted", n=len(row_all))
                if is_ins_row
                else t("st_row_header", row=r_idx + 1, n=len(row_all))
            )
            lbl_r = Gtk.Label(label=row_title)
            lbl_r.get_style_context().add_class("inktype-section-title")
            lbl_r.set_xalign(0.0)
            hdr.pack_start(lbl_r, False, False, 0)

            entry_sc = Gtk.Entry()
            entry_sc.set_text("".join(g.char for g in row_all if len(g.char) == 1))
            entry_sc.set_tooltip_text(t("st_row_hint"))
            hdr.pack_start(entry_sc, True, True, 0)

            btn_apply = Gtk.Button(label=t("st_row_apply"))
            btn_apply.get_style_context().add_class("inktype-secondary")

            def _apply_row(_w, r=r_idx, ent=entry_sc):
                self._push_history(self.i18n.t("st_act_smart_create", row=r + 1))
                apply_smart_create_row(self.glyphs, r, ent.get_text())
                self._rebuild_tab1_content()
                self._rebuild_valign_strip()
                self._queue_preview_redraw()

            entry_sc.connect("activate", _apply_row)
            btn_apply.connect("clicked", _apply_row)
            hdr.pack_end(btn_apply, False, False, 0)
            sec.pack_start(hdr, False, False, 0)

            fb = Gtk.FlowBox()
            fb.set_valign(Gtk.Align.START)
            fb.set_max_children_per_line(12)
            fb.set_selection_mode(Gtk.SelectionMode.NONE)
            fb.set_row_spacing(6)
            fb.set_column_spacing(6)

            for g in row_vis:
                fb.add(self._make_glyph_card(g))

            sec.pack_start(fb, False, False, 0)
            self.rows_container.pack_start(sec, False, False, 0)

        self.rows_container.show_all()
        if vadj is not None and saved_scroll > 0.0:
            def _restore_scroll(val=saved_scroll):
                adj = self.tab1_scroll.get_vadjustment()
                adj.set_value(min(val, max(0.0, adj.get_upper() - adj.get_page_size())))
                return False
            GLib.idle_add(_restore_scroll)

    def _make_glyph_card(self, g: DetectedGlyph):
        t = self.i18n.t
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        card.set_size_request(76, 108)
        card.get_style_context().add_class("inktype-card-warn" if g.needs_review else "inktype-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        if g.alt_index > 0:
            b = Gtk.Label(label=t("st_badge_alt", n=g.alt_index))
            b.get_style_context().add_class("inktype-badge-alt")
            top.pack_start(b, False, False, 0)
        elif g.locked:
            b = Gtk.Label(label="●")
            b.get_style_context().add_class("inktype-badge-lock")
            b.set_tooltip_text(t("st_badge_locked"))
            top.pack_start(b, False, False, 0)
        elif g.needs_review:
            b = Gtk.Label(label="!")
            b.get_style_context().add_class("inktype-badge-warn")
            b.set_tooltip_text(t("st_badge_review", pct=int(g.confidence * 100)))
            top.pack_start(b, False, False, 0)

        btn_del = Gtk.Button(label="×")
        btn_del.set_relief(Gtk.ReliefStyle.NONE)
        btn_del.get_style_context().add_class("inktype-del-btn")
        btn_del.set_tooltip_text(t("st_del_tooltip"))
        btn_del.connect("clicked", self._on_delete_glyph, g.uid)
        top.pack_end(btn_del, False, False, 0)
        card.pack_start(top, False, False, 0)

        thumb = GlyphThumbArea(g, self.i18n.is_dark, size=56)
        card.pack_start(thumb, False, False, 0)

        # Mendukung 1 karakter atau ligatur 2-4 huruf (fi, fl, ffi, Th, st)
        ent = Gtk.Entry()
        ent.set_max_length(4)
        ent.set_width_chars(4)
        ent.set_alignment(0.5)
        ent.set_text(g.char)

        def _commit_char(e, glyph=g):
            txt = e.get_text().strip()
            valid_single = (len(txt) == 1 and txt in EDITABLE_CHARSET)
            valid_lig = (2 <= len(txt) <= 4 and txt.isalpha() and txt.isascii())
            if (valid_single or valid_lig) and txt != glyph.char:
                self._push_history(self.i18n.t("st_act_edit_char", old=glyph.char, new=txt))
                glyph.char = txt
                glyph.confidence = 1.0
                glyph.locked = False
                reindex_alternates(self.glyphs)
                GLib.idle_add(self._refresh_after_card_edit)

        ent.connect("activate", _commit_char)
        ent.connect("focus-out-event", lambda e, _ev: _commit_char(e) or False)
        card.pack_start(ent, False, False, 0)
        return card

    def _refresh_after_card_edit(self):
        self._rebuild_tab1_content()
        self._rebuild_valign_strip()
        self._queue_preview_redraw()
        return False

    def _on_delete_glyph(self, _btn, uid: str):
        target = next((g for g in self.glyphs if g.uid == uid), None)
        if target is None:
            return
        self._push_history(self.i18n.t("st_act_delete", ch=target.char))
        self.glyphs = [g for g in self.glyphs if g.uid != uid]
        reindex_alternates(self.glyphs)
        if self.selected_glyph_uid == uid:
            self.selected_glyph_uid = None
        self._rebuild_tab1_content()
        self._rebuild_valign_strip()
        self._queue_preview_redraw()

    def _build_tab2(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_border_width(8)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(315)
        outer.pack_start(paned, True, True, 0)

        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left_box.set_border_width(4)
        left_scroll.add(left_box)
        paned.pack1(left_scroll, False, False)

        # Identitas
        sec_id = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_id.get_style_context().add_class("inktype-section")
        self.lbl_st_id = Gtk.Label()
        self.lbl_st_id.get_style_context().add_class("inktype-section-title")
        self.lbl_st_id.set_xalign(0.0)
        sec_id.pack_start(self.lbl_st_id, False, False, 0)

        self.lbl_st_fname = Gtk.Label(); self.lbl_st_fname.set_xalign(0.0)
        self.entry_st_fname = Gtk.Entry()
        self.entry_st_fname.set_text(self.settings.font_name)
        self.entry_st_fname.connect("changed", self._on_st_name_changed)
        sec_id.pack_start(self.lbl_st_fname, False, False, 0)
        sec_id.pack_start(self.entry_st_fname, False, False, 0)

        self.lbl_meta_ver = Gtk.Label(); self.lbl_meta_ver.set_xalign(0.0)
        self.entry_meta_ver = Gtk.Entry()
        self.entry_meta_ver.set_text(self.metadata.version)
        self.entry_meta_ver.connect("changed", self._on_meta_changed)
        sec_id.pack_start(self.lbl_meta_ver, False, False, 0)
        sec_id.pack_start(self.entry_meta_ver, False, False, 0)

        self.lbl_preset = Gtk.Label(); self.lbl_preset.set_xalign(0.0)
        self.combo_preset = Gtk.ComboBoxText()
        for pk in PRESET_ORDER:
            pr = STYLE_PRESETS[pk]
            self.combo_preset.append(pk, pr.label_id if self.i18n.active_lang == "id" else pr.label_en)
        self.combo_preset.set_active_id(self.settings.preset_key)
        self.combo_preset.connect("changed", self._on_preset_changed)
        sec_id.pack_start(self.lbl_preset, False, False, 0)
        sec_id.pack_start(self.combo_preset, False, False, 0)
        left_box.pack_start(sec_id, False, False, 0)

        # Panel Lipat Metadata
        self.exp_meta = Gtk.Expander()
        exp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        exp_box.get_style_context().add_class("inktype-section")
        exp_box.set_margin_top(4)

        self.meta_labels: Dict[str, Gtk.Label] = {}
        self.meta_entries: Dict[str, Gtk.Entry] = {}
        for attr, lkey in [
            ("copyright", "st_meta_copyright"),
            ("trademark", "st_meta_trademark"),
            ("manufacturer", "st_meta_foundry"),
            ("designer", "st_meta_designer"),
            ("description", "st_meta_desc"),
            ("vendor_url", "st_meta_vurl"),
            ("designer_url", "st_meta_durl"),
            ("license_desc", "st_meta_lic"),
            ("license_url", "st_meta_lurl"),
            ("sample_text", "st_meta_sample"),
            ("vendor_id", "st_meta_vid"),
        ]:
            lbl = Gtk.Label(); lbl.set_xalign(0.0)
            ent = Gtk.Entry()
            ent.set_text(str(getattr(self.metadata, attr, "") or ""))
            if attr == "vendor_id":
                ent.set_max_length(4)
            ent.connect("changed", self._on_meta_changed)
            self.meta_labels[lkey] = lbl
            self.meta_entries[attr] = ent
            exp_box.pack_start(lbl, False, False, 0)
            exp_box.pack_start(ent, False, False, 0)

        self.lbl_meta_weight = Gtk.Label(); self.lbl_meta_weight.set_xalign(0.0)
        self.spin_meta_weight = Gtk.SpinButton.new_with_range(100, 900, 100)
        self.spin_meta_weight.set_value(self.metadata.weight_class)
        self.spin_meta_weight.connect("value-changed", self._on_meta_changed)
        exp_box.pack_start(self.lbl_meta_weight, False, False, 0)
        exp_box.pack_start(self.spin_meta_weight, False, False, 0)

        self.lbl_meta_width = Gtk.Label(); self.lbl_meta_width.set_xalign(0.0)
        self.combo_meta_width = Gtk.ComboBoxText()
        for wval, wlbl in WIDTH_CLASS_OPTIONS:
            self.combo_meta_width.append(str(wval), wlbl)
        self.combo_meta_width.set_active_id(str(self.metadata.width_class))
        self.combo_meta_width.connect("changed", self._on_meta_changed)
        exp_box.pack_start(self.lbl_meta_width, False, False, 0)
        exp_box.pack_start(self.combo_meta_width, False, False, 0)

        self.lbl_meta_fstype = Gtk.Label(); self.lbl_meta_fstype.set_xalign(0.0)
        self.combo_meta_fstype = Gtk.ComboBoxText()
        for fval, flbl in FS_TYPE_OPTIONS:
            self.combo_meta_fstype.append(str(fval), flbl)
        self.combo_meta_fstype.set_active_id(str(self.metadata.fs_type))
        self.combo_meta_fstype.connect("changed", self._on_meta_changed)
        exp_box.pack_start(self.lbl_meta_fstype, False, False, 0)
        exp_box.pack_start(self.combo_meta_fstype, False, False, 0)

        self.btn_save_profile = Gtk.Button()
        self.btn_save_profile.get_style_context().add_class("inktype-secondary")
        self.btn_save_profile.set_margin_top(4)
        self.btn_save_profile.connect("clicked", self._on_save_creator_profile)
        exp_box.pack_start(self.btn_save_profile, False, False, 0)

        self.exp_meta.add(exp_box)
        left_box.pack_start(self.exp_meta, False, False, 0)

        # Metrik
        sec_met = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_met.get_style_context().add_class("inktype-section")
        self.lbl_st_met = Gtk.Label()
        self.lbl_st_met.get_style_context().add_class("inktype-section-title")
        self.lbl_st_met.set_xalign(0.0)
        sec_met.pack_start(self.lbl_st_met, False, False, 0)

        self.lbl_sb = Gtk.Label(); self.lbl_sb.set_xalign(0.0)
        self.spin_sb = Gtk.SpinButton.new_with_range(0, 300, 2)
        self.spin_sb.set_value(self.settings.sidebearing or 69)
        self.spin_sb.connect("value-changed", self._on_metric_changed)
        btn_rst_sb = Gtk.Button(label="↺")
        btn_rst_sb.set_tooltip_text("Reset")
        btn_rst_sb.get_style_context().add_class("inktype-secondary")
        btn_rst_sb.connect("clicked", lambda _b: self.spin_sb.set_value(float(get_preset(self.settings.preset_key).H_lsb)))
        sb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        sb_box.pack_start(self.spin_sb, True, True, 0)
        sb_box.pack_end(btn_rst_sb, False, False, 0)
        sec_met.pack_start(self.lbl_sb, False, False, 0)
        sec_met.pack_start(sb_box, False, False, 0)

        self.lbl_ws = Gtk.Label(); self.lbl_ws.set_xalign(0.0)
        self.spin_ws = Gtk.SpinButton.new_with_range(80, 900, 10)
        self.spin_ws.set_value(self.settings.word_space or 274)
        self.spin_ws.connect("value-changed", self._on_metric_changed)
        btn_rst_ws = Gtk.Button(label="↺")
        btn_rst_ws.set_tooltip_text("Reset")
        btn_rst_ws.get_style_context().add_class("inktype-secondary")
        btn_rst_ws.connect("clicked", lambda _b: self.spin_ws.set_value(float(get_preset(self.settings.preset_key).space)))
        ws_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ws_box.pack_start(self.spin_ws, True, True, 0)
        ws_box.pack_end(btn_rst_ws, False, False, 0)
        sec_met.pack_start(self.lbl_ws, False, False, 0)
        sec_met.pack_start(ws_box, False, False, 0)

        self.lbl_lg = Gtk.Label(); self.lbl_lg.set_xalign(0.0)
        self.spin_lg = Gtk.SpinButton.new_with_range(0, 600, 10)
        self.spin_lg.set_value(self.settings.line_gap if self.settings.line_gap is not None else 131)
        self.spin_lg.connect("value-changed", self._on_metric_changed)
        btn_rst_lg = Gtk.Button(label="↺")
        btn_rst_lg.set_tooltip_text("Reset")
        btn_rst_lg.get_style_context().add_class("inktype-secondary")
        btn_rst_lg.connect("clicked", lambda _b: self.spin_lg.set_value(float(get_preset(self.settings.preset_key).sTypoLineGap)))
        lg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lg_box.pack_start(self.spin_lg, True, True, 0)
        lg_box.pack_end(btn_rst_lg, False, False, 0)
        sec_met.pack_start(self.lbl_lg, False, False, 0)
        sec_met.pack_start(lg_box, False, False, 0)

        self.chk_allcaps = Gtk.CheckButton()
        self.chk_allcaps.connect("toggled", self._on_style_toggled)
        sec_met.pack_start(self.chk_allcaps, False, False, 2)
        left_box.pack_start(sec_met, False, False, 0)

        # Gaya
        sec_sty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_sty.get_style_context().add_class("inktype-section")
        self.lbl_st_sty = Gtk.Label()
        self.lbl_st_sty.get_style_context().add_class("inktype-section-title")
        self.lbl_st_sty.set_xalign(0.0)
        sec_sty.pack_start(self.lbl_st_sty, False, False, 0)

        self.chk_italic = Gtk.CheckButton()
        self.chk_italic.connect("toggled", self._on_style_toggled)
        sec_sty.pack_start(self.chk_italic, False, False, 0)

        it_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_it_ang = Gtk.Label(); self.lbl_it_ang.set_xalign(0.0)
        self.scale_italic = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -22, 22, 1)
        self.scale_italic.set_value(12)
        self.scale_italic.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale_italic.set_sensitive(False)
        self.scale_italic.connect("value-changed", self._on_style_toggled)
        it_row.pack_start(self.lbl_it_ang, False, False, 0)
        it_row.pack_start(self.scale_italic, True, True, 0)
        sec_sty.pack_start(it_row, False, False, 0)

        self.chk_bold = Gtk.CheckButton()
        self.chk_bold.connect("toggled", self._on_style_toggled)
        sec_sty.pack_start(self.chk_bold, False, False, 0)

        bd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_bd_amt = Gtk.Label(); self.lbl_bd_amt.set_xalign(0.0)
        self.scale_bold = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 2, 42, 1)
        self.scale_bold.set_value(18)
        self.scale_bold.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale_bold.set_sensitive(False)
        self.scale_bold.connect("value-changed", self._on_style_toggled)
        bd_row.pack_start(self.lbl_bd_amt, False, False, 0)
        bd_row.pack_start(self.scale_bold, True, True, 0)
        sec_sty.pack_start(bd_row, False, False, 0)

        self.lbl_active_style = Gtk.Label()
        self.lbl_active_style.get_style_context().add_class("inktype-style-pill")
        self.lbl_active_style.set_halign(Gtk.Align.START)
        sec_sty.pack_start(self.lbl_active_style, False, False, 2)
        left_box.pack_start(sec_sty, False, False, 0)

        # Panel Kanan
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right_box.set_border_width(4)
        paned.pack2(right_box, True, False)

        sec_va = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_va.get_style_context().add_class("inktype-section")

        va_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_va_hdr = Gtk.Label()
        self.lbl_va_hdr.get_style_context().add_class("inktype-section-title")
        self.lbl_va_hdr.set_xalign(0.0)
        self.lbl_va_sel = Gtk.Label()
        self.lbl_va_sel.get_style_context().add_class("inktype-ok")
        va_hdr.pack_start(self.lbl_va_hdr, False, False, 0)
        va_hdr.pack_start(self.lbl_va_sel, True, True, 0)
        sec_va.pack_start(va_hdr, False, False, 0)

        self.strip_scroll = Gtk.ScrolledWindow()
        self.strip_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.strip_scroll.set_overlay_scrolling(False)
        self.strip_scroll.set_min_content_height(58)
        self.strip_scroll.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.strip_scroll.connect("scroll-event", self._on_strip_scroll)
        self.valign_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.valign_strip.set_margin_top(2)
        self.valign_strip.set_margin_bottom(6)
        self.strip_scroll.add(self.valign_strip)
        sec_va.pack_start(self.strip_scroll, False, False, 0)

        pos_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.pos_buttons: Dict[str, Gtk.Button] = {}
        for pkey in ("baseline", "descender", "middle", "top", "auto"):
            b = Gtk.Button()
            b.get_style_context().add_class("inktype-secondary")
            b.connect("clicked", self._on_pos_preset_clicked, pkey)
            self.pos_buttons[pkey] = b
            pos_row.pack_start(b, False, False, 0)

        self.lbl_yoff = Gtk.Label()
        self.spin_yoff = Gtk.SpinButton.new_with_range(-400, 400, 10)
        self.spin_yoff.set_value(0)
        self.spin_yoff.connect("value-changed", self._on_yoff_changed)
        pos_row.pack_end(self.spin_yoff, False, False, 0)
        pos_row.pack_end(self.lbl_yoff, False, False, 2)
        sec_va.pack_start(pos_row, False, False, 0)
        right_box.pack_start(sec_va, False, False, 0)

        # Pratinjau Langsung + Horizontal Scroll & Panning
        sec_prev = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_prev.get_style_context().add_class("inktype-section")

        prev_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_prev_hdr = Gtk.Label()
        self.lbl_prev_hdr.get_style_context().add_class("inktype-section-title")
        self.lbl_prev_hdr.set_xalign(0.0)
        prev_top.pack_start(self.lbl_prev_hdr, False, False, 0)

        self.entry_preview = Gtk.Entry()
        self.entry_preview.set_text(self.preview_text)
        self.entry_preview.connect("changed", self._on_preview_text_changed)
        prev_top.pack_start(self.entry_preview, True, True, 0)

        self.btn_browser = Gtk.Button()
        self.btn_browser.get_style_context().add_class("inktype-secondary")
        self.btn_browser.connect("clicked", self._on_test_browser_clicked)
        prev_top.pack_end(self.btn_browser, False, False, 0)

        zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.btn_zoom_out = Gtk.Button(label="−")
        self.btn_zoom_out.get_style_context().add_class("inktype-zoom-btn")
        self.btn_zoom_out.connect("clicked", lambda _b: self._step_preview_zoom(-0.15))

        self.btn_zoom_reset = Gtk.Button(label="100%")
        self.btn_zoom_reset.get_style_context().add_class("inktype-zoom-btn")
        self.btn_zoom_reset.connect("clicked", lambda _b: self._set_preview_zoom(1.0))

        self.btn_zoom_in = Gtk.Button(label="+")
        self.btn_zoom_in.get_style_context().add_class("inktype-zoom-btn")
        self.btn_zoom_in.connect("clicked", lambda _b: self._step_preview_zoom(0.15))

        self.btn_zoom_fit = Gtk.Button(label="Fit")
        self.btn_zoom_fit.get_style_context().add_class("inktype-zoom-btn")
        self.btn_zoom_fit.connect("clicked", lambda _b: self._fit_preview_zoom())

        for zb in (self.btn_zoom_out, self.btn_zoom_reset, self.btn_zoom_in, self.btn_zoom_fit):
            zoom_box.pack_start(zb, False, False, 0)
        prev_top.pack_end(zoom_box, False, False, 0)
        sec_prev.pack_start(prev_top, False, False, 0)

        self.preview_scroll = Gtk.ScrolledWindow()
        self.preview_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.preview_scroll.set_overlay_scrolling(False)

        self.preview_img = Gtk.Image()
        self.preview_img.set_halign(Gtk.Align.START)
        self.preview_img.set_valign(Gtk.Align.CENTER)
        self.preview_area = Gtk.EventBox()
        self.preview_area.add(self.preview_img)
        self.preview_area.set_size_request(520, 260)
        self.preview_area.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.SCROLL_MASK
            | Gdk.EventMask.SMOOTH_SCROLL_MASK
        )
        self.preview_area.connect("button-press-event", self._on_preview_press)
        self.preview_area.connect("button-release-event", self._on_preview_release)
        self.preview_area.connect("motion-notify-event", self._on_preview_motion)
        self.preview_area.connect("scroll-event", self._on_preview_scroll)
        self.preview_scroll.add(self.preview_area)
        sec_prev.pack_start(self.preview_scroll, True, True, 0)
        right_box.pack_start(sec_prev, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_back_tab1 = Gtk.Button()
        self.btn_back_tab1.get_style_context().add_class("inktype-secondary")
        self.btn_back_tab1.connect("clicked", lambda _b: self.notebook.set_current_page(0))
        foot.pack_start(self.btn_back_tab1, False, False, 0)

        self.btn_next_tab3 = Gtk.Button()
        self.btn_next_tab3.get_style_context().add_class("inktype-primary")
        self.btn_next_tab3.connect("clicked", lambda _b: self.notebook.set_current_page(2))
        foot.pack_end(self.btn_next_tab3, False, False, 0)
        outer.pack_start(foot, False, False, 0)
        return outer

    def _build_tab3(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.set_border_width(8)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.get_style_context().add_class("inktype-section")
        left.set_size_request(220, -1)

        kern_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.lbl_kern_hdr = Gtk.Label()
        self.lbl_kern_hdr.get_style_context().add_class("inktype-section-title")
        self.lbl_kern_hdr.set_xalign(0.0)
        btn_kern_prev = Gtk.Button(label="‹")
        btn_kern_prev.get_style_context().add_class("inktype-secondary")
        btn_kern_prev.connect("clicked", lambda _b: self._step_kerning_pair(-1))
        btn_kern_next = Gtk.Button(label="›")
        btn_kern_next.get_style_context().add_class("inktype-secondary")
        btn_kern_next.connect("clicked", lambda _b: self._step_kerning_pair(1))
        kern_top.pack_start(self.lbl_kern_hdr, True, True, 0)
        kern_top.pack_start(btn_kern_prev, False, False, 0)
        kern_top.pack_start(btn_kern_next, False, False, 0)
        left.pack_start(kern_top, False, False, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.entry_kern_add = Gtk.Entry()
        self.entry_kern_add.set_max_length(2)
        self.entry_kern_add.connect("activate", self._on_add_kerning_pair)
        self.btn_kern_add = Gtk.Button()
        self.btn_kern_add.get_style_context().add_class("inktype-secondary")
        self.btn_kern_add.connect("clicked", self._on_add_kerning_pair)
        add_row.pack_start(self.entry_kern_add, True, True, 0)
        add_row.pack_end(self.btn_kern_add, False, False, 0)
        left.pack_start(add_row, False, False, 0)

        kscroll = Gtk.ScrolledWindow()
        kscroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.kern_listbox = Gtk.ListBox()
        self.kern_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.kern_listbox.connect("row-selected", self._on_kern_row_selected)
        kscroll.add(self.kern_listbox)
        left.pack_start(kscroll, True, True, 0)
        outer.pack_start(left, False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.get_style_context().add_class("inktype-section")

        self.kern_canvas = Gtk.Image()
        self.kern_canvas.set_size_request(460, 320)
        right.pack_start(self.kern_canvas, True, True, 0)

        ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_kern_val = Gtk.Label()
        self.scale_kern = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -250, 250, 5)
        self.scale_kern.set_value(0)
        self.scale_kern.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale_kern.connect("value-changed", self._on_kern_slider_changed)

        self.btn_kern_reset = Gtk.Button()
        self.btn_kern_reset.get_style_context().add_class("inktype-secondary")
        self.btn_kern_reset.connect("clicked", lambda _b: self.scale_kern.set_value(0))

        ctrl.pack_start(self.lbl_kern_val, False, False, 0)
        ctrl.pack_start(self.scale_kern, True, True, 0)
        ctrl.pack_end(self.btn_kern_reset, False, False, 0)
        right.pack_start(ctrl, False, False, 0)

        outer.pack_start(right, True, True, 0)

        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        wrap.pack_start(outer, True, True, 0)

        kfoot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        kfoot.set_margin_start(8)
        kfoot.set_margin_end(8)
        kfoot.set_margin_bottom(8)

        self.lbl_export_status = Gtk.Label(label="")
        self.lbl_export_status.get_style_context().add_class("inktype-muted")
        self.lbl_export_status.set_xalign(0.0)
        kfoot.pack_start(self.lbl_export_status, True, True, 0)

        self.btn_export = Gtk.Button()
        self.btn_export.get_style_context().add_class("inktype-primary")
        self.btn_export.connect("clicked", self._on_export_clicked)
        kfoot.pack_end(self.btn_export, False, False, 0)

        wrap.pack_start(kfoot, False, False, 0)
        return wrap

    def _rebuild_kerning_list(self):
        for r in list(self.kern_listbox.get_children()):
            self.kern_listbox.remove(r)
        sel_row = None
        for pair in self.kerning_list:
            row = Gtk.ListBoxRow()
            row._pair = pair
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            hb.set_border_width(4)
            lbl_p = Gtk.Label(label=pair)
            lbl_p.set_xalign(0.0)
            val = int(self.kerning_pairs.get(pair, 0))
            lbl_v = Gtk.Label(label=f"{val:+d}" if val != 0 else "0")
            lbl_v.get_style_context().add_class("inktype-ok" if val != 0 else "inktype-muted")
            hb.pack_start(lbl_p, True, True, 0)
            hb.pack_end(lbl_v, False, False, 0)
            row.add(hb)
            self.kern_listbox.add(row)
            if pair == self.selected_kern_pair:
                sel_row = row
        self.kern_listbox.show_all()
        if sel_row is not None:
            self.kern_listbox.select_row(sel_row)

    def _on_add_kerning_pair(self, _w):
        txt = self.entry_kern_add.get_text()
        if len(txt) != 2:
            return
        if txt not in self.kerning_list:
            self.kerning_list.insert(0, txt)
        self.selected_kern_pair = txt
        self.entry_kern_add.set_text("")
        self._rebuild_kerning_list()
        self._redraw_kerning_canvas()

    def _sync_kern_slider_from_pair(self) -> None:
        self._syncing_controls = True
        self.scale_kern.set_value(int(self.kerning_pairs.get(self.selected_kern_pair, 0)))
        self._syncing_controls = False

    def _step_kerning_pair(self, delta: int) -> None:
        if not self.kerning_list:
            return
        try:
            idx = self.kerning_list.index(self.selected_kern_pair)
        except ValueError:
            idx = 0
        nxt_idx = (idx + delta) % len(self.kerning_list)
        self.selected_kern_pair = self.kerning_list[nxt_idx]
        self._rebuild_kerning_list()
        self._sync_kern_slider_from_pair()
        self._redraw_kerning_canvas()

    def _on_kern_row_selected(self, _lb, row):
        if row is None:
            return
        self.selected_kern_pair = row._pair
        self._sync_kern_slider_from_pair()
        self._redraw_kerning_canvas()

    def _on_kern_slider_changed(self, scale):
        if self._syncing_controls:
            return
        val = int(round(scale.get_value()))
        if val == 0:
            self.kerning_pairs.pop(self.selected_kern_pair, None)
        else:
            self.kerning_pairs[self.selected_kern_pair] = val
        self._dirty_edits = True
        sel_row = self.kern_listbox.get_selected_row()
        if sel_row is not None:
            hb = sel_row.get_child()
            children = hb.get_children()
            if len(children) >= 2:
                children[1].set_text(f"{val:+d}" if val != 0 else "0")
        self._redraw_kerning_canvas()
        self._queue_preview_redraw()

    def _on_meta_changed(self, _w=None):
        if self._syncing_controls:
            return
        self._dirty_edits = True
        self.metadata.font_family = self.settings.font_name
        self.metadata.subfamily = self.settings.style_subfamily
        self.metadata.version = self.entry_meta_ver.get_text().strip() or "Version 1.000"
        for attr, ent in self.meta_entries.items():
            setattr(self.metadata, attr, ent.get_text().strip())
        self.metadata.weight_class = int(self.spin_meta_weight.get_value())
        w_id = self.combo_meta_width.get_active_id()
        if w_id:
            self.metadata.width_class = int(w_id)
        fs_id = self.combo_meta_fstype.get_active_id()
        if fs_id is not None:
            self.metadata.fs_type = int(fs_id)

    def _on_save_creator_profile(self, _btn):
        self._on_meta_changed()
        if save_creator_profile(self.metadata):
            self.lbl_export_status.set_text(self.i18n.t("st_profile_saved"))

    def _on_save_project_clicked(self, _btn):
        self._on_meta_changed()
        default_name = f"{self.settings.font_name.replace(' ', '_')}.inktype"
        path, _ext = show_save_font_dialog(
            parent_window=self,
            title=self.i18n.t("st_btn_save_proj"),
            default_filename=default_name,
            formats=[("inktype", "Inktype Project (*.inktype)")],
        )
        if not path:
            return
        try:
            save_inktype_project(
                filepath=path,
                glyphs=self.glyphs,
                settings=self.settings,
                metadata=self.metadata,
                kerning_pairs=self.kerning_pairs,
            )
            self.has_exported = True
            self._dirty_edits = False
            self.lbl_export_status.set_text(self.i18n.t("st_proj_saved", name=os.path.basename(path)))
        except Exception as exc:
            log_error("StudioWindow._on_save_project_clicked", exc)
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=self.i18n.t("st_proj_err_title"),
            )
            dlg.format_secondary_text(str(exc))
            dlg.run()
            dlg.destroy()

    def _read_clipboard_svg_bytes(self) -> Optional[bytes]:
        """Membaca data vektor SVG dari clipboard sistem (hasil Ctrl+C / Copy di Inkscape)."""
        try:
            cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            for mime in ("image/svg+xml", "image/x-inkscape-svg"):
                atom = Gdk.Atom.intern(mime, False)
                sel = cb.wait_for_contents(atom)
                if sel is not None:
                    data = sel.get_data()
                    if data and b"<svg" in data:
                        return bytes(data)
            txt = cb.wait_for_text()
            if txt and "<svg" in txt:
                return txt.encode("utf-8")
        except Exception:
            pass
        return None

    def _stop_clipboard_watch(self) -> None:
        if self._clip_timer_id is not None:
            try:
                GLib.source_remove(self._clip_timer_id)
            except Exception:
                pass
            self._clip_timer_id = None
        self._clip_ticks = 0

    def _poll_clipboard_svg(self) -> bool:
        """Memantau clipboard untuk menangkap hasil Ctrl+C / Copy dari Inkscape secara instan."""
        self._clip_ticks += 1
        if self._clip_ticks > 200:  # Timeout otomatis ~90 detik
            self._stop_clipboard_watch()
            self.lbl_export_status.set_text("")
            return False

        raw_svg = self._read_clipboard_svg_bytes()
        if not raw_svg:
            return True

        sig = hashlib.sha1(raw_svg).hexdigest()
        if sig == self._clip_baseline_hash:
            return True

        try:
            raw_objs = extract_objects_from_svg_bytes(raw_svg)
            if not raw_objs:
                self._clip_baseline_hash = sig
                return True
            self._clip_baseline_hash = sig
            self._stop_clipboard_watch()
            incoming = scan_and_classify_objects(raw_objs, self.brain, mode="auto")
            if incoming:
                self._merge_incoming_glyphs(incoming)
        except Exception as exc:
            log_error("StudioWindow._poll_clipboard_svg", exc)
            self._stop_clipboard_watch()
        return False

    def _on_fab_insert_clicked(self, _btn):
        """Aktifkan pemantau Ctrl+C lalu bawa jendela Inkscape ke depan."""
        if self._clip_timer_id is not None:
            self._stop_clipboard_watch()
            self.lbl_export_status.set_text(self.i18n.t("st_clip_cancel"))
            return

        cur_svg = self._read_clipboard_svg_bytes()
        self._clip_baseline_hash = hashlib.sha1(cur_svg).hexdigest() if cur_svg else ""
        self._clip_ticks = 0
        self.lbl_export_status.set_text(self.i18n.t("st_clip_waiting"))
        self._clip_timer_id = GLib.timeout_add(450, self._poll_clipboard_svg)

        focused = focus_inkscape_window()
        if not focused:
            self.iconify()

    def _load_project_from_path(self, path: str) -> bool:
        try:
            pending_inserted = list(self.glyphs) if self._is_fresh_canvas_session else []
            proj = load_inktype_project(path)
            loaded_glyphs = proj["glyphs"]
            if pending_inserted:
                max_row = max([g.row_index for g in loaded_glyphs] or [-1])
                ins_row = max_row + 1
                existing_ids = {getattr(g, "svg_id", "") for g in loaded_glyphs if getattr(g, "svg_id", "")}
                for ng in pending_inserted:
                    sid = getattr(ng, "svg_id", "")
                    if sid and sid in existing_ids:
                        continue
                    ng.is_inserted = True
                    ng.row_index = ins_row
                    loaded_glyphs.append(ng)
                reindex_alternates(loaded_glyphs)
            self._is_fresh_canvas_session = False
            self._dirty_edits = False
            self.glyphs = loaded_glyphs
            self.metadata = proj["metadata"]
            self.kerning_pairs = proj["kerning_pairs"]
            for pair in self.kerning_pairs:
                if pair not in self.kerning_list:
                    self.kerning_list.insert(0, pair)

            m = proj.get("metrics", {})
            self._syncing_controls = True
            self.settings.font_name = m.get("font_name", self.metadata.font_family)
            self.settings.preset_key = m.get("preset_key", DEFAULT_PRESET_KEY)
            self.settings.sidebearing = m.get("sidebearing", self.settings.sidebearing)
            self.settings.word_space = m.get("word_space", self.settings.word_space)
            self.settings.line_gap = m.get("line_gap", self.settings.line_gap)
            self.settings.all_caps = bool(m.get("all_caps", False))
            self.settings.auto_italic = bool(m.get("auto_italic", False))
            self.settings.italic_angle = float(m.get("italic_angle", 12.0))
            self.settings.auto_bold = bool(m.get("auto_bold", False))
            self.settings.bold_amount = float(m.get("bold_amount", 18.0))

            self.entry_st_fname.set_text(self.settings.font_name)
            self.entry_meta_ver.set_text(self.metadata.version)
            for attr, ent in self.meta_entries.items():
                ent.set_text(str(getattr(self.metadata, attr, "") or ""))
            self.spin_meta_weight.set_value(self.metadata.weight_class)
            self.combo_meta_width.set_active_id(str(self.metadata.width_class))
            self.combo_meta_fstype.set_active_id(str(self.metadata.fs_type))
            self.combo_preset.set_active_id(self.settings.preset_key)
            if self.settings.sidebearing is not None:
                self.spin_sb.set_value(self.settings.sidebearing)
            if self.settings.word_space is not None:
                self.spin_ws.set_value(self.settings.word_space)
            if self.settings.line_gap is not None:
                self.spin_lg.set_value(self.settings.line_gap)
            self.chk_allcaps.set_active(self.settings.all_caps)
            self.chk_italic.set_active(self.settings.auto_italic)
            self.scale_italic.set_value(self.settings.italic_angle)
            self.scale_italic.set_sensitive(self.settings.auto_italic)
            self.chk_bold.set_active(self.settings.auto_bold)
            self.scale_bold.set_value(self.settings.bold_amount)
            self.scale_bold.set_sensitive(self.settings.auto_bold)
            self._syncing_controls = False

            self._update_style_badge()
            self._rebuild_tab1_content()
            self._rebuild_valign_strip()
            self._rebuild_kerning_list()
            self._queue_preview_redraw()
            self._redraw_kerning_canvas()
            self.lbl_export_status.set_text(
                self.i18n.t("st_proj_loaded", name=os.path.basename(path), n=len(self.glyphs))
            )
        except Exception as exc:
            log_error("StudioWindow._load_project_from_path", exc)
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=self.i18n.t("st_proj_err_title"),
            )
            dlg.format_secondary_text(str(exc))
            dlg.run()
            dlg.destroy()
        return False

    def _refresh_i18n(self):
        t = self.i18n.t
        self.set_title(t("app_title"))
        self.lbl_title.set_text(t("app_title"))
        self.btn_save_proj.set_label(t("st_btn_save_proj"))
        self.lbl_tab2.set_text(t("st_tab2"))
        self.lbl_tab3.set_text(t("st_tab3"))
        self.lbl_filter.set_text(t("st_filter_label"))
        self.btn_next_tab2.set_label(t("st_btn_next_tab2"))
        self.btn_next_tab3.set_label(t("st_btn_next_tab3"))
        self.btn_back_tab1.set_label(t("st_btn_back_tab1"))
        self.btn_export.set_label(t("st_btn_export"))
        self.btn_browser.set_label(t("st_btn_browser"))

        self.lbl_st_id.set_text(t("st_sec_identity"))
        self.lbl_st_fname.set_text(t("gw_font_name"))
        self.lbl_meta_ver.set_text(t("st_meta_version"))
        self.lbl_preset.set_text(t("st_preset_label"))
        self.exp_meta.set_label(t("st_meta_expander"))
        for lkey, lbl in self.meta_labels.items():
            lbl.set_text(t(lkey))
        self.lbl_meta_weight.set_text(t("st_meta_weight"))
        self.lbl_meta_width.set_text(t("st_meta_width"))
        self.lbl_meta_fstype.set_text(t("st_meta_fstype"))
        self.btn_save_profile.set_label(t("st_btn_save_profile"))

        self.lbl_st_met.set_text(t("st_sec_metrics"))
        self.lbl_sb.set_text(t("st_sidebearing"))
        self.lbl_ws.set_text(t("st_word_space"))
        self.lbl_lg.set_text(t("st_line_gap"))
        self.chk_allcaps.set_label(t("st_all_caps"))
        self.lbl_st_sty.set_text(t("st_sec_style"))
        self.chk_italic.set_label(t("st_auto_italic"))
        self.lbl_it_ang.set_text(t("st_italic_angle"))
        self.chk_bold.set_label(t("st_auto_bold"))
        self.lbl_bd_amt.set_text(t("st_bold_amount"))
        self.lbl_va_hdr.set_text(t("st_valign_header"))
        self.pos_buttons["baseline"].set_label(t("st_pos_baseline"))
        self.pos_buttons["descender"].set_label(t("st_pos_descender"))
        self.pos_buttons["middle"].set_label(t("st_pos_middle"))
        self.pos_buttons["top"].set_label(t("st_pos_top"))
        self.pos_buttons["auto"].set_label(t("st_pos_auto"))
        self.lbl_yoff.set_text(t("st_yoffset"))
        self.lbl_prev_hdr.set_text(t("st_preview_header"))
        self.entry_preview.set_placeholder_text(t("st_preview_placeholder"))
        self.btn_zoom_out.set_tooltip_text(t("st_zoom_out_tip"))
        self.btn_zoom_in.set_tooltip_text(t("st_zoom_in_tip"))
        self.btn_zoom_reset.set_tooltip_text(t("st_zoom_reset_tip"))
        self.btn_zoom_fit.set_label(t("st_zoom_fit"))
        self.btn_zoom_fit.set_tooltip_text(t("st_zoom_fit_tip"))

        self.lbl_kern_hdr.set_text(t("st_kern_header"))
        self.entry_kern_add.set_placeholder_text(t("st_kern_custom_ph"))
        self.btn_kern_add.set_label(t("st_kern_add"))
        self.lbl_kern_val.set_text(t("st_kern_value"))
        self.btn_kern_reset.set_label(t("st_kern_reset"))

        self.btn_fab_insert.set_tooltip_text(t("st_fab_insert_tip"))
        self.btn_undo.set_label(t("st_btn_undo"))
        self.btn_redo.set_label(t("st_btn_redo"))
        self._update_undo_buttons()
        self._update_filter_labels()
        self._update_style_badge()
        self._update_selected_glyph_info()
        self._rebuild_tab1_content()

    def _on_tab_switched(self, _nb, _page, page_num):
        if page_num == 1:
            self._rebuild_valign_strip()
            self._queue_preview_redraw()
        elif page_num == 2:
            self._redraw_kerning_canvas()

    def _on_st_name_changed(self, ent):
        if self._syncing_controls:
            return
        self._dirty_edits = True
        self.settings.font_name = ent.get_text().strip() or "MyFont"

    def _on_preset_changed(self, combo):
        if self._syncing_controls:
            return
        self._dirty_edits = True
        pk = combo.get_active_id() or DEFAULT_PRESET_KEY
        self.settings.preset_key = pk
        pr = get_preset(pk)
        self._syncing_controls = True
        self.spin_sb.set_value(pr.H_lsb)
        self.spin_ws.set_value(pr.space)
        self.spin_lg.set_value(pr.sTypoLineGap)
        self._syncing_controls = False
        self.settings.sidebearing = pr.H_lsb
        self.settings.word_space = pr.space
        self.settings.line_gap = pr.sTypoLineGap
        self.settings.monospace_fixed = (pk == "monospace")
        self._queue_preview_redraw()

    def _on_metric_changed(self, _w):
        if self._syncing_controls:
            return
        self._dirty_edits = True
        self.settings.sidebearing = int(self.spin_sb.get_value())
        self.settings.word_space = int(self.spin_ws.get_value())
        self.settings.line_gap = int(self.spin_lg.get_value())
        self._queue_preview_redraw()

    def _on_style_toggled(self, _w):
        if self._syncing_controls:
            return
        self._dirty_edits = True
        self.settings.all_caps = self.chk_allcaps.get_active()
        self.settings.auto_italic = self.chk_italic.get_active()
        self.settings.italic_angle = float(self.scale_italic.get_value())
        self.scale_italic.set_sensitive(self.settings.auto_italic)

        self.settings.auto_bold = self.chk_bold.get_active()
        self.settings.bold_amount = float(self.scale_bold.get_value())
        self.scale_bold.set_sensitive(self.settings.auto_bold)

        self._update_style_badge()
        self._queue_preview_redraw()

    def _update_style_badge(self):
        self.lbl_active_style.set_text(self.i18n.t("st_active_style", style=self.settings.style_subfamily))

    def _get_selected_glyph(self) -> Optional[DetectedGlyph]:
        if not self.selected_glyph_uid:
            return None
        for g in self.glyphs:
            if g.uid == self.selected_glyph_uid:
                return g
        return None

    def _deselect_glyph(self):
        if self.selected_glyph_uid is None:
            return
        self.selected_glyph_uid = None
        self._rebuild_valign_strip()
        self._queue_preview_redraw()

    def _on_window_bg_click(self, _widget, _event):
        if self.notebook.get_current_page() == 1 and self.selected_glyph_uid is not None:
            self._deselect_glyph()
        return False

    def _on_preview_press(self, _widget, event):
        if event.button == 1:
            self._pan_dragging = True
            self._pan_start_x = event.x_root
            hadj = self.preview_scroll.get_hadjustment()
            self._pan_start_hadj = hadj.get_value() if hadj is not None else 0.0
        if self.selected_glyph_uid is not None:
            self._deselect_glyph()
        return False

    def _on_preview_release(self, _widget, _event):
        self._pan_dragging = False
        return False

    def _on_preview_motion(self, _widget, event):
        if not self._pan_dragging:
            return False
        hadj = self.preview_scroll.get_hadjustment()
        if hadj is not None:
            dx = self._pan_start_x - event.x_root
            new_v = max(hadj.get_lower(), min(hadj.get_upper() - hadj.get_page_size(), self._pan_start_hadj + dx))
            hadj.set_value(new_v)
        return True

    def _on_strip_scroll(self, _widget, event):
        hadj = self.strip_scroll.get_hadjustment()
        if hadj is None:
            return False
        step = 48.0
        delta = 0.0
        if event.direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.LEFT):
            delta = -step
        elif event.direction in (Gdk.ScrollDirection.DOWN, Gdk.ScrollDirection.RIGHT):
            delta = step
        elif event.direction == Gdk.ScrollDirection.SMOOTH:
            ok, dx, dy = event.get_scroll_deltas()
            if ok:
                delta = (dx if abs(dx) > abs(dy) else dy) * step
        if delta != 0.0:
            new_v = max(hadj.get_lower(), min(hadj.get_upper() - hadj.get_page_size(), hadj.get_value() + delta))
            hadj.set_value(new_v)
            return True
        return False

    def _rebuild_valign_strip(self):
        hadj = self.strip_scroll.get_hadjustment() if hasattr(self, "strip_scroll") else None
        saved_x = hadj.get_value() if hadj is not None else 0.0

        for c in list(self.valign_strip.get_children()):
            self.valign_strip.remove(c)
        for g in self.glyphs:
            lbl = g.char if g.alt_index == 0 else f"{g.char}·{g.alt_index}"
            btn = Gtk.Button(label=lbl)
            if g.uid == self.selected_glyph_uid:
                btn.get_style_context().add_class("inktype-primary")
            else:
                btn.get_style_context().add_class("inktype-secondary")
            btn.connect("clicked", self._on_select_glyph_for_valign, g.uid)
            self.valign_strip.pack_start(btn, False, False, 0)
        self.valign_strip.show_all()
        if hadj is not None and saved_x > 0.0:
            def _restore_h(v=saved_x):
                adj = self.strip_scroll.get_hadjustment()
                adj.set_value(min(v, max(0.0, adj.get_upper() - adj.get_page_size())))
                return False
            GLib.idle_add(_restore_h)
        self._update_selected_glyph_info()

    def _on_select_glyph_for_valign(self, _btn, uid: str):
        if self.selected_glyph_uid == uid:
            self._deselect_glyph()
            return
        self.selected_glyph_uid = uid
        self._rebuild_valign_strip()
        g = self._get_selected_glyph()
        if g and g.char and g.char not in self.preview_text:
            self.entry_preview.set_text(self.preview_text + " " + g.char)
        self._queue_preview_redraw()

    def _update_selected_glyph_info(self):
        g = self._get_selected_glyph()
        t = self.i18n.t
        ctx = self.lbl_va_sel.get_style_context()
        if g is None:
            ctx.remove_class("inktype-ok")
            ctx.add_class("inktype-muted")
            self.lbl_va_sel.set_text(t("st_valign_none"))
            for b in self.pos_buttons.values():
                b.set_sensitive(False)
            self.spin_yoff.set_sensitive(False)
            self._syncing_controls = True
            self.spin_yoff.set_value(0)
            self._syncing_controls = False
            return

        ctx.remove_class("inktype-muted")
        ctx.add_class("inktype-ok")
        lbl = g.char if g.alt_index == 0 else f"{g.char}.{g.alt_index}"
        self.lbl_va_sel.set_text(t("st_valign_selected", lbl=lbl) + f" {g.v_align}")
        for b in self.pos_buttons.values():
            b.set_sensitive(True)
        self.spin_yoff.set_sensitive(True)
        self._syncing_controls = True
        self.spin_yoff.set_value(g.y_offset)
        self._syncing_controls = False

    def _on_pos_preset_clicked(self, _btn, pkey: str):
        g = self._get_selected_glyph()
        if g is None or g.v_align == pkey:
            return
        self._push_history(self.i18n.t("st_act_valign", ch=g.char))
        g.v_align = pkey
        self._update_selected_glyph_info()
        self._queue_preview_redraw()

    def _on_yoff_changed(self, spin):
        if self._syncing_controls:
            return
        g = self._get_selected_glyph()
        if g is None:
            return
        new_val = float(spin.get_value())
        if abs(new_val - g.y_offset) < 1e-6:
            return
        self._push_history(
            self.i18n.t("st_act_yoffset", ch=g.char),
            coalesce_key=f"yoff:{g.uid}",
        )
        g.y_offset = new_val
        self._queue_preview_redraw()

    def _push_history(self, label: str, coalesce_key: Optional[str] = None):
        self._dirty_edits = True
        self.history.push(self.glyphs, self.selected_glyph_uid, label, coalesce_key=coalesce_key)
        self._update_undo_buttons()

    def _update_undo_buttons(self):
        if not hasattr(self, "btn_undo"):
            return
        t = self.i18n.t
        self.btn_undo.set_sensitive(self.history.can_undo)
        self.btn_redo.set_sensitive(self.history.can_redo)
        if self.history.can_undo:
            self.btn_undo.set_tooltip_text(t("st_undo_tooltip_action", action=self.history.next_undo_label))
        else:
            self.btn_undo.set_tooltip_text(t("st_undo_tooltip"))
        if self.history.can_redo:
            self.btn_redo.set_tooltip_text(t("st_redo_tooltip_action", action=self.history.next_redo_label))
        else:
            self.btn_redo.set_tooltip_text(t("st_redo_tooltip"))

    def _do_undo(self):
        res = self.history.undo(self.glyphs, self.selected_glyph_uid)
        if res is None:
            return
        self.glyphs, self.selected_glyph_uid, _label = res
        self._update_undo_buttons()
        self._rebuild_tab1_content()
        self._rebuild_valign_strip()
        self._queue_preview_redraw()

    def _do_redo(self):
        res = self.history.redo(self.glyphs, self.selected_glyph_uid)
        if res is None:
            return
        self.glyphs, self.selected_glyph_uid, _label = res
        self._update_undo_buttons()
        self._rebuild_tab1_content()
        self._rebuild_valign_strip()
        self._queue_preview_redraw()

    def _on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            if self._clip_timer_id is not None:
                self._stop_clipboard_watch()
                self.lbl_export_status.set_text(self.i18n.t("st_clip_cancel"))
                return True
            if self.selected_glyph_uid is not None:
                self._deselect_glyph()
                return True

        state = event.state & Gdk.ModifierType.MODIFIER_MASK
        cmd_mask = Gdk.ModifierType.CONTROL_MASK
        if sys.platform == "darwin":
            cmd_mask |= Gdk.ModifierType.META_MASK | Gdk.ModifierType.SUPER_MASK
        ctrl = bool(state & cmd_mask)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if not ctrl:
            return False

        focus = self.get_focus()
        if isinstance(focus, Gtk.Entry):
            return False

        keyval = Gdk.keyval_to_lower(event.keyval)
        if keyval == Gdk.KEY_z and not shift:
            if self.history.can_undo:
                self._do_undo()
            return True
        elif (keyval == Gdk.KEY_y and not shift) or (keyval == Gdk.KEY_z and shift):
            if self.history.can_redo:
                self._do_redo()
            return True
        return False

    def _queue_preview_redraw(self):
        if not hasattr(self, "preview_img"):
            return
        try:
            alloc = self.preview_scroll.get_allocation()
            vh = max(alloc.height - 20, 240)
            vw = max(alloc.width - 10, 480)
            base_px = min(vh * 0.62, 165.0)
            sc = (base_px * self.preview_zoom) / 1000.0
            total_adv = self._compute_preview_total_adv_1000()
            req_w = min(3200, max(vw, int(math.ceil(total_adv * sc + 90))))
            self.preview_area.set_size_request(req_w, vh)
            preset, glyph_by_char, scale_1000 = self._preview_layout_params()
            pb = render_live_preview_pixbuf(
                w=req_w,
                h=vh,
                text=self.preview_text,
                glyph_by_char=glyph_by_char,
                preset=preset,
                scale_1000=scale_1000,
                settings=self.settings,
                kerning_pairs=self.kerning_pairs,
                selected_uid=self.selected_glyph_uid,
                zoom=self.preview_zoom,
                is_dark=self.i18n.is_dark,
            )
            self.preview_img.set_from_pixbuf(pb)
        except Exception as exc:
            log_error("StudioWindow._queue_preview_redraw", exc)

    def _redraw_kerning_canvas(self):
        if not hasattr(self, "kern_canvas"):
            return
        try:
            alloc = self.kern_canvas.get_allocation()
            w = max(alloc.width, 460)
            h = max(alloc.height, 300)
            preset, glyph_by_char, scale_1000 = self._preview_layout_params()
            kern_val = int(self.kerning_pairs.get(self.selected_kern_pair, 0))
            pb = render_kerning_pair_pixbuf(
                w=w,
                h=h,
                pair=self.selected_kern_pair,
                glyph_by_char=glyph_by_char,
                preset=preset,
                scale_1000=scale_1000,
                settings=self.settings,
                kern_val=kern_val,
                is_dark=self.i18n.is_dark,
            )
            self.kern_canvas.set_from_pixbuf(pb)
        except Exception as exc:
            log_error("StudioWindow._redraw_kerning_canvas", exc)

    def _on_preview_text_changed(self, ent):
        self.preview_text = ent.get_text()
        self._queue_preview_redraw()

    def _set_preview_zoom(self, value: float):
        self.preview_zoom = max(0.25, min(2.5, round(float(value), 2)))
        if hasattr(self, "btn_zoom_reset"):
            self.btn_zoom_reset.set_label(f"{int(round(self.preview_zoom * 100))}%")
        self._queue_preview_redraw()

    def _step_preview_zoom(self, delta: float):
        self._set_preview_zoom(self.preview_zoom + delta)

    def _on_preview_scroll(self, _widget, event):
        state = event.state & Gdk.ModifierType.MODIFIER_MASK
        zoom_mask = Gdk.ModifierType.CONTROL_MASK
        if sys.platform == "darwin":
            zoom_mask |= Gdk.ModifierType.META_MASK | Gdk.ModifierType.SUPER_MASK
        ctrl = bool(state & zoom_mask)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)

        if ctrl:
            if event.direction == Gdk.ScrollDirection.UP:
                self._step_preview_zoom(0.10)
                return True
            elif event.direction == Gdk.ScrollDirection.DOWN:
                self._step_preview_zoom(-0.10)
                return True
            elif event.direction == Gdk.ScrollDirection.SMOOTH:
                ok, _dx, dy = event.get_scroll_deltas()
                if ok and abs(dy) > 0.01:
                    self._step_preview_zoom(-0.10 if dy > 0 else 0.10)
                return True
        elif shift:
            hadj = self.preview_scroll.get_hadjustment()
            if hadj is not None:
                step = 60.0
                delta = 0.0
                if event.direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.LEFT):
                    delta = -step
                elif event.direction in (Gdk.ScrollDirection.DOWN, Gdk.ScrollDirection.RIGHT):
                    delta = step
                elif event.direction == Gdk.ScrollDirection.SMOOTH:
                    ok, dx, dy = event.get_scroll_deltas()
                    if ok:
                        delta = (dx if abs(dx) > abs(dy) else dy) * step
                if delta != 0.0:
                    new_v = max(hadj.get_lower(), min(hadj.get_upper() - hadj.get_page_size(), hadj.get_value() + delta))
                    hadj.set_value(new_v)
                    return True
        return False

    def _preview_layout_params(self):
        preset = get_preset(self.settings.preset_key)
        glyph_by_char: Dict[str, DetectedGlyph] = {}
        for g in self.glyphs:
            if g.alt_index == 0 and g.char not in glyph_by_char:
                glyph_by_char[g.char] = g
        if self.settings.all_caps:
            for ch_up in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                if ch_up in glyph_by_char:
                    glyph_by_char[ch_up.lower()] = glyph_by_char[ch_up]

        ref_caps = [
            (g.bbox[3] - g.bbox[1])
            for g in self.glyphs
            if g.alt_index == 0 and g.char in ("H", "E", "I", "M", "A", "T", "B", "N")
        ]
        if ref_caps:
            ref_caps.sort()
            canvas_cap = ref_caps[len(ref_caps) // 2]
        else:
            canvas_cap = max([g.row_cap_height for g in self.glyphs] or [100.0])
        scale_1000 = float(preset.sCapHeight) / max(canvas_cap, 1e-3)
        return preset, glyph_by_char, scale_1000

    def _compute_preview_total_adv_1000(self) -> float:
        preset, glyph_by_char, scale_1000 = self._preview_layout_params()
        ws_1000 = self.settings.word_space if self.settings.word_space is not None else preset.space
        is_mono = (self.settings.preset_key == "monospace")
        text = self.preview_text or "Abcdefg 123"
        total = 0.0
        for i, ch in enumerate(text):
            if ch == " ":
                total += float(ws_1000)
                continue
            g = glyph_by_char.get(ch)
            if g is None:
                total += float(ws_1000) * 0.65
                continue
            gx0, _gy0, gx1, _gy1 = g.bbox
            gw_1000 = max((gx1 - gx0) * scale_1000, 10.0)
            sb_1000 = compute_optical_sidebearing(g.char[0], preset, self.settings.sidebearing)
            if is_mono:
                total += max(float(preset.space), gw_1000 + 40.0)
            else:
                total += gw_1000 + 2.0 * sb_1000
            if i + 1 < len(text):
                total += float(self.kerning_pairs.get(ch + text[i + 1], 0))
        return max(total, 200.0)

    def _fit_preview_zoom(self):
        alloc = self.preview_scroll.get_allocation()
        w = max(alloc.width, 320)
        h = max(alloc.height, 200)
        base_px_per_1000 = min(h * 0.62, 165.0)
        total_adv_1000 = self._compute_preview_total_adv_1000()
        avail_w = max(120.0, float(w) - 112.0)
        fit_z = avail_w / max(total_adv_1000 * (base_px_per_1000 / 1000.0), 1.0)
        self._set_preview_zoom(fit_z)

    def _on_test_browser_clicked(self, _btn):
        if not self.glyphs:
            return
        self._on_meta_changed()
        try:
            html_path = generate_browser_test_html(
                self.glyphs,
                self.settings,
                lang=self.i18n.active_lang,
                metadata=self.metadata,
                kerning_pairs=self.kerning_pairs,
            )
            webbrowser.open(Path(html_path).resolve().as_uri())
        except Exception as exc:
            log_error("StudioWindow._on_test_browser_clicked", exc)
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=self.i18n.t("dlg_export_err_title"),
            )
            dlg.format_secondary_text(str(exc))
            dlg.run()
            dlg.destroy()

    def _on_export_clicked(self, _btn):
        if not self.glyphs or self.is_exporting:
            return
        self._on_meta_changed()
        t = self.i18n.t
        formats = get_supported_export_formats()
        default_fname = suggest_export_filename(self.settings, formats[0][0])

        out_path, chosen_fmt = show_save_font_dialog(
            parent_window=self,
            title=t("st_save_dialog_title"),
            default_filename=default_fname,
            formats=formats,
        )
        if not out_path:
            return

        self.is_exporting = True
        self.btn_export.set_sensitive(False)
        self.lbl_export_status.set_text(t("st_exporting_wait"))

        def _worker():
            try:
                report = compile_font(
                    self.glyphs,
                    self.settings,
                    out_path,
                    target_fmt=chosen_fmt,
                    metadata=self.metadata,
                    kerning_pairs=self.kerning_pairs,
                )
                GLib.idle_add(self._on_export_done, report, None)
            except Exception as exc:
                log_error("StudioWindow.compile_font", exc)
                GLib.idle_add(self._on_export_done, None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_export_done(self, report: Optional[Dict], err: Optional[str]):
        t = self.i18n.t
        self.is_exporting = False
        self.btn_export.set_sensitive(True)
        self.lbl_export_status.set_text("")

        if err:
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=t("dlg_export_err_title"),
            )
            dlg.format_secondary_text(err)
            dlg.run()
            dlg.destroy()
            return False

        self.has_exported = True
        self._dirty_edits = False
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text=t("dlg_export_ok_title"),
        )
        dlg.format_secondary_text(
            t(
                "dlg_export_ok_body",
                path=report["output_path"],
                fmt=report["format"],
                upm=report["upm"],
                style=report["style"],
                count=report["glyph_count"],
                alts=report["alt_count"],
                kb=report["file_size"] / 1024.0,
            )
        )
        dlg.run()
        dlg.destroy()
        return False

    def _on_delete_event(self, _widget, _event):
        if self.has_exported or not self.glyphs:
            self._cleanup_and_quit()
            return False

        t = self.i18n.t
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=t("dlg_close_title"),
        )
        dlg.format_secondary_text(t("dlg_close_body"))
        dlg.add_button(t("dlg_btn_back"), 1)
        dlg.add_button(t("dlg_btn_discard"), 2)
        res = dlg.run()
        dlg.destroy()

        if res == 2:
            self.discarded = True
            self.show_canvas_labels = False
            self._cleanup_and_quit()
            return False
        return True

    def _cleanup_and_quit(self):
        self._stop_clipboard_watch()
        if self._ipc_timer_id is not None:
            try:
                GLib.source_remove(self._ipc_timer_id)
            except Exception:
                pass
            self._ipc_timer_id = None
        release_session_lock(self.payload_path)
        self.i18n.unsubscribe(self._refresh_i18n)
        if hasattr(self.btn_translate, "_refresh_cb"):
            self.i18n.unsubscribe(self.btn_translate._refresh_cb)
        try:
            import tempfile
            draft_path = os.path.join(tempfile.gettempdir(), "inktype_autosave_draft.inktype")
            if self.glyphs:
                save_inktype_project(
                    draft_path,
                    glyphs=self.glyphs,
                    settings=self.settings,
                    metadata=self.metadata,
                    kerning_pairs=self.kerning_pairs,
                )
        except Exception as exc:
            log_error("StudioWindow.autosave", exc)
        self.destroy()
        Gtk.main_quit()


def _main_detached(payload_path: Optional[str] = None):
    if payload_path is None:
        if len(sys.argv) < 2:
            sys.exit(0)
        payload_path = sys.argv[1]
    set_windows_app_id()
    try:
        with open(payload_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        i18n = I18NManager()
        brain = load_brain_chip()
        glyphs = deserialize_glyphs(payload.get("glyphs", []))
        font_name = payload.get("font_name", "MyFont")
        show_labels = bool(payload.get("show_canvas_labels", True))
        open_proj = payload.get("open_project_path") or None

        studio = StudioWindow(
            glyphs=glyphs,
            brain=brain,
            i18n=i18n,
            font_name=font_name,
            show_canvas_labels=show_labels,
            payload_path=payload_path,
            open_project_path=open_proj,
        )
        studio.show_all()
        Gtk.main()
    except Exception as exc:
        log_error("ui_studio._main_detached", exc)
        release_session_lock(payload_path)
        try:
            dlg = Gtk.MessageDialog(
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text="Inktype Font Studio",
            )
            dlg.format_secondary_text(str(exc))
            dlg.run()
            dlg.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    _main_detached()
