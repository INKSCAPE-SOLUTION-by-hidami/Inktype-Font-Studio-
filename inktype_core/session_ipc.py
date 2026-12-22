# -*- coding: utf-8 -*-
"""
session_ipc.py — Manajemen Subprocess Mandiri, IPC Append Mode, Session Lock & Logging (v2.3)
---------------------------------------------------------------------------------------------
- Memisahkan proses GTK3 Studio dari siklus blocking Inkscape (Detached Subprocess).
- Mengelola Single-Instance Lock (%TEMP%\inktype_session.lock) & pembersihan file sementara.
- Menyediakan kanal IPC (%TEMP%\inktype_active_session.json) untuk Append Mode.
- Mencatat seluruh error/traceback ke %TEMP%\inktype_studio_error.log.
"""

import datetime
import json
import os
import subprocess
import sys
import tempfile
import traceback
from typing import Any, Dict, List, Optional

TEMP_DIR = tempfile.gettempdir()
LOG_PATH = os.path.join(TEMP_DIR, "inktype_studio_error.log")
LOCK_PATH = os.path.join(TEMP_DIR, "inktype_session.lock")
ACTIVE_SESSION_PATH = os.path.join(TEMP_DIR, "inktype_active_session.json")


def log_error(context: str, exc: Optional[BaseException] = None, extra: str = "") -> None:
    """Mencatat error & traceback secara terpusat ke %TEMP%\inktype_studio_error.log."""
    try:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [f"[{ts}] [{context}]"]
        if extra:
            lines.append(extra)
        if exc is not None:
            lines.append("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        lines.append("-" * 60 + "\n")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n".join(lines))
    except Exception:
        pass


def _is_pid_alive(pid: int) -> bool:
    """Mengecek apakah proses dengan PID tertentu masih berjalan (Windows & POSIX)."""
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            exit_code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            kernel32.CloseHandle(handle)
            return bool(ok and exit_code.value == STILL_ACTIVE)
        except Exception:
            return False
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def is_studio_running() -> bool:
    """Mengembalikan True bila jendela Studio v2.3 sedang aktif berjalan."""
    if not os.path.isfile(LOCK_PATH):
        return False
    try:
        with open(LOCK_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        pid = int(data.get("pid", 0))
        if _is_pid_alive(pid):
            return True
        try:
            os.remove(LOCK_PATH)
        except OSError:
            pass
    except Exception:
        pass
    return False


def acquire_session_lock() -> None:
    """Menulis file lock sesi aktif untuk proses Studio saat ini."""
    try:
        tmp = LOCK_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "started": datetime.datetime.now().isoformat()}, f)
        os.replace(tmp, LOCK_PATH)
    except Exception as exc:
        log_error("acquire_session_lock", exc)


def release_session_lock(payload_path: Optional[str] = None) -> None:
    """Menghapus lock sesi & membersihkan file JSON payload sementara di %TEMP%."""
    for p in (LOCK_PATH, ACTIVE_SESSION_PATH, payload_path):
        if p and os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass


def serialize_glyphs(glyphs: List[Any]) -> List[Dict[str, Any]]:
    """Mengubah daftar DetectedGlyph menjadi list dict JSON-safe sesuai skema v2.3."""
    out = []
    for g in glyphs:
        ser_paths = []
        for sp in g.subpaths:
            ser_paths.append([[cmd, list(coords)] for cmd, coords in sp])
        out.append({
            "uid": g.uid,
            "svg_id": getattr(g, "svg_id", "") or (g.uid.split("_", 2)[-1] if "_" in g.uid else g.uid),
            "char": g.char,
            "alt_index": int(g.alt_index),
            "confidence": float(g.confidence),
            "row_index": int(g.row_index),
            "subpaths": ser_paths,
            "bbox": list(g.bbox),
            "canvas_bbox_ydown": list(g.canvas_bbox_ydown),
            "row_baseline_y": float(g.row_baseline_y),
            "row_cap_height": float(g.row_cap_height),
            "locked": bool(g.locked),
            "top3": [[c, float(p)] for c, p in (g.top3 or [])],
            "v_align": g.v_align,
            "y_offset": float(g.y_offset),
            "is_inserted": bool(getattr(g, "is_inserted", False)),
        })
    return out


def deserialize_glyphs(items: List[Dict[str, Any]]) -> List[Any]:
    """Membangun kembali daftar DetectedGlyph dari payload JSON."""
    from .context_engine import DetectedGlyph
    from .svg_parser import flatten_subpaths_to_polylines

    glyphs = []
    for d in items:
        subpaths = []
        for sp in d.get("subpaths", []):
            subpaths.append([(cmd, tuple(float(v) for v in coords)) for cmd, coords in sp])
        polys = flatten_subpaths_to_polylines(subpaths, steps=8)
        g = DetectedGlyph(
            uid=d["uid"],
            char=d["char"],
            alt_index=int(d.get("alt_index", 0)),
            confidence=float(d.get("confidence", 1.0)),
            row_index=int(d.get("row_index", 0)),
            subpaths=subpaths,
            polylines=polys,
            bbox=tuple(float(v) for v in d["bbox"]),
            canvas_bbox_ydown=tuple(float(v) for v in d["canvas_bbox_ydown"]),
            row_baseline_y=float(d.get("row_baseline_y", 0.0)),
            row_cap_height=float(d.get("row_cap_height", 100.0)),
            locked=bool(d.get("locked", False)),
            top3=[(c, float(p)) for c, p in d.get("top3", [])],
            v_align=d.get("v_align", "auto"),
            y_offset=float(d.get("y_offset", 0.0)),
            svg_id=d.get("svg_id", d["uid"]),
            is_inserted=bool(d.get("is_inserted", False)),
        )
        glyphs.append(g)
    return glyphs


def write_studio_payload(
    glyphs: List[Any],
    font_name: str,
    show_canvas_labels: bool,
    open_project_path: Optional[str] = None,
) -> str:
    """Menyimpan payload awal sesi Studio ke file sementara di %TEMP%."""
    fd, path = tempfile.mkstemp(prefix="inktype_payload_", suffix=".json", dir=TEMP_DIR)
    os.close(fd)
    payload = {
        "schema_version": "2.3",
        "font_name": font_name,
        "show_canvas_labels": bool(show_canvas_labels),
        "glyphs": serialize_glyphs(glyphs),
        "open_project_path": open_project_path or "",
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    return path


def write_append_payload(glyphs: List[Any]) -> bool:
    """Mengirim glif susulan ke Studio yang sedang terbuka via %TEMP%\inktype_active_session.json."""
    try:
        tmp = ACTIVE_SESSION_PATH + ".tmp"
        payload = {
            "action": "append",
            "timestamp": datetime.datetime.now().isoformat(),
            "glyphs": serialize_glyphs(glyphs),
        }
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, ACTIVE_SESSION_PATH)
        return True
    except Exception as exc:
        log_error("write_append_payload", exc)
        return False


def consume_append_payload() -> Optional[List[Any]]:
    """Dibaca secara periodik oleh Studio via GLib.timeout_add untuk menangkap glif Append Mode."""
    if not os.path.isfile(ACTIVE_SESSION_PATH):
        return None
    try:
        with open(ACTIVE_SESSION_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        try:
            os.remove(ACTIVE_SESSION_PATH)
        except OSError:
            pass
        if data.get("action") == "append" and data.get("glyphs"):
            return deserialize_glyphs(data["glyphs"])
    except Exception as exc:
        log_error("consume_append_payload", exc)
    return None


def _resolve_python_exe() -> str:
    """Memilih pythonw.exe di Windows jika tersedia agar bebas jendela konsol."""
    exe = sys.executable
    if sys.platform.startswith("win") and exe:
        base = os.path.basename(exe).lower()
        if base == "python.exe":
            pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
            if os.path.isfile(pyw):
                return pyw
    return exe


def launch_detached_studio(payload_path: str, ext_dir: str) -> bool:
    """
    Meluncurkan ui_studio.py sebagai proses GTK3 mandiri tanpa memblokir Inkscape.
    Mengembalikan True bila proses berhasil hidup, False bila gagal saat startup
    sehingga pemanggil bisa langsung fallback ke mode in-process.
    """
    import time

    py_exe = _resolve_python_exe()
    runner_code = (
        "import os, sys; "
        "ext = sys.argv[1]; "
        "sys.path.insert(0, ext); "
        "vnd = os.path.join(ext, 'inktype_core', 'vendor'); "
        "sys.path.append(vnd) if os.path.isdir(vnd) else None; "
        "from inktype_core.ui_studio import _main_detached; "
        "_main_detached(sys.argv[2])"
    )
    cmd = [py_exe, "-c", runner_code, ext_dir, payload_path]

    env = os.environ.copy()
    py_path = env.get("PYTHONPATH", "")
    vendor_dir = os.path.join(ext_dir, "inktype_core", "vendor")
    extra_paths = [ext_dir]
    if os.path.isdir(vendor_dir):
        extra_paths.append(vendor_dir)
    env["PYTHONPATH"] = os.pathsep.join(extra_paths + ([py_path] if py_path else []))

    # Di macOS (Inkscape.app), pastikan GI_TYPELIB_PATH & GTK path bawaan bundle tetap terbawa
    if sys.platform == "darwin":
        exe_abs = os.path.abspath(sys.executable or "")
        if ".app/Contents/" in exe_abs:
            contents_dir = exe_abs.split(".app/Contents/", 1)[0] + ".app/Contents"
            res_dir = os.path.join(contents_dir, "Resources")
            gi_dir = os.path.join(res_dir, "lib", "girepository-1.0")
            if os.path.isdir(gi_dir) and gi_dir not in env.get("GI_TYPELIB_PATH", ""):
                cur_gi = env.get("GI_TYPELIB_PATH", "")
                env["GI_TYPELIB_PATH"] = os.pathsep.join([gi_dir] + ([cur_gi] if cur_gi else []))
            if os.path.isdir(res_dir) and not env.get("GTK_DATA_PREFIX"):
                env["GTK_DATA_PREFIX"] = res_dir

    log_file = None
    try:
        log_file = open(LOG_PATH, "a", encoding="utf-8")
        kwargs: Dict[str, Any] = {
            "cwd": ext_dir,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": log_file,
        }
        if sys.platform.startswith("win"):
            # close_fds=True WAJIB agar Studio tidak mewarisi pipe stdout SVG milik Inkscape
            # (yang menyebabkan Inkscape membeku / Not Responding selama Studio terbuka).
            CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            kwargs["close_fds"] = True
        else:
            kwargs["start_new_session"] = True
            kwargs["close_fds"] = True

        proc = subprocess.Popen(cmd, **kwargs)
        # Cek cepat 0.45 detik apakah proses langsung crash saat startup
        time.sleep(0.45)
        rc = proc.poll()
        if rc is not None:
            log_error("launch_detached_studio", extra=f"Subprocess exited early with code {rc}")
            return False
        return True
    except Exception as exc:
        log_error("launch_detached_studio", exc)
        return False
    finally:
        if log_file is not None:
            try:
                log_file.close()
            except Exception:
                pass


def focus_inkscape_window() -> bool:
    """Membawa jendela Inkscape ke depan layar (Windows, macOS & Linux)."""
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["osascript", "-e", 'tell application "Inkscape" to activate'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            return proc.returncode == 0
        except Exception as exc:
            log_error("focus_inkscape_window.macos", exc)
            return False

    if not sys.platform.startswith("win"):
        # Linux / POSIX fallback via wmctrl atau xdotool jika terpasang
        for cmd in (["wmctrl", "-a", "Inkscape"], ["xdotool", "search", "--name", "Inkscape", "windowactivate"]):
            try:
                proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
                if proc.returncode == 0:
                    return True
            except Exception:
                continue
        return False

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found_hwnds = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            if "inkscape" in title.lower() and "inktype" not in title.lower():
                found_hwnds.append(hwnd)
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not found_hwnds:
            return False

        hwnd = found_hwnds[0]
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception as exc:
        log_error("focus_inkscape_window", exc)
        return False
