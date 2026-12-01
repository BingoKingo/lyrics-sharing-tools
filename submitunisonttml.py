#!/usr/bin/env python3
"""
submitunisonttml.py — Submit / verify / edit / delete lyrics on Unison
(https://unison.betterlyrics.org), the Better Lyrics community lyrics database.

Unison accepts TTML / LRC / plain via POST /lyrics/submit. Every write
(submit, vote, report, delete) must be a signed request: ECDSA P-256 / SHA-256
over a canonical JSON payload, with the public key attached (JWK) on the first
request so the server can register the keyId.

This tool intentionally has zero third-party runtime dependencies for HTTP /
JSON (urllib + stdlib). ECDSA signing needs `cryptography` (PyCA), which is the
only non-stdlib import.

Usage:
  # Submit a TTML (videoId required; song/artist/album/duration auto-read from
  # the TTML <title>/<artist>/<album> metadata and a sibling MP3)
  ./submitunisonttml.py --ttml "b/Song.ttml" --video-id APEVqf9l9V8 \
      --key ~/Downloads/betterlyrics-unison.json

  # Optional metadata: --isrc / --album / --language / --duration
  ./submitunisonttml.py --ttml "b/Song.ttml" --video-id APEVqf9l9V8 \
      --isrc TWC612415131 --duration 274

  # Dry run: build + sign the payload, print it, do NOT submit
  ./submitunisonttml.py --ttml x.ttml --video-id APEVqf9l9V8 --key k.json --dry-run

  # Verify after submit: GET the lyric back and compare bytes with local TTML
  ./submitunisonttml.py --ttml x.ttml --video-id APEVqf9l9V8 --key k.json --verify

  # Delete (soft) a lyric you submitted
  ./submitunisonttml.py --delete <id> --key k.json

  # Edit a lyric: preview then save a whole new TTML (--preview-only = preview only)
  ./submitunisonttml.py --edit <id> --ttml new.ttml --key k.json \
      --note "fix timing" --verify
  ./submitunisonttml.py --edit <id> --ttml new.ttml --key k.json --preview-only

Note: this script reads ONLY external .ttml files. It never reads TTML from
MP3 tags (TXXX:TTMLLYRIC). If you need to sync an MP3's embedded TTML back to
an external file, use tools/lyrics/replace_ttml_tag.py (reverse direction)
before submitting here.

The identity JSON is read but never copied, printed, or written elsewhere.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

# `cryptography` is the only non-stdlib dependency; install in the project env:
#   pip install cryptography
try:
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.ec import (
        EllipticCurvePrivateNumbers,
        EllipticCurvePublicNumbers,
    )
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
except ImportError:  # pragma: no cover - runtime guard
    sys.stderr.write(
        "error: 'cryptography' is required. Install it in this env:\n"
        "  pip install cryptography\n"
    )
    raise SystemExit(2)

DEFAULT_INSTANCE = "https://unison.betterlyrics.org"
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def canonical_json(value: Any) -> str:
    if value is None or not isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(v) for v in value) + "]"
    keys = sorted(value.keys())
    return "{" + ",".join(
        json.dumps(k, ensure_ascii=False) + ":" + canonical_json(value[k])
        for k in keys
    ) + "}"


def b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def load_identity(path: str) -> dict:
    with open(os.path.expanduser(path), encoding="utf-8") as f:
        return json.load(f)


def private_key_from_jwk(jwk: dict) -> ec.EllipticCurvePrivateKey:
    """Build a P-256 private key from a JWK dict (fields: crv, d, x, y)."""
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise ValueError("identity JSON is not a P-256 EC JWK")
    d = int.from_bytes(b64url_decode(jwk["d"]), "big")
    x = int.from_bytes(b64url_decode(jwk["x"]), "big")
    y = int.from_bytes(b64url_decode(jwk["y"]), "big")
    curve = ec.SECP256R1()
    pub = EllipticCurvePublicNumbers(x, y, curve)
    return EllipticCurvePrivateNumbers(d, pub).private_key(default_backend())


def compute_key_id(public_jwk: dict) -> str:
    """keyId = SHA-256(canonical {crv,kty,x,y}) as hex — matches server."""
    normalized = {
        "crv": public_jwk["crv"],
        "kty": public_jwk["kty"],
        "x": public_jwk["x"],
        "y": public_jwk["y"],
    }
    return hashlib.sha256(canonical_json(normalized).encode("utf-8")).hexdigest()


def sign_payload(payload: dict, private_key: ec.EllipticCurvePrivateKey) -> str:
    """Sign canonical JSON(payload) with ECDSA P-256/SHA-256, raw r||s, base64."""
    data = canonical_json(payload).encode("utf-8")
    der = private_key.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    # P-256: r and s are each up to 32 bytes
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return base64.b64encode(raw).decode("ascii")


def make_nonce() -> str:
    return base64.b64encode(os.urandom(24)).decode("ascii")


def http_request(method: str, url: str, body: dict | None = None) -> tuple[int, str]:
    data = None
    headers = {"User-Agent": "lyrics-sharing-tools/1.0"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def extract_ttml_metadata(ttml: str) -> dict:
    """Read <title>, <artist>, <album> from the TTML head metadata."""
    out: dict[str, str] = {}
    for tag in ("title", "artist"):
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", ttml)
        if m:
            out[tag] = m.group(1).strip()
    m = re.search(r"<[^>]*:credits>\s*album:\s*([^<]*)</[^>]*:credits>", ttml)
    if m:
        out["album"] = m.group(1).strip()
    return out


def find_sibling_mp3(ttml_path: str) -> str | None:
    """Find a sibling .mp3 whose stem matches the .ttml stem (after stripping
    a trailing ' [...]' / ' [Composer]' suffix that external editors add). Used
    only to read audio *duration* via ffprobe/mutagen — never to read lyrics
    tags.
    """
    directory = os.path.dirname(os.path.abspath(ttml_path))
    base = os.path.splitext(os.path.basename(ttml_path))[0]
    base = re.sub(r"\s*\[[^\]]+\]$", "", base)
    for fn in os.listdir(directory):
        if fn.lower().endswith(".mp3") and os.path.splitext(fn)[0] == base:
            return os.path.join(directory, fn)
    return None


def read_mp3_duration(mp3_path: str) -> int | None:
    """Read only the audio duration (seconds) of an MP3; never reads tags."""
    try:
        from mutagen.mp3 import MP3
        return int(round(MP3(mp3_path).info.length))
    except Exception:
        return None


def read_ttml(ttml_path: str) -> str:
    with open(ttml_path, encoding="utf-8") as f:
        return f.read()


def submit(
    *,
    ttml: str,
    video_id: str,
    song: str,
    artist: str,
    album: str | None,
    duration: int | None,
    isrc: str | None = None,
    language: str = "zh",
    key_path: str,
    instance: str = DEFAULT_INSTANCE,
    dry_run: bool = False,
) -> dict:
    """Submit a TTML to Unison. Returns the parsed JSON response.

    Raises RuntimeError on HTTP failure (after printing the body).
    """
    if not VIDEO_ID_RE.match(video_id):
        raise ValueError(f"invalid videoId {video_id!r} (must be 11 chars [A-Za-z0-9_-])")
    if not ttml:
        raise ValueError("ttml is empty")

    identity = load_identity(key_path)
    private_key = private_key_from_jwk(identity["privateKey"])
    key_id = identity["keyId"]
    # sanity: computed keyId matches the stored one
    computed = compute_key_id(identity["publicKey"])
    if computed != key_id:
        raise RuntimeError(
            f"keyId mismatch: stored={key_id} computed={computed}"
        )

    payload: dict[str, Any] = {
        "keyId": key_id,
        "timestamp": int(time.time() * 1000),
        "nonce": make_nonce(),
        "videoId": video_id,
        "song": song,
        "artist": artist,
        "duration": duration,
        "lyrics": ttml,
        "format": "ttml",
        "language": language,
    }
    if album:
        payload["album"] = album
    if isrc:
        payload["isrc"] = isrc

    body = {
        "payload": payload,
        "signature": sign_payload(payload, private_key),
        "publicKey": identity["publicKey"],
    }

    if dry_run:
        # print everything except the lyrics text and private key
        preview = {
            **{k: v for k, v in payload.items() if k != "lyrics"},
            "lyrics": f"<{len(ttml)} chars>",
            "signature_b64_len": len(body["signature"]),
            "keyId": key_id,
        }
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        print("DRY RUN: not submitted")
        return {"dry_run": True}

    url = f"{instance.rstrip('/')}/lyrics/submit"
    status, text = http_request("POST", url, body)
    if status != 201:
        sys.stderr.write(f"submit failed HTTP {status}:\n{text}\n")
        raise RuntimeError(f"submit failed: HTTP {status}")
    return json.loads(text)


def verify_local_matches_remote(lyric_id: int, local_ttml: str,
                                instance: str = DEFAULT_INSTANCE) -> bool:
    url = f"{instance.rstrip('/')}/lyrics/{lyric_id}"
    status, text = http_request("GET", url)
    if status != 200:
        sys.stderr.write(f"verify GET failed HTTP {status}:\n{text}\n")
        return False
    data = json.loads(text)
    remote = data.get("data", {}).get("lyrics", "")
    if remote == local_ttml:
        print(f"OK: remote lyrics ({len(remote)} chars) == local ({len(local_ttml)} chars)")
        return True
    sys.stderr.write(
        f"MISMATCH: remote {len(remote)} chars vs local {len(local_ttml)} chars\n"
    )
    return False


def signed_body(identity: dict, fields: dict[str, Any]) -> dict:
    """Wrap action fields in a freshly signed envelope (new nonce/timestamp)."""
    payload: dict[str, Any] = {
        "keyId": identity["keyId"],
        "timestamp": int(time.time() * 1000),
        "nonce": make_nonce(),
        **fields,
    }
    return {
        "payload": payload,
        "signature": sign_payload(payload, private_key_from_jwk(identity["privateKey"])),
        "publicKey": identity["publicKey"],
    }


def edit(
    *,
    lyric_id: int,
    ttml: str,
    language: str | None = None,
    isrc: str | None = None,
    album: str | None = None,
    note: str | None = None,
    key_path: str,
    instance: str = DEFAULT_INSTANCE,
    dry_run: bool = False,
    preview_only: bool = False,
) -> dict:
    """Suggest/submit an edit (revision) to an existing lyric.

    Unison's revision endpoints use the same signed envelope as submit; the
    action fields (lyrics, format, language, isrc, album, note) live inside the
    signed payload. A preview request is always sent first so the server can
    report drift / quality / ownerDecisionSec; the actual save is a second,
    independently signed request (fresh nonce).
    """
    if not ttml:
        raise ValueError("ttml is empty")
    if note is not None and len(note.strip()) > 300:
        raise ValueError("--note must be 300 characters or fewer")
    identity = load_identity(key_path)
    computed = compute_key_id(identity["publicKey"])
    if computed != identity["keyId"]:
        raise RuntimeError(f"keyId mismatch: stored={identity['keyId']} computed={computed}")

    fields: dict[str, Any] = {"lyrics": ttml, "format": "ttml"}
    if language:
        fields["language"] = language
    if isrc:
        fields["isrc"] = isrc
    if album:
        fields["album"] = album
    if note:
        fields["note"] = note

    if dry_run:
        preview = {
            **{k: v for k, v in fields.items() if k != "lyrics"},
            "lyrics": f"<{len(ttml)} chars>",
            "keyId": identity["keyId"],
        }
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        print("DRY RUN: not submitted")
        return {"dry_run": True}

    base = instance.rstrip("/")
    # Preview (no DB write) — signed separately so the nonce is unique.
    status, text = http_request("POST", f"{base}/lyrics/{lyric_id}/revisions/preview",
                                signed_body(identity, fields))
    if status != 200:
        sys.stderr.write(f"preview failed HTTP {status}:\n{text}\n")
        raise RuntimeError(f"preview failed: HTTP {status}")
    result = json.loads(text)
    print(json.dumps(result.get("data", result), ensure_ascii=False, indent=2))
    if preview_only:
        return result

    # Save the revision.
    status, text = http_request("POST", f"{base}/lyrics/{lyric_id}/revisions",
                                signed_body(identity, fields))
    if status != 200 and status != 201:
        sys.stderr.write(f"edit failed HTTP {status}:\n{text}\n")
        raise RuntimeError(f"edit failed: HTTP {status}")
    return json.loads(text)


def delete(lyric_id: int, key_path: str, instance: str = DEFAULT_INSTANCE) -> dict:
    """Soft-delete a lyric you submitted. Returns parsed JSON response."""
    identity = load_identity(key_path)
    private_key = private_key_from_jwk(identity["privateKey"])
    payload = {
        "keyId": identity["keyId"],
        "timestamp": int(time.time() * 1000),
        "nonce": make_nonce(),
    }
    body = {
        "payload": payload,
        "signature": sign_payload(payload, private_key),
        "publicKey": identity["publicKey"],
    }
    url = f"{instance.rstrip('/')}/lyrics/{lyric_id}"
    status, text = http_request("DELETE", url, body)
    if status != 200:
        sys.stderr.write(f"delete failed HTTP {status}:\n{text}\n")
        raise RuntimeError(f"delete failed: HTTP {status}")
    return json.loads(text)


def main() -> int:
    ap = argparse.ArgumentParser(description="Submit / verify / edit / delete lyrics on Unison")
    default_key = os.environ.get("UNISON_KEY")
    if not default_key:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        for cand in ("betterlyrics.json", "betterlyrics-unison.json"):
            p = os.path.join(script_dir, cand)
            if os.path.isfile(p):
                default_key = p
                break
    ap.add_argument("--key", default=default_key,
                    help="Path to the Better Lyrics identity JWK JSON "
                         "(default: $UNISON_KEY or betterlyrics.json next to this script)")
    ap.add_argument("--instance", default=DEFAULT_INSTANCE)
    ap.add_argument("--ttml", help="Path to an external .ttml file to submit")
    ap.add_argument("--video-id", help="11-char YouTube video id (required for submit)")
    ap.add_argument("--song")
    ap.add_argument("--artist")
    ap.add_argument("--album")
    ap.add_argument("--isrc", help="ISRC for the recording (optional)")
    ap.add_argument("--duration", type=int, help="Duration in seconds (overrides MP3)")
    ap.add_argument("--language", default="zh")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify", action="store_true",
                    help="After submit, GET the lyric back and compare with local TTML")
    ap.add_argument("--delete", type=int, metavar="ID",
                    help="Soft-delete the lyric with this id (instead of submitting)")
    ap.add_argument("--edit", type=int, metavar="ID",
                    help="Edit (revision) the lyric with this id; requires --ttml")
    ap.add_argument("--note", help="Optional note (<=300 chars) explaining an edit")
    ap.add_argument("--preview-only", action="store_true",
                    help="With --edit: run the server-side preview only, do not save")
    args = ap.parse_args()

    if not args.key:
        sys.stderr.write("error: --key (or UNISON_KEY env) is required\n")
        return 2

    if args.delete is not None:
        try:
            result = delete(args.delete, args.key, args.instance)
        except (RuntimeError, ValueError) as e:
            sys.stderr.write(f"error: {e}\n")
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if args.edit is not None:
        if not args.ttml:
            sys.stderr.write("error: --ttml is required when using --edit\n")
            return 2
        try:
            ttml = read_ttml(args.ttml)
            result = edit(
                lyric_id=args.edit,
                ttml=ttml,
                language=args.language,
                isrc=args.isrc,
                album=args.album,
                note=args.note,
                key_path=args.key,
                instance=args.instance,
                dry_run=args.dry_run,
                preview_only=args.preview_only,
            )
        except (RuntimeError, ValueError) as e:
            sys.stderr.write(f"error: {e}\n")
            return 1
        print(json.dumps(result, ensure_ascii=False))
        if args.verify and not args.dry_run and not args.preview_only:
            data = result.get("data", {}) if isinstance(result, dict) else {}
            revision = data.get("revision", {}) if isinstance(data, dict) else {}
            if revision.get("status") == "live":
                ok = verify_local_matches_remote(args.edit, ttml, args.instance)
                return 0 if ok else 1
            sys.stderr.write(
                "note: edit is pending approval (not live yet); skipping remote verify\n"
            )
        return 0

    # Resolve TTML source (external .ttml only; never read TTML from MP3 tags)
    ttml: str | None = None
    if args.ttml:
        ttml = read_ttml(args.ttml)
    else:
        sys.stderr.write("error: --ttml is required\n")
        return 2

    if not args.video_id:
        sys.stderr.write("error: --video-id is required (11-char YouTube id)\n")
        return 2

    # Resolve metadata: TTML head first, then CLI overrides
    meta = extract_ttml_metadata(ttml)
    song = args.song or meta.get("title")
    artist = args.artist or meta.get("artist")
    album = args.album or meta.get("album")
    if not song or not artist:
        sys.stderr.write(
            f"error: missing song/artist (got song={song!r} artist={artist!r}); "
            "pass --song/--artist or embed them in the TTML\n"
        )
        return 2

    # Resolve duration: CLI > sibling MP3 (audio info only, never tags)
    duration = args.duration
    if duration is None:
        sibling = find_sibling_mp3(args.ttml)
        if sibling:
            duration = read_mp3_duration(sibling)
    if duration is None:
        sys.stderr.write("error: --duration is required (no sibling MP3 found)\n")
        return 2

    try:
        result = submit(
            ttml=ttml,
            video_id=args.video_id,
            song=song,
            artist=artist,
            album=album,
            duration=duration,
            isrc=args.isrc,
            language=args.language,
            key_path=args.key,
            instance=args.instance,
            dry_run=args.dry_run,
        )
    except (RuntimeError, ValueError) as e:
        sys.stderr.write(f"error: {e}\n")
        return 1
    print(json.dumps(result, ensure_ascii=False))

    if args.verify and not args.dry_run and result.get("data", {}).get("id"):
        lyric_id = result["data"]["id"]
        ok = verify_local_matches_remote(lyric_id, ttml, args.instance)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
