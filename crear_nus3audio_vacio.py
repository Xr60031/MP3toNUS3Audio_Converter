"""
crear_nus3audio_vacio.py
========================
Crea un archivo .nus3audio vacío y válido SIN necesitar nus3audio.exe.

Uso:
    python crear_nus3audio_vacio.py nombre_salida.nus3audio

Ejemplo:
    python crear_nus3audio_vacio.py joyride.nus3audio

Después de generarlo, podés pasárselo a nus3audio.exe:
    nus3audio.exe aud joyride.nus3audio bgm_joyride audio.idsp
"""

import struct
import sys
from pathlib import Path


def build_empty_nus3(path: str):
    """
    Escribe un .nus3audio vacío y bien formado en `path`.

    Estructura NUS3AUDIO (little-endian):
      [0x00]  "NUS3"        — magic (4 bytes)
      [0x04]  body_size     — tamaño del cuerpo en bytes (4 bytes LE)
      Luego los chunks:
        tag(4-8 bytes) + size(4 bytes LE) + data

    Chunks presentes en un archivo vacío:
      AUDIINDX  — cantidad de entradas de audio (0)
      TNID      — IDs de nombres de tono        (0 entradas)
      NMOF      — offsets de nombres             (0 entradas)
      ADOF      — offsets de datos de audio      (0 entradas)
      TNNM      — sección de nombres de tono     (vacía)
      JUNK      — padding de alineación          (16 bytes de ceros)
    """
    def chunk(tag: bytes, data: bytes) -> bytes:
        return tag + struct.pack("<I", len(data)) + data

    body = (
        chunk(b"AUDIINDX", struct.pack("<I", 0))
        + chunk(b"TNID",   struct.pack("<I", 0))
        + chunk(b"NMOF",   struct.pack("<I", 0))
        + chunk(b"ADOF",   struct.pack("<I", 0))
        + chunk(b"TNNM",   b"")
        + chunk(b"JUNK",   b"\x00" * 16)
    )
    header = b"NUS3" + struct.pack("<I", len(body))
    full   = header + body

    out = Path(path)
    out.write_bytes(full)

    print(f"[OK] Archivo creado: {out.resolve()}")
    print(f"     Tamaño: {len(full)} bytes")
    print(f"     Magic:  {full[:4]}")
    print()
    print("Próximo paso:")
    print(f"  nus3audio.exe aud \"{out}\" <tone_name> audio.idsp")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        # Default: create in current directory
        out_path = "output_vacio.nus3audio"
        print(f"No se especificó nombre de salida. Usando: {out_path}")
        print("Uso: python crear_nus3audio_vacio.py nombre_salida.nus3audio\n")
    else:
        out_path = sys.argv[1]
        if not out_path.endswith(".nus3audio"):
            out_path += ".nus3audio"

    build_empty_nus3(out_path)
