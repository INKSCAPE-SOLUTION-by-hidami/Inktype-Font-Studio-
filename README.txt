================================================================================
INKTYPE FONT STUDIO v2.3.11 (Windows & macOS — Inkscape 1.3.x – 1.5.x)
Open-Source Latin Font Creation Extension
================================================================================

PEMASANGAN (PLUG-AND-PLAY — TANPA PIP/CMD/TERMINAL)
---------------------------------------------------
1. Buka Inkscape -> Preferences -> System -> lihat folder "User extensions":
   - Windows : %APPDATA%\inkscape\extensions
   - macOS   : ~/Library/Application Support/org.inkscape.Inkscape/config/inkscape/extensions
2. Ekstrak seluruh isi ZIP ini ke folder tersebut (pilih Replace / Timpa jika
   memperbarui dari versi lama; file inktype_brain.npz, assets/, & folder vendor/
   tetap aman).
3. Pastikan 3 file ikon tab kustom (tab_glyphs.svg, tab_metrics.svg,
   tab_kerning.svg) sudah diletakkan di dalam folder:
   inktype_core/assets/
4. Restart Inkscape, seleksi vektor huruf di kanvas, lalu buka:
   Extensions -> Typography -> Inktype Font Studio

PEMBARUAN v2.3.11
-----------------
- 3 ikon tab kustom adaptif tema Inkscape (terang & gelap) tanpa angka "1.".
- Tombol Buka Proyek (.inktype) difokuskan di Jendela Gerbang awal.
- Perbaikan ikon Taskbar Windows (64-bit) agar tampil memakai logo Inktype.
- Perbaikan navigasi pasangan Kerning (< / >) & autosave draf darurat.

CATATAN MACOS
-------------
- Undo/Redo & Zoom mendukung tombol Command (⌘+Z, ⌘+Shift+Z, ⌘+Scroll).
- Tombol melayang '+' di Tab 1 otomatis memanggil jendela Inkscape ke depan
  via AppleScript dan menangkap salinan vektor saat kamu menekan ⌘+C / Copy.
- Dialog Simpan/Buka menggunakan panel native macOS (NSOpenPanel/NSSavePanel).
