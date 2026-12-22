# -*- coding: utf-8 -*-
"""
theme_i18n.py — Tema Inkscape, Logo Khusus InkType, Ikon Tab Adaptif & Kamus Bahasa v2.3.11
"""

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from typing import Callable, Dict, Tuple

CORE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCALES_DIR = os.path.join(CORE_DIR, "locales")
ASSETS_DIR = os.path.join(CORE_DIR, "assets")

INKSCAPE_LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <path fill="#1f2937" d="M32 4L6 30c-3 3-2 7 2 8l10 3-4 5c-2 2 0 5 3 5h9l-2 5c-1 2 1 4 4 4h8c3 0 6-2 6-5l-1-4 11-3c4-1 5-5 2-8L32 4z"/>
  <path fill="#f8fafc" d="M32 10L18 24l5 2 4-4 5 5 5-5 4 2 5-3L32 10z"/>
</svg>"""


def make_translate_icon_svg(color_hex: str) -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="{color_hex}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
  <path d="M3 5h8"/>
  <path d="M7 3v2"/>
  <path d="M4.5 5c.6 3.6 2.8 6.4 5.8 7.8"/>
  <path d="M9.5 5c-.7 3.4-3 6.2-6 7.8"/>
  <path d="M13.5 20l4-10 4 10"/>
  <path d="M14.8 17h5.4"/>
</svg>"""


def _recolor_monochrome_svg(svg_text: str, color_hex: str) -> str:
    """Mengubah warna hitam/gelap pada ikon SVG monokrom agar adaptif terhadap tema gelap/terang."""
    # Ganti atribut fill/stroke yang hitam atau currentColor (biarkan 'none' tetap 'none')
    def _repl_attr(m):
        attr = m.group(1)
        val = m.group(2).strip()
        if val.lower() in ("none", "transparent"):
            return m.group(0)
        return f'{attr}="{color_hex}"'

    svg_text = re.sub(r'\b(fill|stroke)="([^"]*)"', _repl_attr, svg_text)
    svg_text = re.sub(r"\b(fill|stroke)='([^']*)'", _repl_attr, svg_text)

    # Ganti deklarasi fill/stroke di dalam atribut style="..."
    def _repl_style(m):
        prop = m.group(1)
        val = m.group(2).strip()
        if val.lower() in ("none", "transparent"):
            return m.group(0)
        return f"{prop}:{color_hex}"

    svg_text = re.sub(r"\b(fill|stroke)\s*:\s*([^;\"']+)", _repl_style, svg_text)

    # Pastikan tag <svg> memiliki default fill sesuai warna tema (untuk path tanpa fill eksplisit)
    def _inject_root_fill(m):
        tag = m.group(0)
        if re.search(r'\bfill\s*=', tag):
            return tag
        return tag[:-1] + f' fill="{color_hex}">'

    svg_text = re.sub(r"<svg\b[^>]*>", _inject_root_fill, svg_text, count=1)
    return svg_text


def load_tab_icon_pixbuf(filename: str, is_dark: bool, size: int = 16):
    """Memuat ikon SVG tab dari folder assets/ dan menyesuaikan warnanya dengan tema Inkscape."""
    svg_path = os.path.join(ASSETS_DIR, filename)
    if not os.path.isfile(svg_path):
        return None
    try:
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        with open(svg_path, "r", encoding="utf-8") as f:
            raw_svg = f.read()

        color_hex = "#e5e7eb" if is_dark else "#262626"
        colored_svg = _recolor_monochrome_svg(raw_svg, color_hex)

        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(size, size)
        loader.write(colored_svg.encode("utf-8"))
        loader.close()
        return loader.get_pixbuf()
    except Exception:
        return None


def get_inkscape_config_dir() -> str:
    env_dir = os.environ.get("INKSCAPE_PROFILE_DIR")
    if env_dir and os.path.isdir(env_dir):
        return env_dir
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        return os.path.join(appdata, "inkscape")
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        mac_rels = (
            "Library/Application Support/org.inkscape.Inkscape/config/inkscape",
            ".config/inkscape",
        )
        for rel in mac_rels:
            p = os.path.join(home, rel)
            if os.path.isdir(p):
                return p
        return os.path.join(home, mac_rels[0])
    for rel in (".config/inkscape", "Library/Application Support/org.inkscape.Inkscape/config/inkscape"):
        p = os.path.join(home, rel)
        if os.path.isdir(p):
            return p
    return os.path.join(home, ".config/inkscape")


def read_inkscape_preferences() -> Tuple[bool, str]:
    pref_path = os.path.join(get_inkscape_config_dir(), "preferences.xml")
    is_dark = True
    lang_code = "en"

    if os.path.isfile(pref_path):
        try:
            tree = ET.parse(pref_path)
            root = tree.getroot()
            for grp in root.iter("group"):
                gid = grp.get("id", "")
                if gid == "theme":
                    dark_attr = grp.get("darkTheme", "")
                    gtk_theme = (grp.get("gtkTheme", "") or "").lower()
                    if dark_attr in ("1", "true", "True"):
                        is_dark = True
                    elif dark_attr in ("0", "false", "False"):
                        is_dark = "dark" in gtk_theme
                    elif gtk_theme:
                        is_dark = "dark" in gtk_theme
                elif gid == "ui":
                    ui_lang = (grp.get("language", "") or "").strip().lower()
                    if ui_lang.startswith("id"):
                        lang_code = "id"
                    elif ui_lang:
                        lang_code = "en"
        except Exception:
            pass
    return is_dark, lang_code


def _user_pref_file() -> str:
    cfg = get_inkscape_config_dir()
    os.makedirs(cfg, exist_ok=True)
    return os.path.join(cfg, "inktype_v22_prefs.json")


def load_saved_lang_pref() -> str:
    p = _user_pref_file()
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            val = data.get("lang_mode", "auto")
            if val in ("auto", "id", "en"):
                return val
        except Exception:
            pass
    return "auto"


def save_lang_pref(lang_mode: str) -> None:
    if lang_mode not in ("auto", "id", "en"):
        return
    try:
        with open(_user_pref_file(), "w", encoding="utf-8") as f:
            json.dump({"lang_mode": lang_mode}, f, indent=2)
    except Exception:
        pass


class I18NManager:
    def __init__(self):
        self.is_dark, self.inkscape_lang = read_inkscape_preferences()
        self.lang_mode = load_saved_lang_pref()
        self._dicts: Dict[str, Dict[str, str]] = {}
        for code in ("en", "id"):
            fp = os.path.join(LOCALES_DIR, f"{code}.json")
            if os.path.isfile(fp):
                with open(fp, "r", encoding="utf-8") as f:
                    self._dicts[code] = json.load(f)
            else:
                self._dicts[code] = {}
        self._listeners: list = []

    @property
    def active_lang(self) -> str:
        if self.lang_mode in ("id", "en"):
            return self.lang_mode
        return self.inkscape_lang if self.inkscape_lang in self._dicts else "en"

    def set_lang_mode(self, mode: str) -> None:
        if mode not in ("auto", "id", "en"):
            return
        self.lang_mode = mode
        save_lang_pref(mode)
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    def subscribe(self, cb: Callable[[], None]) -> None:
        if cb not in self._listeners:
            self._listeners.append(cb)

    def unsubscribe(self, cb: Callable[[], None]) -> None:
        if cb in self._listeners:
            self._listeners.remove(cb)

    def t(self, key: str, **kwargs) -> str:
        d = self._dicts.get(self.active_lang, {})
        val = d.get(key, self._dicts.get("en", {}).get(key, key))
        if kwargs:
            try:
                return val.format(**kwargs)
            except Exception:
                return val
        return val


def build_gtk_css(is_dark: bool) -> bytes:
    if is_dark:
        bg = "#2e2e2e"
        bg_card = "#383838"
        bg_input = "#242424"
        border = "#4a4a4a"
        fg = "#ececec"
        fg_muted = "#a3a3a3"
        accent = "#3584e4"
        accent_hover = "#4a96f0"
        warn_bg = "#4a3b18"
        warn_border = "#d97706"
        ok_fg = "#4ade80"
        chip_bg = "#252525"
    else:
        bg = "#f2f2f2"
        bg_card = "#ffffff"
        bg_input = "#ffffff"
        border = "#d0d0d0"
        fg = "#202020"
        fg_muted = "#5e5e5e"
        accent = "#2563eb"
        accent_hover = "#1d4ed8"
        warn_bg = "#fef3c7"
        warn_border = "#d97706"
        ok_fg = "#15803d"
        chip_bg = "#e5e7eb"

    css = f"""
    window, dialog {{
        background-color: {bg};
        color: {fg};
    }}
    .inktype-header {{
        background-color: {bg_card};
        border-bottom: 1px solid {border};
        padding: 8px 12px;
    }}
    .inktype-title {{
        font-weight: 700;
        font-size: 13.5px;
        color: {fg};
    }}
    .inktype-section {{
        background-color: {bg_card};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 10px 12px;
    }}
    .inktype-section-title {{
        font-weight: 700;
        font-size: 11px;
        letter-spacing: 0.4px;
        color: {fg_muted};
    }}
    .inktype-muted {{
        color: {fg_muted};
        font-size: 11.5px;
    }}
    .inktype-ok {{
        color: {ok_fg};
        font-weight: 700;
    }}
    .inktype-warn-text {{
        color: {warn_border};
        font-weight: 600;
        font-size: 11.5px;
    }}
    .inktype-primary {{
        background-color: {accent};
        background-image: none;
        color: #ffffff;
        font-weight: 700;
        border: 1px solid {accent};
        border-radius: 5px;
        padding: 6px 14px;
    }}
    .inktype-primary:hover {{
        background-color: {accent_hover};
    }}
    .inktype-secondary {{
        background-color: {bg_card};
        background-image: none;
        color: {fg};
        border: 1px solid {border};
        border-radius: 5px;
        padding: 6px 12px;
    }}
    .inktype-translate-btn {{
        min-width: 24px;
        min-height: 24px;
        padding: 2px;
        border: none;
        background: transparent;
        background-image: none;
        box-shadow: none;
        border-radius: 4px;
    }}
    .inktype-undo-btn {{
        min-height: 24px;
        padding: 2px 9px;
        font-size: 11.5px;
        font-weight: 600;
        border: 1px solid {border};
        border-radius: 4px;
        background-color: {bg};
        background-image: none;
        color: {fg};
    }}
    .inktype-undo-btn:hover {{
        background-color: {chip_bg};
    }}
    .inktype-zoom-btn {{
        min-width: 26px;
        min-height: 24px;
        padding: 2px 7px;
        font-size: 11px;
        font-weight: 700;
        border: 1px solid {border};
        border-radius: 4px;
        background-color: {bg};
        background-image: none;
        color: {fg};
    }}
    .inktype-zoom-btn:hover {{
        background-color: {chip_bg};
    }}
    .inktype-undo-btn:disabled {{
        opacity: 0.42;
    }}
    .inktype-translate-btn:hover {{
        background-color: {chip_bg};
    }}
    .inktype-card {{
        background-color: {bg_card};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 5px;
    }}
    .inktype-card-warn {{
        background-color: {warn_bg};
        border: 1.5px solid {warn_border};
        border-radius: 6px;
        padding: 5px;
    }}
    .inktype-card-selected {{
        background-color: {bg_card};
        border: 2px solid {accent};
        border-radius: 6px;
        padding: 4px;
    }}
    .inktype-badge-alt {{
        background-color: {accent};
        color: #ffffff;
        border-radius: 3px;
        padding: 1px 4px;
        font-size: 9.5px;
        font-weight: 700;
    }}
    .inktype-badge-lock {{
        color: {ok_fg};
        font-size: 10px;
        font-weight: 700;
    }}
    .inktype-badge-warn {{
        color: {warn_border};
        font-size: 10px;
        font-weight: 700;
    }}
    .inktype-del-btn {{
        min-width: 18px;
        min-height: 18px;
        padding: 0px 4px;
        border: none;
        background: transparent;
        color: {fg_muted};
        font-weight: 700;
    }}
    .inktype-del-btn:hover {{
        color: #ef4444;
    }}
    .inktype-style-pill {{
        background-color: {chip_bg};
        border: 1px solid {border};
        border-radius: 999px;
        padding: 3px 10px;
        font-size: 11.5px;
        font-weight: 700;
        color: {fg};
    }}
    .inktype-fab {{
        background-color: {accent};
        background-image: none;
        color: #ffffff;
        font-size: 18px;
        font-weight: 700;
        min-width: 38px;
        min-height: 38px;
        padding: 0px;
        border: 1px solid {accent};
        border-radius: 999px;
        box-shadow: 0 3px 8px rgba(0, 0, 0, 0.35);
    }}
    .inktype-fab:hover {{
        background-color: {accent_hover};
    }}
    entry {{
        background-color: {bg_input};
        color: {fg};
        border: 1px solid {border};
        border-radius: 4px;
    }}
    """
    return css.encode("utf-8")


_WIN_APP_ID_SET = False


def set_windows_app_id(app_id: str = "org.inktype.fontstudio") -> None:
    """Memisahkan proses dari python.exe agar Windows Taskbar menampilkan ikon Inktype."""
    global _WIN_APP_ID_SET
    if _WIN_APP_ID_SET or not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import wintypes

        shell32 = ctypes.windll.shell32
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
        _WIN_APP_ID_SET = True
    except Exception:
        pass


def _find_process_hwnds(target_title: str = "") -> list:
    """Mencari seluruh HWND top-level milik proses Python ini secara aman (64-bit Windows)."""
    if not sys.platform.startswith("win"):
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        cur_pid = os.getpid()
        found_exact = []
        found_any = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        def _cb(hwnd, _lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == cur_pid and user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                title = ""
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value
                if target_title and title == target_title:
                    found_exact.append(int(hwnd))
                else:
                    found_any.append(int(hwnd))
            return True

        cb_func = WNDENUMPROC(_cb)
        user32.EnumWindows(cb_func, 0)
        return found_exact if found_exact else found_any
    except Exception:
        return []


def _apply_win32_taskbar_icon(window) -> None:
    """Mengirim WM_SETICON & SetClassLongPtrW (64-bit safe) agar ikon Taskbar Windows berubah."""
    if not sys.platform.startswith("win"):
        return
    ico_path = os.path.join(ASSETS_DIR, "inktype_logo.ico")
    if not os.path.isfile(ico_path):
        return
    try:
        import ctypes
        from ctypes import wintypes

        title = window.get_title() or ""
        hwnds = _find_process_hwnds(title)
        if not hwnds:
            user32 = ctypes.windll.user32
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            hw = user32.FindWindowW(None, title) if title else 0
            if hw:
                hwnds = [int(hw)]
        if not hwnds:
            return

        user32 = ctypes.windll.user32
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        LR_DEFAULTSIZE = 0x0040
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        GCLP_HICON = -14
        GCLP_HICONSM = -34

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE

        user32.SendMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        hicon_big = user32.LoadImageW(None, ico_path, IMAGE_ICON, 48, 48, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        hicon_small = user32.LoadImageW(None, ico_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)

        # Simpan referensi agar handle tidak di-GC
        window._win32_hicons = (hicon_big, hicon_small)

        set_cls = getattr(user32, "SetClassLongPtrW", None) or getattr(user32, "SetClassLongW", None)
        if set_cls is not None:
            set_cls.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
            set_cls.restype = ctypes.c_void_p

        for hwnd in hwnds:
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
                if set_cls is not None:
                    set_cls(hwnd, GCLP_HICON, hicon_big)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
                if set_cls is not None:
                    set_cls(hwnd, GCLP_HICONSM, hicon_small)
    except Exception:
        pass


def apply_inkscape_theme_and_icon(window, is_dark: bool) -> None:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    set_windows_app_id()

    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.set_property("gtk-application-prefer-dark-theme", bool(is_dark))

    provider = Gtk.CssProvider()
    provider.load_from_data(build_gtk_css(is_dark))
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    # Multi-resolution icon list (16..128px) untuk titlebar & taskbar HiDPI
    icon_list = []
    for sz in (16, 24, 32, 48, 64, 128):
        pb = load_inkscape_logo_pixbuf(size=sz)
        if pb is not None:
            icon_list.append(pb)
    if icon_list:
        Gtk.Window.set_default_icon_list(icon_list)
        window.set_icon_list(icon_list)

    if sys.platform.startswith("win"):
        def _delayed_apply(w):
            _apply_win32_taskbar_icon(w)
            GLib.timeout_add(150, lambda: (_apply_win32_taskbar_icon(w), False)[1])
            return False

        window.connect("realize", lambda w: GLib.idle_add(_delayed_apply, w))
        window.connect("map-event", lambda w, _e: (_apply_win32_taskbar_icon(w), False)[1])


def load_inkscape_logo_pixbuf(size: int = 24):
    """Prioritas #1: assets/inktype_logo.png (100% stabil di Inkscape 1.3 - 1.5)."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    custom_png = os.path.join(ASSETS_DIR, "inktype_logo.png")
    if os.path.isfile(custom_png):
        try:
            return GdkPixbuf.Pixbuf.new_from_file_at_scale(custom_png, size, size, True)
        except Exception:
            pass

    candidates = []
    if sys.platform.startswith("win"):
        exe_dir = os.path.dirname(sys.executable)
        base_dirs = [
            os.path.dirname(exe_dir),
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Inkscape"),
            os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Inkscape"),
        ]
        for bd in base_dirs:
            candidates.append(os.path.join(bd, "share", "icons", "hicolor", "48x48", "apps", "org.inkscape.Inkscape.png"))
            candidates.append(os.path.join(bd, "share", "icons", "hicolor", "scalable", "apps", "org.inkscape.Inkscape.svg"))
    elif sys.platform == "darwin":
        candidates.extend([
            "/Applications/Inkscape.app/Contents/Resources/share/icons/hicolor/48x48/apps/org.inkscape.Inkscape.png",
            "/Applications/Inkscape.app/Contents/Resources/share/icons/hicolor/scalable/apps/org.inkscape.Inkscape.svg",
            os.path.expanduser("~/Applications/Inkscape.app/Contents/Resources/share/icons/hicolor/48x48/apps/org.inkscape.Inkscape.png"),
        ])
    else:
        candidates.extend([
            "/usr/share/icons/hicolor/scalable/apps/org.inkscape.Inkscape.svg",
            "/usr/share/inkscape/branding/inkscape.svg",
        ])

    for path in candidates:
        if path and os.path.isfile(path):
            try:
                return GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
            except Exception:
                continue

    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(size, size)
        loader.write(INKSCAPE_LOGO_SVG.encode("utf-8"))
        loader.close()
        return loader.get_pixbuf()
    except Exception:
        return None


def build_translate_button(i18n: I18NManager):
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GdkPixbuf, Gtk

    btn = Gtk.MenuButton()
    btn.set_relief(Gtk.ReliefStyle.NONE)
    btn.get_style_context().add_class("inktype-translate-btn")
    btn.set_tooltip_text(i18n.t("lang_tooltip"))

    color_hex = "#e5e7eb" if i18n.is_dark else "#262626"
    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(18, 18)
        loader.write(make_translate_icon_svg(color_hex).encode("utf-8"))
        loader.close()
        img = Gtk.Image.new_from_pixbuf(loader.get_pixbuf())
        btn.add(img)
    except Exception:
        btn.set_label("A/文")

    popover = Gtk.Popover.new(btn)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.set_border_width(6)

    radio_auto = Gtk.RadioButton.new_with_label(None, i18n.t("lang_auto"))
    radio_id = Gtk.RadioButton.new_with_label_from_widget(radio_auto, i18n.t("lang_id"))
    radio_en = Gtk.RadioButton.new_with_label_from_widget(radio_auto, i18n.t("lang_en"))

    mode_map = {"auto": radio_auto, "id": radio_id, "en": radio_en}
    mode_map.get(i18n.lang_mode, radio_auto).set_active(True)

    def _on_toggled(rb, mode_val):
        if rb.get_active() and i18n.lang_mode != mode_val:
            i18n.set_lang_mode(mode_val)
            popover.popdown()

    radio_auto.connect("toggled", _on_toggled, "auto")
    radio_id.connect("toggled", _on_toggled, "id")
    radio_en.connect("toggled", _on_toggled, "en")

    for r in (radio_auto, radio_id, radio_en):
        box.pack_start(r, False, False, 2)

    box.show_all()
    popover.add(box)
    btn.set_popover(popover)

    def _refresh_labels():
        btn.set_tooltip_text(i18n.t("lang_tooltip"))
        radio_auto.set_label(i18n.t("lang_auto"))
        radio_id.set_label(i18n.t("lang_id"))
        radio_en.set_label(i18n.t("lang_en"))

    i18n.subscribe(_refresh_labels)
    btn._refresh_cb = _refresh_labels
    return btn
