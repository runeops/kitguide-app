"""Build the Tauri updater latest.json offline (unified rollout #3): every field and the installer's signature (vs the
pinned updater PUBLIC key) is checked, then a fresh windows-x86_64 manifest is built from the checked values only. No
private key, password, setting or network. CLI: --help; exits 0, 1 if refused, 2 on usage or file/stream errors."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile

_TOOLS = str(Path(__file__).resolve().parents[1])
if _TOOLS not in sys.path:  # run as a script or with -m; tests and other tools already have tools/ on the path
    sys.path.insert(0, _TOOLS)
from app_release import updater_config as uc, updater_signature as us  # noqa: E402

PLATFORM, MAX_NOTES, MAX_URL, MAX_SIGNATURE = "windows-x86_64", 400, 2048, 8192  # MAX_NOTES: UTF-16 units
SUFFIXES, RELEASES = (".exe", ".msi", ".nsis.zip"), f"https://{uc.ALLOWED_HOST}{uc.ALLOWED_PATH}"
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")  # the update notice's \d{1,6} per part
_DATE, _DATE_FORMAT = re.compile(r"[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"), "%Y-%m-%dT%H:%M:%SZ"
# What the update notice refuses in notes (its CONTROL class, plus U+061C and U+FEFF: JS trim() drops a BOM, strip()
# doesn't) and lone surrogates: C0 controls but LF, DEL and C1, the Arabic letter mark, bidi marks, embeddings, isolates
NOTES_FORBIDDEN = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff"
                             r"\ud800-\udfff]")
_ASSET = re.compile(r"[A-Za-z0-9._~+-]+(?:/[A-Za-z0-9._~+-]+)*")  # plain segments: no %, \, ?, #, @, :, space or //


class ManifestError(ValueError):
    """A field, the signature or the output path was refused. The message starts with what was refused."""


def _refuse_unless(ok, message):
    if not ok:
        raise ManifestError(message)


def _is_utc_time(value):
    try:  # the pattern first: strptime alone takes single digits; strptime then refuses Feb 30, 24:00 and second 60
        return type(value) is str and bool(_DATE.fullmatch(value)) and bool(datetime.strptime(value, _DATE_FORMAT))
    except ValueError:
        return False


def _asset_name(url):
    rest = url[len(RELEASES):] if type(url) is str and len(url) <= MAX_URL and url.startswith(RELEASES) else ""
    segments = rest.split("/")
    return segments[-1] if _ASSET.fullmatch(rest) and ".." not in rest and "." not in segments else ""


def build_manifest(*, version, pub_date, notes, url, artifact, signature, public_key=uc.PINNED_PUBKEY) -> dict:
    """The one place a manifest is made: every field is checked, then a new dict is built from the checked values."""
    _refuse_unless(type(version) is str and _VERSION.fullmatch(version),
                   "version must be MAJOR.MINOR.PATCH in plain digits (no v, no leading zeros, 6 digits max)")
    _refuse_unless(_is_utc_time(pub_date),
                   "pub_date must be a real UTC time written YYYY-MM-DDTHH:MM:SSZ with a year from 1000-9999")
    _refuse_unless(type(notes) is str and notes.strip() and len(notes) <= MAX_NOTES  # UTF-16 units, as the notice
                   and len(notes) + sum(ch > "\uffff" for ch in notes) <= MAX_NOTES,  # counts them, before any trim
                   f"notes must be non-blank text of at most {MAX_NOTES} UTF-16 units (most emoji count as two)")
    _refuse_unless(not NOTES_FORBIDDEN.search(notes), "notes must not hold control characters (other than newlines), "
                   "C1 controls, bidi marks (U+061C, U+200E-200F, U+202A-202E, U+2066-2069), a BOM or lone surrogates")
    name = _asset_name(url)
    _refuse_unless(any(name.endswith(s) and len(name) > len(s) for s in SUFFIXES),
                   f"url must be a plain address under {RELEASES} of at most {MAX_URL} characters (no port, user, "
                   f"query, fragment, % escape, backslash or ..) naming a {', '.join(SUFFIXES)} file")
    _refuse_unless(isinstance(artifact, (bytes, bytearray)) and artifact, "artifact must be the installer's bytes")
    _refuse_unless(type(signature) is str and signature.isascii() and 0 < len(signature) <= MAX_SIGNATURE,
                   f"signature must be the .sig file's ASCII text, at most {MAX_SIGNATURE} characters")
    result = us.verify(bytes(artifact), signature, public_key)
    _refuse_unless(result.ok, "signature refused: " + us.REASONS[result.reason].format(key=result.key_id))
    return {"version": version, "notes": notes, "pub_date": pub_date,
            "platforms": {PLATFORM: {"signature": signature, "url": url}}}


def serialize_manifest(manifest) -> str:
    return json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"


def write_manifest(path, payload) -> None:
    """Replace `path` with `payload` atomically (sibling temp, fsync, os.replace); on failure `path` is untouched."""
    path = Path(path)
    _refuse_unless(type(payload) is str, "payload must be the serialized manifest text")
    if path.is_symlink() or (path.exists() and not path.is_file()) or not path.parent.is_dir():
        raise ManifestError(f"output {path} must be a plain file (new or existing) in an existing folder, not a link")
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:  # binary: the bytes are the same on Windows (no CRLF)
            handle.write(payload.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o644)  # mkstemp makes 0600; the manifest is public
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _read(label, name, limit=-1):
    path = Path(name)
    if path.is_symlink() or not path.is_file():
        raise OSError(f"{label} {name} is not a plain file")
    with open(path, "rb") as handle:
        raw = handle.read(limit + 1 if limit >= 0 else -1)
    _refuse_unless(limit < 0 or len(raw) <= limit, f"{label} {name} is larger than {limit} bytes")
    return raw


def _emit(code, text, stream="stderr"):
    """Write text and flush, never raising; returns `code`, or 2 (said on stderr) if stdout is missing/closed/broken."""
    try:
        getattr(sys, stream).write(text)
        getattr(sys, stream).flush()
    except (OSError, ValueError, AttributeError) as error:  # ValueError: closed, or the text can't be encoded
        setattr(sys, stream, None)  # so the flush at exit skips the broken stream rather than exiting 120
        return _emit(2, f"Couldn't print to standard output: {error!r}.\n") if stream == "stdout" else code
    return code


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"Usage error: {message}. Run with --help for the options.\n")

    def _print_message(self, message, file=None):  # --help and usage errors use the same never-raise writer
        if message and _emit(0, message, "stdout" if file is sys.stdout else "stderr"):
            self.exit(2)


def main(argv=None) -> int:
    parser = _Parser(prog="manifest_builder.py", description="Build the Tauri updater latest.json offline.")
    for name in ("--version", "--pub-date", "--url", "--artifact", "--signature-file"):
        parser.add_argument(name, required=True)
    notes = parser.add_mutually_exclusive_group(required=True)
    notes.add_argument("--notes")
    notes.add_argument("--notes-file")
    parser.add_argument("--public-key-file", help="defaults to the App's pinned updater public key")
    parser.add_argument("--output", help="write here atomically instead of printing")
    args = parser.parse_args(argv)
    try:
        text = args.notes if args.notes_file is None else _read(  # UTF-8, BOM or not; Windows line ends become \n
            "the notes file", args.notes_file, MAX_NOTES * 4 + 3).decode("utf-8-sig").replace("\r\n", "\n").rstrip()
        signature = _read("the signature file", args.signature_file, MAX_SIGNATURE + 2).decode("ascii", "replace")
        key = uc.PINNED_PUBKEY if args.public_key_file is None else _read(
            "the public key file", args.public_key_file, 4096).decode("ascii", "replace").strip()
        manifest = build_manifest(version=args.version, pub_date=args.pub_date, notes=text, url=args.url,
                                  artifact=_read("the artifact", args.artifact), signature=signature.strip(),
                                  public_key=key)
    except OSError as error:
        return _emit(2, f"Couldn't read an input file: {error}. Nothing was written.\n")
    except ValueError as error:  # ManifestError, or a notes file that isn't UTF-8
        return _emit(1, f"Refused: {error}. Nothing was written.\n")
    payload = serialize_manifest(manifest)
    if args.output is None:
        return _emit(0, payload, "stdout")
    try:
        write_manifest(args.output, payload)
    except (OSError, ManifestError) as error:
        return _emit(2, f"Couldn't write the manifest: {error}. Nothing was changed.\n")
    return _emit(0, f"Wrote the {PLATFORM} manifest for version {manifest['version']} to {args.output}.\n", "stdout")


if __name__ == "__main__":
    sys.exit(main())
