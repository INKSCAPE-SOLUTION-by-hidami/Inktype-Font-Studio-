#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
inktype_font_studio.py — Pintu Masuk Utama Inktype Font Studio v2.3.11 (Inkscape 1.3 - 1.5)
-------------------------------------------------------------------------------------------
- Kompatibel lintas versi Inkscape 1.3.x hingga 1.5.x tanpa pip/CMD.
- Menjalankan Jendela Gerbang GTK3 secara bersih tanpa kotak error hitam Inkscape.
- Meluncurkan Studio sebagai Detached Subprocess agar Inkscape tetap responsif.
- Mendukung Append Mode via IPC bila Studio sudah terbuka.
"""

import io
import os
import sys
import warnings

if sys.platform.startswith("win"):
    try:
        import ctypes
        from ctypes import wintypes
        _sh = ctypes.windll.shell32
        _sh.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        _sh.SetCurrentProcessExplicitAppUserModelID("org.inktype.fontstudio")
    except Exception:
        pass

EXT_DIR = os.path.dirname(os.path.abspath(__file__))
if EXT_DIR not in sys.path:
    sys.path.insert(0, EXT_DIR)
VENDOR_DIR = os.path.join(EXT_DIR, "inktype_core", "vendor")
if os.path.isdir(VENDOR_DIR) and VENDOR_DIR not in sys.path:
    sys.path.append(VENDOR_DIR)

warnings.filterwarnings("ignore")

import inkex


def _get_selected_elements(svg) -> list:
    """Adaptor lintas versi Inkscape 1.3 - 1.5 untuk membaca objek terseleksi."""
    sel = getattr(svg, "selection", None)
    if sel is None:
        return []
    if hasattr(sel, "values"):
        return list(sel.values())
    return list(sel)


class InkTypeFontStudioExtension(inkex.EffectExtension):
    """Ekstensi Inkscape 1.3 - 1.5 untuk Inktype Font Studio v2.3.11."""

    def effect(self):
        orig_stderr = sys.stderr
        stderr_buf = io.StringIO()
        sys.stderr = stderr_buf

        try:
            import gi
            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk

            from inktype_core.context_engine import load_brain_chip
            from inktype_core.session_ipc import (
                is_studio_running,
                launch_detached_studio,
                write_append_payload,
                write_studio_payload,
            )
            from inktype_core.svg_parser import (
                apply_canvas_labels_layer,
                extract_selected_objects,
                inspect_selection_warnings,
                remove_canvas_labels_layer,
            )
            from inktype_core.theme_i18n import I18NManager, set_windows_app_id
            set_windows_app_id()
            from inktype_core.ui_gateway import GatewayWindow

            i18n = I18NManager()
            brain = load_brain_chip()

            selected_elems = _get_selected_elements(self.svg)
            sel_warnings = inspect_selection_warnings(selected_elems)
            raw_objects = extract_selected_objects(selected_elems)

            doc_name = getattr(self.svg, "name", None) or "MyFont"
            base_doc = os.path.splitext(os.path.basename(doc_name))[0]
            default_font_name = base_doc if base_doc and base_doc.lower() != "new document 1" else "MyFont"

            studio_active = is_studio_running()

            gw = GatewayWindow(
                raw_objects=raw_objects,
                brain=brain,
                i18n=i18n,
                default_font_name=default_font_name,
                studio_active=studio_active,
                raw_text_count=sel_warnings.get("raw_text_count", 0),
            )
            gw.show_all()
            Gtk.main()

            final_glyphs = gw.glyphs
            show_labels = gw.show_canvas_labels
            action = gw.exit_action  # 'studio' | 'append' | 'open_project' | 'exported' | 'discard'

            # 1. Kelola layer penanda tipis + Inkscape Guides sebelum Inkscape menutup efek
            if action == "discard" or not show_labels or not final_glyphs:
                if action not in ("append", "open_project"):
                    remove_canvas_labels_layer(self.svg)
            else:
                apply_canvas_labels_layer(self.svg, final_glyphs, add_guides=True)

            # 2. Buka Proyek .inktype, Append Mode, atau luncurkan Detached Subprocess baru
            if action == "open_project" and gw.open_project_path:
                pending_glyphs = list(final_glyphs or [])
                payload_path = write_studio_payload(
                    pending_glyphs,
                    gw.font_name,
                    False,
                    open_project_path=gw.open_project_path,
                )
                launched = launch_detached_studio(payload_path, EXT_DIR)
                if not launched:
                    from inktype_core.ui_studio import StudioWindow
                    studio = StudioWindow(
                        glyphs=pending_glyphs,
                        brain=brain,
                        i18n=i18n,
                        font_name=gw.font_name,
                        show_canvas_labels=False,
                        payload_path=payload_path,
                        open_project_path=gw.open_project_path,
                    )
                    studio.show_all()
                    Gtk.main()
            elif action == "append" and final_glyphs:
                write_append_payload(final_glyphs)
            elif action == "studio" and final_glyphs:
                payload_path = write_studio_payload(final_glyphs, gw.font_name, show_labels)
                launched = launch_detached_studio(payload_path, EXT_DIR)
                if not launched:
                    # Fallback otomatis in-process agar jendela Studio PASTI muncul di semua PC
                    from inktype_core.ui_studio import StudioWindow
                    studio = StudioWindow(
                        glyphs=final_glyphs,
                        brain=brain,
                        i18n=i18n,
                        font_name=gw.font_name,
                        show_canvas_labels=show_labels,
                        payload_path=payload_path,
                    )
                    studio.show_all()
                    Gtk.main()

        except Exception as exc:
            try:
                from inktype_core.session_ipc import log_error
                log_error("inktype_font_studio.effect", exc)
            except Exception:
                pass
            try:
                import gi
                gi.require_version("Gtk", "3.0")
                from gi.repository import Gtk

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
                orig_stderr.write(f"Inktype Error: {exc}\n")
        finally:
            sys.stderr = orig_stderr


if __name__ == "__main__":
    InkTypeFontStudioExtension().run()
