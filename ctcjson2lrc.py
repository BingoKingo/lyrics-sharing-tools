#!/usr/bin/env python3
"""ctcjson2lrc.py

Convert ctc-forced-aligner JSON (char-level timestamps) into an enhanced
line+word level LRC lyric file (matching the test_eslyric.lrc format:
[line_start]<char_start>char...). Lines are grouped using a same-named
lyrics .txt file. A trailing [end_time]<end_time> line is appended as the
lyric end marker.

Usage:
  python3 ctcjson2lrc.py song
  # Reads song.json + song.txt → writes song.lrc

  python3 ctcjson2lrc.py song -t lyrics.txt
  # Reads song.json + lyrics.txt → writes song.lrc

  python3 ctcjson2lrc.py song -t lyrics.txt -o output.lrc
  # Reads song.json + lyrics.txt → writes output.lrc

Dependencies: python3 (standard library only).
"""

import os
import json
import re
import sys
import argparse


def ts(t):
    """Format seconds as mm:ss.xxx (milliseconds, 3 decimals)."""
    m = int(t) // 60
    return f"{m:02d}:{t - m * 60:06.3f}"


def main():
    ap = argparse.ArgumentParser(
        description="Convert ctc-forced-aligner JSON (char-level timestamps) into an "
        "enhanced line+word level LRC lyric file (matching the test_eslyric.lrc format: "
        "[line_start]<char_start>char...). Lines are grouped using a same-named lyrics "
        ".txt file. A trailing [00:00.000] line is appended as the lyric end marker."
    )
    ap.add_argument(
        "input",
        help="Base name or path of the alignment file. The script derives the same-named "
        ".json (input) and .txt (lyrics) and writes the same-named .lrc (output). "
        "Extensions .json/.txt/.lrc on the argument are ignored when deriving the base.",
    )
    ap.add_argument(
        "-t", "--lyrics",
        default=None,
        help="Lyrics .txt path. Defaults to the same base name with .txt. "
        "Use this when the lyrics file is not named identically to the .json.",
    )
    ap.add_argument(
        "-o", "--output",
        default=None,
        help="Output .lrc path. Defaults to the same base name with .lrc.",
    )
    args = ap.parse_args()

    # Derive a common base name so json/txt/lrc all share the same stem.
    stem, ext = os.path.splitext(args.input)
    base = stem if ext.lower() in (".json", ".txt", ".lrc") else args.input

    json_path = base + ".json"
    txt_path = args.lyrics or (base + ".txt")
    out_path = args.output or (base + ".lrc")

    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    aligned = [
        (s["text"], s["start"], s["end"])
        for s in data["segments"]
        if s["text"] not in (" ", "<star>")
    ]

    with open(txt_path, encoding="utf-8") as f:
        # Keep internal spaces (they become timed gaps in the LRC); only drop
        # leading/trailing whitespace and skip blank lines.
        lines = [line.strip() for line in f if line.strip()]

    out = []
    ai = 0
    last_end = None
    for line in lines:
        # Count only non-space characters to consume from the aligned sequence.
        line_chars = [c for c in line if not c.isspace()]
        n = len(line_chars)
        if ai + n > len(aligned):
            sys.exit(
                f"ERROR: character count mismatch (lyrics: "
                f"{sum(len([c for c in l if not c.isspace()]) for l in lines)} chars, "
                f"alignment: {len(aligned)} chars). Please check the lyrics file {txt_path}"
            )
        chunk = aligned[ai:ai + n]
        line_start = chunk[0][1]
        parts = [f"[{ts(line_start)}]"]
        ci = 0
        for c in line:
            if c.isspace():
                parts.append(c)  # preserve space as a literal timed gap
            else:
                st = chunk[ci][1]
                parts.append(f"<{ts(st)}>{c}")
                ci += 1
        parts.append(f"<{ts(chunk[-1][2])}>")  # trailing end-of-line / last char end
        out.append("".join(parts))
        last_end = chunk[-1][2]
        ai += n

    if ai != len(aligned):
        sys.exit("ERROR: lyrics character count does not fully consume the alignment result; please check the lyrics file")

    # Trailing end-of-lyrics marker: [end_time]<end_time>
    out.append(f"[{ts(last_end)}]<{ts(last_end)}>")

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")

    print(f"wrote {out_path} ({len(out)} lines)")


if __name__ == "__main__":
    main()
