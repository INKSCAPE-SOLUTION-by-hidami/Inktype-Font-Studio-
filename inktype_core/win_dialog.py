# -*- coding: utf-8 -*-
"""
win_dialog.py — Dialog Save As & Open Asli Windows Explorer untuk InkType v2.3
"""

import os
import sys
from typing import List, Optional, Tuple


def _build_win32_ofn(
    title: str,
    default_filename: str,
    formats: List[Tuple[str, str]],
    initial_dir: Optional[str],
    is_save: bool,
):
    import ctypes
    from ctypes import wintypes

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", wintypes.LPCWSTR),
            ("lpstrCustomFilter", wintypes.LPWSTR),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", wintypes.LPWSTR),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", wintypes.LPWSTR),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", wintypes.LPARAM),
            ("lpfnHook", wintypes.LPVOID),
            ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", wintypes.LPVOID),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    filter_parts = []
    for ext, label in formats:
        filter_parts.append(label)
        filter_parts.append(f"*.{ext}")
    filter_str = "\0".join(filter_parts) + "\0\0"

    init_ext = os.path.splitext(default_filename)[1].lower().lstrip(".")
    filter_index = 1
    for i, (ext, _) in enumerate(formats):
        if ext == init_ext:
            filter_index = i + 1
            break

    buf_len = 4096
    file_buf = ctypes.create_unicode_buffer(default_filename, buf_len)

    user32 = ctypes.windll.user32
    hwnd = user32.GetActiveWindow() or user32.GetForegroundWindow()

    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = hwnd
    ofn.lpstrFilter = filter_str
    ofn.nFilterIndex = filter_index
    ofn.lpstrFile = ctypes.cast(file_buf, wintypes.LPWSTR)
    ofn.nMaxFile = buf_len
    ofn.lpstrInitialDir = initial_dir or os.path.expanduser("~\\Desktop")
    ofn.lpstrTitle = title
    ofn.lpstrDefExt = formats[filter_index - 1][0]
    if is_save:
        ofn.Flags = 0x00080000 | 0x00000002 | 0x00000800 | 0x00000008
    else:
        ofn.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008

    comdlg32 = ctypes.windll.comdlg32
    ok = (
        comdlg32.GetSaveFileNameW(ctypes.byref(ofn))
        if is_save
        else comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
    )
    if not ok:
        return None, None

    chosen_path = file_buf.value.strip()
    if not chosen_path:
        return None, None

    sel_idx = max(1, min(int(ofn.nFilterIndex), len(formats))) - 1
    chosen_ext = formats[sel_idx][0]
    root_path, cur_ext = os.path.splitext(chosen_path)
    cur_ext_clean = cur_ext.lower().lstrip(".")
    valid_exts = {ext for ext, _ in formats}

    if is_save:
        if cur_ext_clean not in valid_exts:
            chosen_path = f"{chosen_path}.{chosen_ext}"
        elif cur_ext_clean != chosen_ext:
            if cur_ext_clean == init_ext and chosen_ext != init_ext:
                chosen_path = f"{root_path}.{chosen_ext}"
            else:
                chosen_ext = cur_ext_clean
    return chosen_path, chosen_ext


def show_save_font_dialog(
    parent_window,
    title: str,
    default_filename: str,
    formats: List[Tuple[str, str]],
    initial_dir: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    if sys.platform.startswith("win"):
        try:
            return _build_win32_ofn(title, default_filename, formats, initial_dir, is_save=True)
        except Exception:
            pass

    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    dlg = Gtk.FileChooserNative.new(title, parent_window, Gtk.FileChooserAction.SAVE, None, None)
    dlg.set_do_overwrite_confirmation(True)
    dlg.set_current_name(default_filename)
    target_dir = initial_dir or os.path.expanduser("~/Desktop")
    if target_dir and os.path.isdir(target_dir):
        dlg.set_current_folder(target_dir)

    filter_to_ext = {}
    for ext, label in formats:
        flt = Gtk.FileFilter()
        flt.set_name(label)
        flt.add_pattern(f"*.{ext}")
        dlg.add_filter(flt)
        filter_to_ext[flt] = ext

    res = dlg.run()
    if res != Gtk.ResponseType.ACCEPT:
        dlg.destroy()
        return None, None

    path = dlg.get_filename()
    active_filter = dlg.get_filter()
    chosen_ext = filter_to_ext.get(active_filter, formats[0][0])
    dlg.destroy()

    if not path:
        return None, None

    root_path, cur_ext = os.path.splitext(path)
    cur_clean = cur_ext.lower().lstrip(".")
    valid_exts = {ext for ext, _ in formats}
    if cur_clean not in valid_exts:
        path = f"{path}.{chosen_ext}"
    else:
        chosen_ext = cur_clean
    return path, chosen_ext


def show_open_file_dialog(
    parent_window,
    title: str,
    formats: List[Tuple[str, str]],
    initial_dir: Optional[str] = None,
) -> Optional[str]:
    if sys.platform.startswith("win"):
        try:
            path, _ext = _build_win32_ofn(title, "", formats, initial_dir, is_save=False)
            return path
        except Exception:
            pass

    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    dlg = Gtk.FileChooserNative.new(title, parent_window, Gtk.FileChooserAction.OPEN, None, None)
    target_dir = initial_dir or os.path.expanduser("~/Desktop")
    if target_dir and os.path.isdir(target_dir):
        dlg.set_current_folder(target_dir)

    for ext, label in formats:
        flt = Gtk.FileFilter()
        flt.set_name(label)
        flt.add_pattern(f"*.{ext}")
        dlg.add_filter(flt)

    res = dlg.run()
    path = dlg.get_filename() if res == Gtk.ResponseType.ACCEPT else None
    dlg.destroy()
    return path
