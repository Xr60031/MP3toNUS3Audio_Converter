"""
NUS3Audio Converter — MP3 → NUS3Audio for Super Smash Bros. Ultimate
======================================================================
Converts MP3 audio files into the .nus3audio container format used by
Super Smash Bros. Ultimate for custom music mods.

Conversion pipeline (pure subprocess — no Python audio libraries needed):
    1. MP3 → WAV    ffmpeg.exe -i input.mp3 -ar 48000 -ac 2 -sample_fmt s16 output.wav
    2. WAV → IDSP   VGAudioCli.exe -c -i output.wav -o output.idsp -l 0-{samples}
    3. IDSP → NUS3  nus3audio.exe (workflow A or B depending on version)

External tools (must be in the same folder as this script):
    • ffmpeg.exe       — MP3 → WAV conversion
    • VGAudioCli.exe  — WAV → IDSP (DSP-ADPCM with loop cue points)
    • nus3audio.exe   — IDSP → .nus3audio container

No third-party Python packages required.
"""

import os
import sys
import struct
import subprocess
import tempfile
import threading
import platform
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path

# Optional CustomTkinter for extra UI polish
try:
    import customtkinter as ctk
    CTK_AVAILABLE = True
except ImportError:
    CTK_AVAILABLE = False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  CONSTANTS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# Resolve once at import time so every path lookup is relative to the script.
SCRIPT_DIR = Path(__file__).parent.resolve()

PALETTE = {
    "bg_dark":  "#0f0f14",
    "bg_panel": "#16161e",
    "bg_card":  "#1e1e2a",
    "accent":   "#e8403a",
    "accent2":  "#ff6b35",
    "text":     "#e8e8f0",
    "text_dim": "#8888aa",
    "border":   "#2e2e42",
    "success":  "#4caf82",
    "warning":  "#f0a030",
    "error":    "#e83a3a",
}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  TOOL DISCOVERY
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _find(name):
    """
    Return the absolute path to an executable.
    Checks the script folder first (bundled tools), then the system PATH.
    Raises FileNotFoundError with a helpful message if not found.
    """
    import shutil
    for candidate in [name, name + ".exe"]:
        p = SCRIPT_DIR / candidate
        if p.exists():
            return str(p)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(
        f"'{name}' not found.\n"
        f"Place {name}.exe next to this script:\n{SCRIPT_DIR}"
    )


def _run(cmd, step_name):
    """
    Run a subprocess, merge stderr into stdout, and raise RuntimeError
    with the full output if the process exits non-zero.
    Returns the output string on success.
    """
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    output = result.stdout or ""
    if result.returncode != 0:
        raise RuntimeError(
            f"{step_name} failed (exit {result.returncode}).\n\n"
            f"Command:\n  {' '.join(str(c) for c in cmd)}\n\n"
            f"Output:\n{output[-2000:]}"
        )
    return output


def _tool_ok(name):
    try:
        _find(name)
        return True
    except FileNotFoundError:
        return False


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  WAV SAMPLE-COUNT READER
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _wav_sample_count(wav_path):
    """
    Scan a RIFF/WAVE file for the 'data' chunk and return the sample frame count.
    Handles WAVs that have extra chunks (fact, LIST, etc.) before the data chunk,
    which ffmpeg commonly produces.
    """
    with open(wav_path, "rb") as f:
        header = f.read(12)
        if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            raise RuntimeError(f"Not a valid RIFF/WAVE file: {wav_path}")

        channels = bits = 0
        while True:
            chunk_hdr = f.read(8)
            if len(chunk_hdr) < 8:
                break
            tag  = chunk_hdr[:4]
            size = struct.unpack("<I", chunk_hdr[4:])[0]

            if tag == b"fmt ":
                fmt_data = f.read(size)
                channels = struct.unpack_from("<H", fmt_data, 2)[0]
                bits     = struct.unpack_from("<H", fmt_data, 14)[0]
            elif tag == b"data":
                bytes_per_frame = (bits // 8) * channels
                if bytes_per_frame == 0:
                    raise RuntimeError("WAV fmt chunk missing or corrupt.")
                return size // bytes_per_frame
            else:
                # Skip unknown chunk; RIFF sizes are always padded to even
                f.seek(size + (size & 1), 1)

    raise RuntimeError(f"No 'data' chunk found in: {wav_path}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 1 — MP3 → WAV  (ffmpeg)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def step_mp3_to_wav(mp3_path, wav_path, progress_cb=None):
    """
    Runs exactly:
    ffmpeg.exe -y -i <mp3> -ar 48000 -ac 2 -sample_fmt s16 <wav>
    """
    if progress_cb:
        progress_cb(0.05, "Step 1/3  —  MP3 → WAV  (ffmpeg)…")

    cmd = [
        _find("ffmpeg"),
        "-y",
        "-i",          mp3_path,
        "-ar",         "48000",
        "-ac",         "2",
        "-sample_fmt", "s16",
        wav_path,
    ]
    _run(cmd, "ffmpeg MP3→WAV")

    if progress_cb:
        progress_cb(0.33, "Step 1/3  —  WAV ready ✓")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 2 — WAV → IDSP  (VGAudioCli)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def step_wav_to_idsp(wav_path, idsp_path, loop_start, loop_end, progress_cb=None):
    """
    Runs exactly:
    VGAudioCli.exe -c -i <wav> -o <idsp> -l <loop_start>-<loop_end>

    If loop_end == 0 the sample count is read directly from the WAV header.
    """
    if progress_cb:
        progress_cb(0.36, "Step 2/3  —  Reading sample count…")

    if loop_end <= 0:
        loop_end = _wav_sample_count(wav_path)

    if progress_cb:
        progress_cb(0.40, f"Step 2/3  —  WAV → IDSP  (loop {loop_start}–{loop_end})…")

    cmd = [
        _find("VGAudioCli"),
        "-c",
        "-i", wav_path,
        "-o", idsp_path,
        "-l", f"{loop_start}-{loop_end}",
    ]
    _run(cmd, "VGAudioCli WAV→IDSP")

    if progress_cb:
        progress_cb(0.66, "Step 2/3  —  IDSP ready ✓")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  STEP 3 — IDSP → NUS3AUDIO  (nus3audio.exe)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def build_nus3audio(idsp_path: str, nus3_path: str, tone_name: str,
                    template_path: str = None) -> None:
    """
    Builds a complete .nus3audio file from an IDSP.

    If template_path is provided, the template's chunk structure is preserved
    and only the PACK (audio data), ADOF (audio offset/size), TNNM (tone name)
    and TNID/NMOF entries are replaced. This is the recommended path because
    original game files carry extra metadata that the game may require.

    If no template is given, a minimal but valid container is built from scratch.
    """
    import struct

    idsp_data  = Path(idsp_path).read_bytes()
    idsp_size  = len(idsp_data)
    tone_bytes = tone_name.encode("utf-8") + b"\x00"

    def c(tag: bytes, data: bytes) -> bytes:
        return tag + struct.pack("<I", len(data)) + data

    # ── Template-based path ──────────────────────────────────────────────────
    if template_path and Path(template_path).exists():
        raw = Path(template_path).read_bytes()
        if raw[:4] != b"NUS3":
            raise RuntimeError(
                f"Template file is not a valid NUS3AUDIO (missing 'NUS3' header):\n{template_path}"
            )

        # Parse chunks from the template body (after the 8-byte NUS3 header)
        chunks = {}          # tag -> (offset_of_data, size)
        chunk_order = []     # preserve original order
        pos = 8
        while pos + 8 <= len(raw):
            tag_bytes = raw[pos:pos+4]
            tag = tag_bytes.decode("latin-1")
            # 8-byte tags (AUDIINDX)
            if tag_bytes == b"AUDI":
                tag = raw[pos:pos+8].decode("latin-1")
                size = struct.unpack_from("<I", raw, pos + 8)[0]
                data_start = pos + 12
                chunks[tag] = (data_start, size)
                chunk_order.append(tag)
                pos = data_start + size
            else:
                size = struct.unpack_from("<I", raw, pos + 4)[0]
                data_start = pos + 8
                chunks[tag] = (data_start, size)
                chunk_order.append(tag)
                pos = data_start + size

        def get_chunk_data(tag):
            if tag not in chunks:
                return None
            start, size = chunks[tag]
            return raw[start:start + size]

        # Rebuild chunks, replacing audio-specific ones
        new_chunks = []
        for tag in chunk_order:
            if tag == "AUDIINDX":
                # Keep count = 1 (single track)
                new_chunks.append((b"AUDIINDX", struct.pack("<I", 1)))
            elif tag == "TNID":
                # Single tone ID = 0
                new_chunks.append((b"TNID", struct.pack("<I", 0)))
            elif tag == "NMOF":
                # Single name offset = 0
                new_chunks.append((b"NMOF", struct.pack("<I", 0)))
            elif tag == "TNNM":
                new_chunks.append((b"TNNM", tone_bytes))
            elif tag == "ADOF":
                # Placeholder; recalculated below
                new_chunks.append((b"ADOF", None))
            elif tag == "PACK":
                new_chunks.append((b"PACK", idsp_data))
            else:
                # Preserve any other chunks (JUNK, extra metadata, etc.)
                start, size = chunks[tag]
                new_chunks.append((tag.encode("latin-1"), raw[start:start + size]))

        # If template had no PACK chunk, append one
        if not any(t == b"PACK" for t, _ in new_chunks):
            new_chunks.append((b"PACK", idsp_data))
        # If template had no ADOF chunk, insert before PACK
        if not any(t == b"ADOF" for t, _ in new_chunks):
            pack_idx = next(i for i, (t, _) in enumerate(new_chunks) if t == b"PACK")
            new_chunks.insert(pack_idx, (b"ADOF", None))

        # Calculate PACK data offset (absolute, from file start)
        body_offset = 8   # NUS3 header is 8 bytes
        running = body_offset
        for tag, data in new_chunks:
            tag_len = len(tag)
            # AUDIINDX has an 8-byte tag; others 4-byte
            header_len = 12 if tag == b"AUDIINDX" else 8
            chunk_size = len(data) if data is not None else 8  # ADOF placeholder
            if tag == b"PACK":
                pack_data_offset = running + header_len
                break
            running += header_len + chunk_size

        # Now fill in ADOF with correct offset and size
        adof_data = struct.pack("<II", pack_data_offset, idsp_size)
        new_chunks = [
            (t, adof_data if t == b"ADOF" else d)
            for t, d in new_chunks
        ]

        # Serialise body
        body = b""
        for tag, data in new_chunks:
            if tag == b"AUDIINDX":
                body += tag + struct.pack("<I", len(data)) + data
            else:
                body += tag + struct.pack("<I", len(data)) + data

        header = b"NUS3" + struct.pack("<I", len(body))
        Path(nus3_path).write_bytes(header + body)
        return

    # ── From-scratch path (no template) ─────────────────────────────────────
    audiindx = c(b"AUDIINDX", struct.pack("<I", 1))
    tnid     = c(b"TNID",     struct.pack("<I", 0))
    nmof     = c(b"NMOF",     struct.pack("<I", 0))
    tnnm     = c(b"TNNM",     tone_bytes)
    junk     = c(b"JUNK",     b"\x00" * 8)

    adof_size = 8
    pack_data_offset = (8
                        + len(audiindx)
                        + len(tnid)
                        + len(nmof)
                        + 4 + 4 + adof_size   # ADOF chunk
                        + len(tnnm)
                        + len(junk)
                        + 8)                  # PACK tag+size header

    adof = c(b"ADOF", struct.pack("<II", pack_data_offset, idsp_size))
    pack = c(b"PACK", idsp_data)

    body   = audiindx + tnid + nmof + adof + tnnm + junk + pack
    header = b"NUS3" + struct.pack("<I", len(body))
    Path(nus3_path).write_bytes(header + body)


def step_idsp_to_nus3audio(idsp_path, nus3_path, tone_name, progress_cb=None,
                           template_path=None):
    """
    Packages the IDSP into a .nus3audio container using pure Python.
    No nus3audio.exe required.

    If template_path is provided, the template's chunk structure is used as the
    base instead of building from scratch — recommended for maximum compatibility.
    """
    if progress_cb:
        mode = "from template" if template_path and Path(template_path).exists() else "from scratch"
        progress_cb(0.70, f"Step 3/3  \u2014  Building .nus3audio ({mode})\u2026")

    if Path(nus3_path).exists():
        Path(nus3_path).unlink()

    build_nus3audio(idsp_path, nus3_path, tone_name, template_path=template_path)

    if not Path(nus3_path).exists():
        raise RuntimeError(
            "Failed to create the .nus3audio file.\n"
            f"Expected: {nus3_path}"
        )

    if progress_cb:
        progress_cb(0.95, "Step 3/3  \u2014  .nus3audio ready \u2713")


def run_conversion(mp3_path, output_dir, tone_name, loop_start=0, loop_end=0,
                   progress_cb=None, template_path=None):
    """
    Full pipeline:  MP3 → WAV → IDSP → .nus3audio

    Intermediate files live in a temp directory that is deleted automatically.
    If template_path points to a valid .nus3audio, its chunk structure is used
    as the base for the output (recommended for Smash Ultimate compatibility).
    Returns the absolute path to the finished .nus3audio file.
    """
    mp3_path  = str(Path(mp3_path).resolve())
    safe_name = tone_name.strip() or Path(mp3_path).stem
    nus3_path = str(Path(output_dir) / f"{safe_name}.nus3audio")

    with tempfile.TemporaryDirectory(prefix="nus3_") as tmp:
        wav_path  = os.path.join(tmp, "audio.wav")
        idsp_path = os.path.join(tmp, "audio.idsp")

        step_mp3_to_wav(mp3_path, wav_path, progress_cb)
        step_wav_to_idsp(wav_path, idsp_path, loop_start, loop_end, progress_cb)
        step_idsp_to_nus3audio(idsp_path, nus3_path, safe_name, progress_cb,
                               template_path=template_path)

    if progress_cb:
        progress_cb(1.0, f"Done!  →  {Path(nus3_path).name}")

    return nus3_path


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  GUI
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class ConverterApp:

    def __init__(self):
        self._setup_theme()
        self._build_window()
        self._build_ui()

    def _setup_theme(self):
        if CTK_AVAILABLE:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("dark-blue")
            self.root = ctk.CTk()
        else:
            self.root = tk.Tk()

    def _build_window(self):
        self.root.title("NUS3Audio Converter  ·  Smash Ultimate Modding")
        self.root.geometry("680x820")
        self.root.resizable(False, False)
        if not CTK_AVAILABLE:
            self.root.configure(bg=PALETTE["bg_dark"])

    def _build_ui(self):
        P   = PALETTE
        root = self.root
        if not CTK_AVAILABLE:
            root.configure(bg=P["bg_dark"])

        # Header ─────────────────────────────────────────────────────────────
        header = tk.Frame(root, bg=P["bg_dark"])
        header.pack(fill="x")
        tk.Label(header, text="NUS3AUDIO",
            font=("Courier New", 28, "bold"),
            fg=P["accent"], bg=P["bg_dark"],
            ).pack(side="left", padx=24, pady=(20, 4))
        tk.Label(header, text="Converter  ·  Smash Ultimate",
            font=("Courier New", 11),
            fg=P["text_dim"], bg=P["bg_dark"],
            ).pack(side="left", pady=(28, 4))
        tk.Frame(root, bg=P["accent"], height=2).pack(fill="x", padx=24)

        # Main card ───────────────────────────────────────────────────────────
        card = tk.Frame(root, bg=P["bg_panel"],
                        highlightbackground=P["border"], highlightthickness=1)
        card.pack(fill="both", padx=24, pady=18, ipady=10)
        pad = {"padx": 20, "pady": 6}

        # ① Source file ───────────────────────────────────────────────────────
        self._section_label(card, "① SOURCE FILE", P)
        self._mp3_path = tk.StringVar()
        file_row = tk.Frame(card, bg=P["bg_panel"])
        file_row.pack(fill="x", **pad)
        self._entry_file = tk.Entry(
            file_row, textvariable=self._mp3_path,
            bg=P["bg_card"], fg=P["text"], insertbackground=P["text"],
            relief="flat", font=("Consolas", 10), width=48)
        self._entry_file.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        self._entry_file.drop_target_register = lambda *a: None
        tk.Button(file_row, text="Browse…", command=self._browse_mp3,
            bg=P["accent"], fg="white", relief="flat",
            activebackground=P["accent2"], activeforeground="white",
            font=("Consolas", 10), padx=12, pady=6).pack(side="left")
        tk.Label(card, text="  Drag & drop your .mp3 here, or click Browse.",
                font=("Consolas", 9), fg=P["text_dim"], bg=P["bg_panel"],
                ).pack(anchor="w", padx=20)
        self._bind_drag_drop(self._entry_file)
        self._separator(card, P)

        # ② Template file ─────────────────────────────────────────────────────
        self._section_label(card, "② TEMPLATE  (recommended — use an original game .nus3audio)", P)
        self._template_path = tk.StringVar()
        tmpl_row = tk.Frame(card, bg=P["bg_panel"])
        tmpl_row.pack(fill="x", **pad)
        tk.Entry(tmpl_row, textvariable=self._template_path,
            bg=P["bg_card"], fg=P["text"], insertbackground=P["text"],
            relief="flat", font=("Consolas", 10), width=48,
            ).pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        tk.Button(tmpl_row, text="Browse…", command=self._browse_template,
            bg=P["bg_card"], fg=P["text_dim"], relief="flat",
            activebackground=P["border"], activeforeground=P["text"],
            font=("Consolas", 10), padx=12, pady=6).pack(side="left")
        tk.Label(card,
            text="  Use a .nus3audio from the game as base. Preserves chunk structure\n"
                 "  for maximum compatibility with Sma5hMusic. Leave blank to build from scratch.",
            font=("Consolas", 9), fg=P["text_dim"], bg=P["bg_panel"],
            justify="left").pack(anchor="w", padx=20)
        self._separator(card, P)

        # ③ Tone name ─────────────────────────────────────────────────────────
        self._section_label(card, "③ TONE NAME  (internal Smash ID)", P)
        self._tone_name = tk.StringVar(value="")
        tk.Entry(card, textvariable=self._tone_name,
            bg=P["bg_card"], fg=P["text"], insertbackground=P["text"],
            relief="flat", font=("Consolas", 11), width=40,
            ).pack(anchor="w", padx=20, pady=6, ipady=6)
        tk.Label(card, text="  Use snake_case, e.g.  bgm_main_menu  (no spaces, ASCII only)",
            font=("Consolas", 9), fg=P["text_dim"], bg=P["bg_panel"],
            ).pack(anchor="w", padx=20)
        self._mp3_path.trace_add("write", self._auto_fill_tone_name)
        self._separator(card, P)

        # ④ Loop points ───────────────────────────────────────────────────────
        self._section_label(card, "④ LOOP POINTS  (optional — auto by default)", P)
        tk.Label(card,
            text="  Cue points are embedded automatically (loop_start=0, loop_end=total).\n"
                "  Enable custom loop to set an intro before the loop begins.",
            font=("Consolas", 9), fg=P["text_dim"], bg=P["bg_panel"],
            justify="left").pack(anchor="w", padx=20, pady=(4, 2))
        self._custom_loop = tk.BooleanVar(value=False)
        tk.Checkbutton(card, text=" Custom loop start (advanced)",
            variable=self._custom_loop,
            command=self._toggle_custom_loop,
            font=("Consolas", 10), fg=P["text"], bg=P["bg_panel"],
            selectcolor=P["bg_card"],
            activebackground=P["bg_panel"], activeforeground=P["accent"],
            relief="flat").pack(anchor="w", padx=20, pady=(2, 0))
        loop_fields = tk.Frame(card, bg=P["bg_panel"])
        loop_fields.pack(fill="x", padx=20, pady=4)
        self._loop_start = tk.StringVar(value="0")
        self._loop_end   = tk.StringVar(value="0")
        for label_text, var, tip in [
            ("Loop start sample:", self._loop_start, "(0 = from the very beginning)"),
            ("Loop end sample:",   self._loop_end,   "(0 = auto, full track length)"),
        ]:
            col = tk.Frame(loop_fields, bg=P["bg_panel"])
            col.pack(side="left", padx=(0, 24))
            tk.Label(col, text=label_text, font=("Consolas", 9),
                    fg=P["text_dim"], bg=P["bg_panel"]).pack(anchor="w")
            e = tk.Entry(col, textvariable=var, width=14,
                bg=P["bg_card"], fg=P["text"],
                insertbackground=P["text"], relief="flat",
                font=("Consolas", 11), state="disabled")
            e.pack(ipady=5)
            tk.Label(col, text=tip, font=("Consolas", 8),
                fg=P["text_dim"], bg=P["bg_panel"]).pack(anchor="w")
            if var is self._loop_start:
                self._entry_loop_start = e
            else:
                self._entry_loop_end = e
        self._separator(card, P)

        # ⑤ Output folder ─────────────────────────────────────────────────────
        self._section_label(card, "⑤ OUTPUT FOLDER", P)
        self._out_dir = tk.StringVar(value=str(Path.home() / "Downloads"))
        out_row = tk.Frame(card, bg=P["bg_panel"])
        out_row.pack(fill="x", padx=20, pady=6)
        tk.Entry(out_row, textvariable=self._out_dir,
            bg=P["bg_card"], fg=P["text"], insertbackground=P["text"],
            relief="flat", font=("Consolas", 10), width=48,
            ).pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        tk.Button(out_row, text="Choose…", command=self._browse_output,
            bg=P["bg_card"], fg=P["text_dim"], relief="flat",
            activebackground=P["border"], activeforeground=P["text"],
            font=("Consolas", 10), padx=10, pady=6).pack(side="left")

        # Convert button ──────────────────────────────────────────────────────
        self._btn_convert = tk.Button(
            root, text="▶  CONVERT TO NUS3AUDIO",
            command=self._start_conversion,
            bg=P["accent"], fg="white",
            activebackground=P["accent2"], activeforeground="white",
            font=("Courier New", 14, "bold"), relief="flat", pady=14)
        self._btn_convert.pack(fill="x", padx=24, pady=(4, 14))

        # Progress bar ────────────────────────────────────────────────────────
        import tkinter.ttk as ttk
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Smash.Horizontal.TProgressbar",
                        troughcolor=P["bg_card"], background=P["accent"],
                        borderwidth=0, lightcolor=P["accent"], darkcolor=P["accent"])
        self._progress_var = tk.DoubleVar(value=0.0)
        ttk.Progressbar(root, variable=self._progress_var,
                        style="Smash.Horizontal.TProgressbar",
                        maximum=1.0).pack(fill="x", padx=24, pady=(0, 6))

        # Status label ────────────────────────────────────────────────────────
        self._status_text = tk.StringVar(value="Ready.")
        self._lbl_status = tk.Label(root, textvariable=self._status_text,
            font=("Consolas", 10),
            fg=P["text_dim"], bg=P["bg_dark"])
        self._lbl_status.pack(pady=(0, 6))

        # Dependency warning ──────────────────────────────────────────────────
        self._build_dep_warning(root, P)

        # Footer ──────────────────────────────────────────────────────────────
        tk.Label(root,
            text="NUS3Audio Converter  ·  For modding use only  ·  Respect Nintendo's IP",
            font=("Consolas", 8), fg=P["border"], bg=P["bg_dark"],
            ).pack(pady=(4, 8))

    # Helpers ─────────────────────────────────────────────────────────────────

    def _section_label(self, parent, text, P):
        tk.Label(parent, text=text, font=("Courier New", 10, "bold"),
            fg=P["accent"], bg=P["bg_panel"],
            ).pack(anchor="w", padx=20, pady=(12, 2))

    def _separator(self, parent, P):
        tk.Frame(parent, bg=P["border"], height=1).pack(fill="x", padx=20, pady=8)

    def _build_dep_warning(self, parent, P):
        missing = [t + ".exe" for t in ("ffmpeg", "VGAudioCli", "nus3audio") if not _tool_ok(t)]
        if missing:
            frame = tk.Frame(parent, bg="#2a1010",highlightbackground=P["error"], highlightthickness=1)
            frame.pack(fill="x", padx=24, pady=(0, 8))
            tk.Label(frame,
                text="❌  Required tool(s) missing — place them next to this script:\n"+ "\n".join(f"   •  {m}" for m in missing),
                font=("Consolas", 9), fg=P["error"], bg="#2a1010",
                justify="left").pack(anchor="w", padx=12, pady=8)

    def _bind_drag_drop(self, widget):
        try:
            from tkinterdnd2 import DND_FILES
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._on_drop)
        except Exception:
            pass

    def _on_drop(self, event):
        path = event.data.strip().strip("{}")
        if path.lower().endswith(".mp3"):
            self._mp3_path.set(path)
        else:
            self._set_status("Drop an MP3 file.", color=PALETTE["warning"])

    def _toggle_custom_loop(self):
        state = "normal" if self._custom_loop.get() else "disabled"
        self._entry_loop_start.config(state=state)
        self._entry_loop_end.config(state=state)

    def _auto_fill_tone_name(self, *_):
        p = self._mp3_path.get()
        if p:
            stem = Path(p).stem
            safe = "".join(c if c.isalnum() or c == "_" else "_" for c in stem)
            self._tone_name.set(safe.lower())

    def _browse_mp3(self):
        path = filedialog.askopenfilename(
            title="Select MP3 File",
            filetypes=[("MP3 files", "*.mp3"), ("All files", "*.*")])
        if path:
            self._mp3_path.set(path)

    def _browse_template(self):
        path = filedialog.askopenfilename(
            title="Select Template NUS3AUDIO",
            filetypes=[("NUS3Audio files", "*.nus3audio"), ("All files", "*.*")])
        if path:
            self._template_path.set(path)

    def _browse_output(self):
        folder = filedialog.askdirectory(title="Select Output Folder")
        if folder:
            self._out_dir.set(folder)

    def _set_status(self, msg, color=None):
        self._status_text.set(msg)
        self._lbl_status.config(fg=color or PALETTE["text_dim"])

    def _set_progress(self, value, msg=""):
        def _update():
            self._progress_var.set(value)
            if msg:
                self._set_status(msg)
        self.root.after(0, _update)

    def _start_conversion(self):
        mp3  = self._mp3_path.get().strip()
        tone = self._tone_name.get().strip()
        out  = self._out_dir.get().strip()

        if not mp3:
            messagebox.showerror("No File", "Please select an MP3 file first.")
            return
        if not Path(mp3).exists():
            messagebox.showerror("File Not Found", f"Cannot find:\n{mp3}")
            return
        if not tone:
            messagebox.showerror("No Tone Name", "Please enter a Tone Name.")
            return
        if not out:
            messagebox.showerror("No Output Folder", "Please choose an output folder.")
            return

        for tool in ("ffmpeg", "VGAudioCli", "nus3audio"):
            if not _tool_ok(tool):
                messagebox.showerror(
                    f"{tool}.exe Not Found",
                    f"{tool}.exe must be in the same folder as this script:\n{SCRIPT_DIR}")
                return

        Path(out).mkdir(parents=True, exist_ok=True)

        custom = self._custom_loop.get()
        try:
            loop_start = int(self._loop_start.get()) if custom else 0
            loop_end   = int(self._loop_end.get())   if custom else 0
        except ValueError:
            messagebox.showerror("Bad Loop Points", "Loop start/end must be integers.")
            return

        self._btn_convert.config(state="disabled", text="Converting…")
        self._set_progress(0.0, "Starting…")

        threading.Thread(
            target=self._conversion_worker,
            args=(mp3, out, tone, loop_start, loop_end, self._template_path.get().strip()),
            daemon=True,
        ).start()

    def _conversion_worker(self, mp3, out, tone, loop_start, loop_end, template):
        try:
            output_path = run_conversion(mp3, out, tone, loop_start, loop_end,
                                         self._set_progress,
                                         template_path=template or None)
            self.root.after(0, self._on_success, output_path)
        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            log_path = SCRIPT_DIR / "error_log.txt"
            try:
                log_path.write_text(tb, encoding="utf-8")
            except Exception:
                pass
            self.root.after(0, self._on_error,
                            f"{exc}\n\nFull traceback saved to:\n{log_path}")

    def _on_success(self, output_path):
        self._set_progress(1.0, f"✓  {Path(output_path).name}")
        self._btn_convert.config(state="normal", text="▶  CONVERT TO NUS3AUDIO")
        self._lbl_status.config(fg=PALETTE["success"])
        if messagebox.askyesno(
            "Conversion Complete",
            f"File saved to:\n{output_path}\n\nOpen the output folder?"):
            self._open_folder(str(Path(output_path).parent))

    def _on_error(self, message):
        self._set_progress(0.0, "Conversion failed.")
        self._lbl_status.config(fg=PALETTE["error"])
        self._btn_convert.config(state="normal", text="▶  CONVERT TO NUS3AUDIO")
        messagebox.showerror("Conversion Error", message)

    @staticmethod
    def _open_folder(path):
        try:
            if platform.system() == "Windows":
                os.startfile(path)
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = ConverterApp()
    app.run()
