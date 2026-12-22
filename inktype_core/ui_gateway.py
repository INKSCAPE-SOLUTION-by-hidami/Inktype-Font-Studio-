# -*- coding: utf-8 -*-
"""
ui_gateway.py — Jendela Gerbang (Gateway Window) GTK3 untuk Inktype Font Studio v2.3.11
"""

import sys
import threading
from typing import Dict, List

if sys.platform.startswith("win"):
    try:
        import ctypes
        from ctypes import wintypes
        _sh = ctypes.windll.shell32
        _sh.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        _sh.SetCurrentProcessExplicitAppUserModelID("org.inktype.fontstudio")
    except Exception:
        pass

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from .context_engine import (
    DetectedGlyph,
    get_brain_metadata,
    scan_and_classify_objects,
    summarize_glyphs,
)
from .font_compiler import (
    ExportSettings,
    compile_font,
    get_supported_export_formats,
    suggest_export_filename,
)
from .metrics_engine import DEFAULT_PRESET_KEY
from .svg_parser import RawVectorObject
from .theme_i18n import (
    I18NManager,
    apply_inkscape_theme_and_icon,
    build_translate_button,
    load_inkscape_logo_pixbuf,
)
from .win_dialog import show_open_file_dialog, show_save_font_dialog


SCAN_MODES = [
    ("auto", "gw_mode_auto"),
    ("upper", "gw_mode_upper"),
    ("lower", "gw_mode_lower"),
    ("digit", "gw_mode_digit"),
    ("punct", "gw_mode_punct"),
]


class GatewayWindow(Gtk.Window):
    """Jendela Gerbang tunggal Inktype Font Studio v2.3.11."""

    def __init__(
        self,
        raw_objects: List[RawVectorObject],
        brain: Dict,
        i18n: I18NManager,
        default_font_name: str = "MyFont",
        studio_active: bool = False,
        raw_text_count: int = 0,
    ):
        super().__init__(title=i18n.t("app_title"))
        self.raw_objects = raw_objects
        self.brain = brain
        self.brain_meta = get_brain_metadata(brain)
        self.i18n = i18n
        self.studio_active = bool(studio_active)
        self.raw_text_count = int(raw_text_count or 0)

        self.glyphs: List[DetectedGlyph] = []
        self.summary: Dict = {}
        self.scan_mode: str = "auto"
        self.is_scanning: bool = False
        self.has_exported: bool = False

        # Hasil keluar gerbang: 'studio' | 'append' | 'open_project' | 'exported' | 'discard'
        self.exit_action: str = "discard"
        self.open_project_path: str = ""
        self.show_canvas_labels: bool = True
        self.font_name: str = default_font_name or "MyFont"

        self.set_default_size(490, 440)
        self.set_resizable(False)
        self.set_position(Gtk.WindowPosition.CENTER)
        apply_inkscape_theme_and_icon(self, i18n.is_dark)

        self._build_ui()
        self.connect("delete-event", self._on_delete_event)
        self.i18n.subscribe(self._refresh_i18n)

        if self.raw_objects:
            GLib.idle_add(self._start_scan_thread)
        else:
            self._show_empty_state()

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.get_style_context().add_class("inktype-header")

        logo_pb = load_inkscape_logo_pixbuf(size=22)
        if logo_pb is not None:
            header.pack_start(Gtk.Image.new_from_pixbuf(logo_pb), False, False, 0)

        self.lbl_title = Gtk.Label(label=self.i18n.t("app_title"))
        self.lbl_title.get_style_context().add_class("inktype-title")
        self.lbl_title.set_xalign(0.0)
        header.pack_start(self.lbl_title, True, True, 0)

        self.btn_translate = build_translate_button(self.i18n)
        header.pack_end(self.btn_translate, False, False, 0)
        root.pack_start(header, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_border_width(14)
        root.pack_start(body, True, True, 0)

        # Peringatan ramah bila ditemukan objek <text> mentah
        self.lbl_raw_text_warn = Gtk.Label()
        self.lbl_raw_text_warn.get_style_context().add_class("inktype-warn-text")
        self.lbl_raw_text_warn.set_xalign(0.0)
        self.lbl_raw_text_warn.set_line_wrap(True)
        self.lbl_raw_text_warn.set_no_show_all(True)
        if self.raw_text_count > 0:
            self.lbl_raw_text_warn.show()
        body.pack_start(self.lbl_raw_text_warn, False, False, 0)

        # ZONA 1: Pemindaian Kanvas
        sec1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec1.get_style_context().add_class("inktype-section")

        self.lbl_sec1 = Gtk.Label()
        self.lbl_sec1.get_style_context().add_class("inktype-section-title")
        self.lbl_sec1.set_xalign(0.0)
        sec1.pack_start(self.lbl_sec1, False, False, 0)

        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_mode = Gtk.Label(label=self.i18n.t("gw_mode_label"))
        self.lbl_mode.set_xalign(0.0)
        mode_row.pack_start(self.lbl_mode, False, False, 0)

        self.combo_mode = Gtk.ComboBoxText()
        for key, lkey in SCAN_MODES:
            self.combo_mode.append(key, self.i18n.t(lkey))
        self.combo_mode.set_active_id("auto")
        self.combo_mode.connect("changed", self._on_mode_changed)
        mode_row.pack_start(self.combo_mode, True, True, 0)
        sec1.pack_start(mode_row, False, False, 0)

        self.chk_labels = Gtk.CheckButton(label=self.i18n.t("gw_canvas_labels"))
        self.chk_labels.set_active(True)
        self.chk_labels.connect("toggled", self._on_labels_toggled)
        sec1.pack_start(self.chk_labels, False, False, 0)
        body.pack_start(sec1, False, False, 0)

        # ZONA 2: Hasil Pembacaan
        sec2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec2.get_style_context().add_class("inktype-section")

        self.lbl_sec2 = Gtk.Label(label=self.i18n.t("gw_sec_result"))
        self.lbl_sec2.get_style_context().add_class("inktype-section-title")
        self.lbl_sec2.set_xalign(0.0)
        sec2.pack_start(self.lbl_sec2, False, False, 0)

        self.stack_res = Gtk.Stack()
        self.stack_res.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack_res.set_transition_duration(180)

        page_load = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page_load.set_margin_top(10)
        page_load.set_margin_bottom(10)
        self.lbl_load_status = Gtk.Label(label=self.i18n.t("gw_loading_scan", n=len(self.raw_objects)))
        self.lbl_load_status.set_xalign(0.0)
        self.pbar = Gtk.ProgressBar()
        self.pbar.set_show_text(True)
        page_load.pack_start(self.lbl_load_status, False, False, 0)
        page_load.pack_start(self.pbar, False, False, 0)
        self.stack_res.add_named(page_load, "loading")

        page_sum = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.lbl_sum_ok = Gtk.Label()
        self.lbl_sum_ok.get_style_context().add_class("inktype-ok")
        self.lbl_sum_ok.set_xalign(0.0)
        page_sum.pack_start(self.lbl_sum_ok, False, False, 0)

        grid_cat = Gtk.Grid(column_spacing=18, row_spacing=3)
        self.lbl_cat_upper = Gtk.Label(); self.lbl_cat_upper.set_xalign(0.0)
        self.lbl_cat_lower = Gtk.Label(); self.lbl_cat_lower.set_xalign(0.0)
        self.lbl_cat_digit = Gtk.Label(); self.lbl_cat_digit.set_xalign(0.0)
        self.lbl_cat_punct = Gtk.Label(); self.lbl_cat_punct.set_xalign(0.0)
        self.lbl_cat_alt = Gtk.Label(); self.lbl_cat_alt.set_xalign(0.0)
        grid_cat.attach(self.lbl_cat_upper, 0, 0, 1, 1)
        grid_cat.attach(self.lbl_cat_lower, 1, 0, 1, 1)
        grid_cat.attach(self.lbl_cat_digit, 0, 1, 1, 1)
        grid_cat.attach(self.lbl_cat_punct, 1, 1, 1, 1)
        grid_cat.attach(self.lbl_cat_alt, 0, 2, 2, 1)
        page_sum.pack_start(grid_cat, False, False, 0)

        self.lbl_review_note = Gtk.Label()
        self.lbl_review_note.get_style_context().add_class("inktype-warn-text")
        self.lbl_review_note.set_xalign(0.0)
        self.lbl_review_note.set_line_wrap(True)
        self.lbl_review_note.set_no_show_all(True)
        page_sum.pack_start(self.lbl_review_note, False, False, 2)

        self.lbl_brain = Gtk.Label()
        self.lbl_brain.get_style_context().add_class("inktype-muted")
        self.lbl_brain.set_xalign(0.0)
        page_sum.pack_start(self.lbl_brain, False, False, 0)
        self.stack_res.add_named(page_sum, "summary")

        page_empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.lbl_empty = Gtk.Label(label=self.i18n.t("gw_empty_msg"))
        self.lbl_empty.set_line_wrap(True)
        self.lbl_empty.set_xalign(0.0)
        page_empty.pack_start(self.lbl_empty, False, False, 6)
        self.stack_res.add_named(page_empty, "empty")

        sec2.pack_start(self.stack_res, True, True, 0)
        body.pack_start(sec2, True, True, 0)

        # ZONA 3: Identitas Font
        sec3 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec3.get_style_context().add_class("inktype-section")

        self.lbl_sec3 = Gtk.Label(label=self.i18n.t("gw_sec_identity"))
        self.lbl_sec3.get_style_context().add_class("inktype-section-title")
        self.lbl_sec3.set_xalign(0.0)
        sec3.pack_start(self.lbl_sec3, False, False, 0)

        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_font_name = Gtk.Label(label=self.i18n.t("gw_font_name"))
        self.lbl_font_name.set_xalign(0.0)
        name_row.pack_start(self.lbl_font_name, False, False, 0)

        self.entry_font_name = Gtk.Entry()
        self.entry_font_name.set_text(self.font_name)
        self.entry_font_name.connect("changed", self._on_name_changed)
        name_row.pack_start(self.entry_font_name, True, True, 0)
        sec3.pack_start(name_row, False, False, 0)
        body.pack_start(sec3, False, False, 0)

        # Zona Bawah: Buka .inktype (kiri) + Quick Ekspor / Append / Studio (kanan)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_margin_top(4)

        self.btn_open_proj = Gtk.Button(label=self.i18n.t("gw_btn_open_proj"))
        self.btn_open_proj.set_tooltip_text(self.i18n.t("gw_btn_open_proj_tip"))
        self.btn_open_proj.get_style_context().add_class("inktype-secondary")
        self.btn_open_proj.connect("clicked", self._on_open_project_clicked)
        footer.pack_start(self.btn_open_proj, False, False, 0)

        self.btn_quick = Gtk.Button(label=self.i18n.t("gw_btn_quick_export"))
        self.btn_quick.get_style_context().add_class("inktype-secondary")
        self.btn_quick.set_sensitive(False)
        self.btn_quick.connect("clicked", self._on_quick_export_clicked)

        self.btn_append = Gtk.Button(label=self.i18n.t("gw_btn_append"))
        self.btn_append.get_style_context().add_class("inktype-primary")
        self.btn_append.set_sensitive(False)
        self.btn_append.set_no_show_all(True)
        self.btn_append.connect("clicked", self._on_append_clicked)
        if self.studio_active:
            self.btn_append.show()

        self.btn_studio = Gtk.Button(label=self.i18n.t("gw_btn_studio"))
        self.btn_studio.get_style_context().add_class(
            "inktype-secondary" if self.studio_active else "inktype-primary"
        )
        self.btn_studio.set_sensitive(False)
        self.btn_studio.connect("clicked", self._on_studio_clicked)

        footer.pack_end(self.btn_studio, False, False, 0)
        if self.studio_active:
            footer.pack_end(self.btn_append, False, False, 0)
        footer.pack_end(self.btn_quick, False, False, 0)
        body.pack_start(footer, False, False, 0)

        self._refresh_i18n()

    def _refresh_i18n(self):
        t = self.i18n.t
        self.set_title(t("app_title"))
        self.lbl_title.set_text(t("app_title"))

        if self.raw_text_count > 0:
            self.lbl_raw_text_warn.set_text(t("gw_warn_raw_text", n=self.raw_text_count))

        if self.raw_objects:
            self.lbl_sec1.set_text(t("gw_sec_scan", n=len(self.raw_objects)))
        else:
            self.lbl_sec1.set_text(t("gw_sec_scan_empty"))

        self.lbl_mode.set_text(t("gw_mode_label"))
        active_id = self.combo_mode.get_active_id() or self.scan_mode
        self.combo_mode.handler_block_by_func(self._on_mode_changed)
        self.combo_mode.remove_all()
        for key, lkey in SCAN_MODES:
            self.combo_mode.append(key, t(lkey))
        self.combo_mode.set_active_id(active_id)
        self.combo_mode.handler_unblock_by_func(self._on_mode_changed)

        self.chk_labels.set_label(t("gw_canvas_labels"))
        self.lbl_sec2.set_text(t("gw_sec_result"))
        self.lbl_empty.set_text(t("gw_empty_msg"))
        self.lbl_sec3.set_text(t("gw_sec_identity"))
        self.lbl_font_name.set_text(t("gw_font_name"))
        self.btn_open_proj.set_label(t("gw_btn_open_proj"))
        self.btn_open_proj.set_tooltip_text(t("gw_btn_open_proj_tip"))
        self.btn_quick.set_label(t("gw_btn_quick_export"))
        self.btn_append.set_label(t("gw_btn_append"))
        self.btn_studio.set_label(t("gw_btn_studio"))

        if self.summary:
            self._render_summary_labels()

    def _render_summary_labels(self):
        t = self.i18n.t
        s = self.summary
        self.lbl_sum_ok.set_text(t("gw_summary_ok", total=s["total"]))
        self.lbl_cat_upper.set_text("• " + t("gw_cat_upper", n=s["upper"]))
        self.lbl_cat_lower.set_text("• " + t("gw_cat_lower", n=s["lower"]))
        self.lbl_cat_digit.set_text("• " + t("gw_cat_digit", n=s["digit"]))
        self.lbl_cat_punct.set_text("• " + t("gw_cat_punct", n=s["punct"]))
        if s["alt"] > 0:
            chars_str = ", ".join(s["alt_chars"][:8])
            self.lbl_cat_alt.set_text("• " + t("gw_cat_alt", n=s["alt"], chars=chars_str))
        else:
            self.lbl_cat_alt.set_text("• " + t("gw_cat_alt_none"))

        if s["review"] > 0:
            self.lbl_review_note.set_text(t("gw_review_note", n=s["review"]))
            self.lbl_review_note.show()
        else:
            self.lbl_review_note.hide()

        self.lbl_brain.set_text(
            t("gw_brain_info", ver=self.brain_meta["chip_version"], fonts=self.brain_meta["n_fonts_trained"])
        )

    def _show_empty_state(self):
        self.stack_res.set_visible_child_name("empty")
        self.btn_quick.set_sensitive(False)
        self.btn_append.set_sensitive(False)
        self.btn_studio.set_sensitive(False)
        self.combo_mode.set_sensitive(False)

    def _on_mode_changed(self, combo):
        new_mode = combo.get_active_id() or "auto"
        if new_mode != self.scan_mode and self.raw_objects and not self.is_scanning:
            self.scan_mode = new_mode
            self._start_scan_thread()

    def _on_labels_toggled(self, chk):
        self.show_canvas_labels = chk.get_active()

    def _on_name_changed(self, entry):
        self.font_name = entry.get_text().strip() or "MyFont"

    def _start_scan_thread(self):
        self.is_scanning = True
        self.btn_quick.set_sensitive(False)
        self.btn_append.set_sensitive(False)
        self.btn_studio.set_sensitive(False)
        self.combo_mode.set_sensitive(False)
        self.pbar.set_fraction(0.05)
        self.pbar.set_text("5%")
        self.lbl_load_status.set_text(self.i18n.t("gw_loading_scan", n=len(self.raw_objects)))
        self.stack_res.set_visible_child_name("loading")

        mode = self.scan_mode

        def _worker():
            stage_map = {
                "merging": "gw_loading_merge",
                "extracting": "gw_loading_extract",
                "inferring": "gw_loading_infer",
                "context": "gw_loading_context",
            }

            def _cb(frac, stage):
                def _ui_upd():
                    self.pbar.set_fraction(max(0.05, min(1.0, frac)))
                    self.pbar.set_text(f"{int(frac * 100)}%")
                    if stage in stage_map:
                        self.lbl_load_status.set_text(self.i18n.t(stage_map[stage]))
                    return False
                GLib.idle_add(_ui_upd)

            glyphs = scan_and_classify_objects(self.raw_objects, self.brain, mode=mode, progress_cb=_cb)
            summary = summarize_glyphs(glyphs)
            GLib.idle_add(self._on_scan_finished, glyphs, summary)

        threading.Thread(target=_worker, daemon=True).start()
        return False

    def _on_scan_finished(self, glyphs: List[DetectedGlyph], summary: Dict):
        self.is_scanning = False
        self.glyphs = glyphs
        self.summary = summary
        self.combo_mode.set_sensitive(True)

        if not glyphs:
            self._show_empty_state()
            return False

        self._render_summary_labels()
        self.stack_res.set_visible_child_name("summary")
        self.btn_quick.set_sensitive(True)
        self.btn_append.set_sensitive(True)
        self.btn_studio.set_sensitive(True)
        return False

    def _on_quick_export_clicked(self, _btn):
        if not self.glyphs:
            return
        t = self.i18n.t
        body = t("dlg_qexp_body")
        rev_n = self.summary.get("review", 0)
        if rev_n > 0:
            body += t("dlg_qexp_review_extra", n=rev_n)

        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text=t("dlg_qexp_title"),
        )
        dlg.format_secondary_text(body)
        dlg.add_button(t("dlg_btn_check_studio"), 1)
        btn_go = dlg.add_button(t("dlg_btn_export_anyway"), 2)
        btn_go.get_style_context().add_class("inktype-primary")
        res = dlg.run()
        dlg.destroy()

        if res == 1:
            self._on_studio_clicked(None)
            return
        if res != 2:
            return

        settings = ExportSettings(
            font_name=self.entry_font_name.get_text().strip() or "MyFont",
            preset_key=DEFAULT_PRESET_KEY,
        )
        formats = get_supported_export_formats()
        default_fname = suggest_export_filename(settings, formats[0][0])

        out_path, chosen_fmt = show_save_font_dialog(
            parent_window=self,
            title=t("st_save_dialog_title"),
            default_filename=default_fname,
            formats=formats,
        )
        if not out_path:
            return

        try:
            report = compile_font(self.glyphs, settings, out_path, target_fmt=chosen_fmt)
            self.has_exported = True
            self.exit_action = "exported"
            ok_dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.INFO,
                buttons=Gtk.ButtonsType.OK,
                text=t("dlg_export_ok_title"),
            )
            ok_dlg.format_secondary_text(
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
            ok_dlg.run()
            ok_dlg.destroy()
            self._cleanup_and_quit()
        except Exception as exc:
            err_dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=t("dlg_export_err_title"),
            )
            err_dlg.format_secondary_text(str(exc))
            err_dlg.run()
            err_dlg.destroy()

    def _on_open_project_clicked(self, _btn):
        path = show_open_file_dialog(
            parent_window=self,
            title=self.i18n.t("gw_btn_open_proj_tip"),
            formats=[("inktype", "Inktype Project (*.inktype)")],
        )
        if not path:
            return
        self.open_project_path = path
        self.exit_action = "open_project"
        self._cleanup_and_quit()

    def _on_append_clicked(self, _btn):
        if not self.glyphs:
            return
        self.font_name = self.entry_font_name.get_text().strip() or "MyFont"
        self.exit_action = "append"
        self._cleanup_and_quit()

    def _on_studio_clicked(self, _btn):
        if not self.glyphs:
            return
        self.font_name = self.entry_font_name.get_text().strip() or "MyFont"
        self.exit_action = "studio"
        self._cleanup_and_quit()

    def _on_delete_event(self, _widget, _event):
        if not self.glyphs or self.has_exported:
            self.exit_action = "exported" if self.has_exported else "discard"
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
            self.exit_action = "discard"
            self.show_canvas_labels = False
            self._cleanup_and_quit()
            return False
        return True

    def _cleanup_and_quit(self):
        self.i18n.unsubscribe(self._refresh_i18n)
        if hasattr(self.btn_translate, "_refresh_cb"):
            self.i18n.unsubscribe(self.btn_translate._refresh_cb)
        self.destroy()
        Gtk.main_quit()
