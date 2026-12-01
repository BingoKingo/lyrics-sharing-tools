# Lyrics Sharing Tools

A small, dependency-light toolkit for publishing synced lyrics to two public
community lyrics databases:

- **[LRCLIB](https://lrclib.net)** — ESLyric `.lrc` → Lyricsfile 1.0 YAML → publish
- **[Unison](https://unison.betterlyrics.org)** — Better Lyrics' database; submit
  TTML / LRC / plain directly with an ECDSA-signed request

Plus two format-conversion helpers (`ttml2lrc.py`, `ctcjson2lrc.py`) used by the
upstream [MFA alignment pipeline](../skills/SKILL.md).

> **Consent before publishing.** Both platforms are public: every publish or
> delete must be explicitly approved by the user first. List the
> `song / artist / album / duration / videoId` and ask for confirmation before
> sending anything.

## Directory layout

```
lyrics-sharing-tools/
├── lrc2lyricsfile.py     # .lrc  -> .lyricsfile.yaml      (LRCLIB conversion)
├── uploadlyricsfile.py   # .lyricsfile.yaml -> LRCLIB     (PoW publish)
├── submitunisonttml.py      # TTML/LRC/plain -> Unison  (signed submit / verify / edit / delete)
├── ttml2lrc.py           # Apple/AMLL TTML -> ESLyric LRC (conversion helper)
├── ctcjson2lrc.py        # ctc-forced-aligner JSON -> LRC (conversion helper)
├── betterlyrics.json         # Unison identity (P-256 JWK) — NOT committed, see below
├── README.md             # this file
└── tests/                # test helpers / sample data
```

## Prerequisites

| Tool         | Used for                                                   | Required?        |
| ------------ | ---------------------------------------------------------- | ---------------- |
| `python3`    | All scripts                                                | yes              |
| `ffprobe`    | Reading tags + duration from audio files (LRCLIB, Unison) | optional*        |
| `cryptography` | ECDSA P-256 signing for `submitunisonttml.py`              | only for Unison  |
| `mutagen`    | Reading audio duration from a sibling MP3              | optional (duration) |

\* If `ffprobe` is missing, metadata falls back to CLI arguments or `[ti:]` /
`[ar:]` / `[al:]` tags inside the `.lrc`.

Install `cryptography` (only needed for Unison):

```bash
pip install cryptography
```

---

## Quick start

### Publish to LRCLIB

```bash
# 1. Convert an .lrc next to its audio file (tags + duration read from the mp3)
./lrc2lyricsfile.py "path/to/Song.lrc"

# 2. Convert + publish in one step
./lrc2lyricsfile.py "path/to/Song.lrc" --publish

# ...or publish an already-generated YAML directly
./uploadlyricsfile.py "path/to/Song.lyricsfile.yaml"
```

### Submit to Unison

```bash
# From an external .ttml file (reads song/artist/album from <title>/<artist>,
# duration from a sibling .mp3); --verify re-fetches and compares bytes
./submitunisonttml.py --ttml "b/Song.ttml" --video-id APEVqf9l9V8 \
    --key betterlyrics.json --verify

# Dry run: build + sign the payload, print it, do NOT submit
./submitunisonttml.py --ttml "b/Song.ttml" --video-id APEVqf9l9V8 \
    --key betterlyrics.json --dry-run

# Soft-delete a lyric you submitted
./submitunisonttml.py --delete <id> --key betterlyrics.json

# Edit (revise) a lyric you submitted — preview then save a whole new TTML
./submitunisonttml.py --edit <id> --ttml "b/Song.ttml" \
    --key betterlyrics.json --note "fix line 12 timing" --verify

# Preview an edit only (no DB write) — check drift / quality before saving
./submitunisonttml.py --edit <id> --ttml "b/Song.ttml" \
    --key betterlyrics.json --preview-only
```

---

## `submitunisonttml.py` — submit / verify / edit / delete on Unison

```
submitunisonttml.py
  --key <jwk.json>           # or UNISON_KEY env
  [--instance https://unison.betterlyrics.org]
  --ttml <path>              # required for submit and edit
  --video-id <11-char>       # required for submit
  [--song <t>] [--artist <a>] [--album <al>] [--isrc <isrc>]
  [--duration <sec>] [--language zh]
  [--dry-run] [--verify]
  [--delete <id>]            # soft-delete instead of submitting
  [--edit <id>]              # revise instead of submitting (needs --ttml)
  [--note <text>]            # optional edit note (<=300 chars)
  [--preview-only]           # with --edit: server preview only, no save
```

**Source of TTML:**
- `--ttml <file>` — read an external `.ttml` file. **This script only reads
  external `.ttml` files; it never reads TTML from MP3 tags (`TXXX:TTMLLYRIC`).**
  If you need to sync an MP3's embedded TTML back to an external file first,
  use `tools/lyrics/replace_ttml_tag.py` (in reverse) before submitting.

**Metadata resolution** (first hit wins):
- `song` / `artist`: `--song` / `--artist` → `<title>` / `<artist>` in the TTML head.
- `album`: `--album` → `<credits>album: ...</credits>` in the TTML.
- `duration`: `--duration` → sibling `.mp3` (stem match, strips a trailing
  ` [..]` / ` [Composer]` suffix).

**Signing** (every write is signed; matches Unison's server-side verification):
- Algorithm: ECDSA P-256 / SHA-256.
- `payload` = `{keyId, timestamp, nonce, videoId, song, artist, duration,
  lyrics, format, language, album?, isrc?}`.
- `signature` = base64 of the raw `r‖s` over **canonical JSON** of the payload
  (keys sorted lexicographically, compact separators, `undefined` dropped —
  equivalent to `JSON.stringify` with sorted keys).
- `publicKey` (JWK) is attached on every request so the server can register a
  new `keyId` on first use.
- `keyId` is checked locally against `SHA-256(canonical {crv,kty,x,y})` of the
  public key before signing; a mismatch aborts.

**`--dry-run`** prints the payload with `lyrics` collapsed to a char count and
the signature length, then exits without sending. Use it to review what would be
submitted.

**`--verify`** issues a `GET /lyrics/<id>` after a successful submit and asserts
the returned `lyrics` is byte-identical to the local TTML.

**`--delete <id>`** sends a signed `DELETE /lyrics/<id>` (the payload contains
only `keyId` / `timestamp` / `nonce`). Only the submitter can delete; the
server performs a soft delete (`deleted_at`), so the record disappears from
public queries immediately.

**`--edit <id>`** revises an existing lyric by submitting a **whole new TTML**
(not a patch). Flow: `POST /lyrics/<id>/revisions/preview` (prints checks,
text/timing drift, `noChanges`, `outcome`, rate limits) →
`POST /lyrics/<id>/revisions` saves the revision. Both requests use a fresh
signed envelope; note length is capped at 300 characters. Because all action
fields (`lyrics`, `format`, `language`, `isrc`, `album`, `note`) live inside the
signed payload, Unison's `eitherAuth` accepts this key-based auth for
revisions (verified live via preview). With `--verify`, a live revision is
re-fetched and byte-compared; a pending (non-owner / large-change) revision
skips the remote compare. Use `--preview-only` to run just the preview with
no database write — useful for checking drift before committing.

### Identity file

`betterlyrics.json` is a Better Lyrics identity export (the file may also be
named `betterlyrics-unison.json`; both are picked up automatically):

```json
{
  "version": 1,
  "keyId": "<64 hex>",
  "publicKey":  { "kty": "EC", "crv": "P-256", "x": "...", "y": "...", ... },
  "privateKey": { "kty": "EC", "crv": "P-256", "d": "...", "x": "...", "y": "...", ... },
  "exportedAt": "<ms>"
}
```

- Located automatically: `--key` flag → `$UNISON_KEY` env → `betterlyrics.json`
  (or `betterlyrics-unison.json`) next to the script.
- It is read **only** — never copied, printed, or written elsewhere by these
  scripts. The `--dry-run` preview deliberately omits `lyrics` text and never
  shows the private key.
- It contains a **private key**: do not commit it. It is listed in `.gitignore`.
- Reuse the same file across requests; only `nonce` and `timestamp` change per
  call (nonce replay is rejected by the server for 300 s → `409 NONCE_REPLAY`).

### videoId notes

- Unison keys every lyric on a 11-character YouTube `videoId`
  (`^[A-Za-z0-9_-]{11}$`). The server validates the **format** only — it does
  not check that the id is a real, public video.
- Better Lyrics looks lyrics up by the video id of whatever is *currently
  playing*. A fake / private id means the record is an orphan: reachable via
  `GET /lyrics?song=…&artist=…` and `/lyrics/search`, but never auto-loaded by
  the extension.
- Prefer the real YouTube id. If you can't find one, tell the user the record
  will only be findable by song+artist search. Don't batch-submit fake ids.

---

## `lrc2lyricsfile.py` — conversion (LRCLIB)

```
./lrc2lyricsfile.py <lrc_path> [duration] [title] [artist] [lang]
./lrc2lyricsfile.py <lrc_path> --publish [--instance https://lrclib.net]
```

- If a sibling audio file with the same base name exists (`.mp3`, `.flac`,
  `.m4a`, `.ogg`, `.opus`, case-insensitive), its tags (`title`, `artist`,
  `album`) and exact duration are read with `ffprobe` and **take priority**.
- Otherwise, the positional arguments (`title`, `artist`, `duration`, `lang`)
  are used; as a last resort, `[ti:]` / `[ar:]` / `[al:]` / `[language:]` ID
  tags embedded in the `.lrc` file are read. With no audio file, `duration`,
  `title` and `artist` become required.
- `<duration>` accepts a timecode `[[H:]MM:]SS.mmm` (→ ms), a bare integer (ms),
  or a float (seconds).
- `<lang>` is an optional ISO 639-1 code (e.g. `zh`, `en`).
- With `--publish`, the generated file is sent to LRCLIB via
  `uploadlyricsfile.py`.

Output: `<lrc_dir>/<lrc_basename>.lyricsfile.yaml`, conforming to the
[Lyricsfile](https://github.com/tranxuanthang/lyricsfile) 1.0 draft.

Example without an audio file:

```bash
./lrc2lyricsfile.py song.lrc 3:55.755 "Summer" "Artist Name" zh
```

## `uploadlyricsfile.py` — publish (LRCLIB)

```
./uploadlyricsfile.py <path.lrc | path.lyricsfile.yaml>
LRCLIB_INSTANCE=https://lrclib.net ./uploadlyricsfile.py song.lrc
```

Steps performed automatically:

1. `POST /api/request-challenge` → PoW `prefix` / `target`.
2. Solve locally (`SHA256(prefix + nonce) <= target`).
3. `POST /api/publish` with header `X-Publish-Token: prefix:nonce`, sending
   `trackName`, `artistName`, `albumName`, `duration` (seconds) and `lyricsfile`
   (full YAML text). `201` = success.

Accepts either a `.lrc` path (locates the sibling `.lyricsfile.yaml`) or the
`.lyricsfile.yaml` path directly. `LRCLIB_INSTANCE` overrides the target
(default `https://lrclib.net`).

---

## Format-conversion helpers

### `ttml2lrc.py`

Convert Apple Music / AMLL-style TTML lyrics into ESLyric `.lrc`
(`[mm:ss.xxx]<mm:ss.xxx>word…`). Handles `x-bg` background vocals (merged
inline with their real timings), `x-translation` and `x-roman` (excluded from
the main LRC). Standard library only (`xml.etree.ElementTree`).

### `ctcjson2lrc.py`

Convert `ctc-forced-aligner` JSON (char-level timestamps) into an enhanced
line+word-level LRC, grouped against a same-named `.txt` lyric file. Standard
library only.

---

## Lyricsfile 1.0 format (LRCLIB output)

The generated YAML follows the [Lyricsfile 1.0
draft](https://github.com/tranxuanthang/lyricsfile):

- `version: '1.0'`
- `metadata`: `title`, `artist`, optional `album` / `duration_ms` / `language` /
  `instrumental`
- `lines`: list of `{ text, start_ms, end_ms?, words: [{ text, start_ms, end_ms? }] }`
- `plain`: unsynchronized lyrics as a YAML literal block

---

## Cleanup

Both publishing flows create temporary files (`.lrc` for LRCLIB; nothing for
Unison unless you exported one). Remove them when done so the music directory
only keeps the MP3s, external `.ttml` files, and macOS `._*` sidecars.
