"""AW-CF-S1: pick up ONE exact CurseForge ZIP from the user's Downloads folder, on explicit user action.

The narrowed AW-06 rule (approved 2026-11-27): Kitguide never watches, polls, lists, scans or globs the
Downloads folder. On one "resume from Downloads" click it opens exactly `<Downloads>/<released file
name>` of one waiting `user_selected_zip` CurseForge item, accepts it only when the browser's NTFS
`Zone.Identifier` stream names that exact file's CurseForge CDN URL, copies it into Kitguide's own
staging, and hands the staged copy to the unchanged S0 manual resume (`manual_files`), which runs every
content, flavour, family and identity check and computes `local_sha256`. The user's file is only read:
never modified, renamed or deleted. Nothing here is a publisher checksum; `release_sha256` stays None.

Invariant matrix (one enforcing function per row; `pickup` is the only entry point and fails closed):

| Row | Edge cases | Required outcome | Enforced by |
|---|---|---|---|
| (a) locate | not a waiting user_selected_zip CurseForge item; name with separator, `..`, `:`, reserved chars or device names, any Unicode control/format/surrogate/private/unassigned (`C*`) or line/paragraph separator char, non-.zip; case variant on disk (before or after the copy); other files present | refuse; open only `dir / name`, never enumerate; on-disk name must equal the released name exactly | `valid_release_name` (the one name rule) via `expected_path` (+ `real_name` before and after the copy in `_copy_to_staging`) |
| (b) file state | missing; symlink; reparse point; directory; non-regular; `.crdownload`/`.part`/`.download`/`.partial` sibling; locked; size/mtime/identity change; any of these appearing during the copy | refuse; "still downloading, try again" for partial, locked or changing | `_checked_stat`, run before AND after the copy, and `_copy_to_staging` |
| (c) Zone.Identifier | not Windows / no stream; > 64 KiB; undecodable; NUL or other control chars; any line outside the strict grammar (`[broken=1`, `[]`, `[a]b]`, `=v`, a bare key, a non-ASCII key); no or duplicate `[ZoneTransfer]`; no, empty or duplicate `HostUrl` | refuse with the manual-picker fallback; ZoneId recorded, never required | `read_zone_identifier`, `parse_zone` |
| (d) HostUrl | http; other or lookalike host; port (even :443); userinfo; query; fragment; other file ID; padded remainder; other file name | refuse | `publisher_browser.cdn_download_matches` (reused, the only CDN rule) |
| (e) size / ZIP | 0 bytes; above `size_policy.MAX_ARCHIVE_BYTES`; != recorded `release_size`; not a ZIP | refuse | `_checked_stat` (size), `pickup` (`zip_index_bounds` on the staged copy) |
| (f) staging | TOCTOU between checks and copy; two pickups (two desktop processes) at once | each pickup stages into its own fresh `mkdtemp` folder and only its owner removes that one folder (never the shared parent); copy once from the opened handle, hash while copying; afterwards re-fstat and re-resolve the handle, re-read the stream, then re-run every `_checked_stat` check (siblings included) and compare identity; no check is pre-copy only; only the staged copy is ever imported | `_copy_to_staging`, `pickup` |
| (f2) staging links | `staging_root` or any ancestor (e.g. `<home>/staging`), the per-pickup folder or the staged file is a symlink, Windows junction or other reparse point, before, during or after the copy; a cleanup target that is a link, sits under one, is not a real directory or is not a direct child of `staging_root` | refuse before anything is created or written; create missing levels one at a time and re-check after each; re-check folder and file after the copy; cleanup removes only this pickup's own real folder and otherwise leaves it | `staging_safe` (reuses `addon_files.safe_path`) via `make_staging_root`, `pickup`, `remove_pickup_folder` |
| (g) handoff | provenance mislabelled as publisher-verified; staged bytes swapped before review | evidence `browser_attested_cdn_url` beside `user_selected_zip`; `staged_sha256` must equal the plan's `local_sha256` | `PickupResult.evidence`; checked in `desktop_updates._update` |
"""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
import unicodedata

from addon_files import NotZipArchive, StewardError, safe_path, zip_index_bounds
from addon_workflow import USER_SELECTED_ZIP, link
import size_policy
from portable_steward.publisher_browser import cdn_download_matches
from portable_steward.storage import Reservation, require_space

EVIDENCE_CLASS = "browser_attested_cdn_url"
PARTIAL_SUFFIXES = (".crdownload", ".part", ".download", ".partial")
ZONE_LIMIT = 64 * 1024
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
STILL_DOWNLOADING = "still downloading, try again"
STAGING_LINK = "Kitguide's staging folder is a link or Windows reparse point, so nothing was staged."
PICKUP_PREFIX = "pickup-"
NAME = re.compile(r"[^/\\:<>\"|?*]{1,200}\.zip", re.I)
# Windows device names, matched on the part before the first dot with trailing spaces ignored (as Windows does).
RESERVED = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9\xb9\xb2\xb3]|lpt[0-9\xb9\xb2\xb3]) *", re.I)
# Zone.Identifier line grammar: a `[Name]` header (no brackets or `=` inside) or `Key=Value` with an ASCII key.
ZONE_SECTION = re.compile(r"\[([^\[\]=]+)\]")
ZONE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")


class PickupRefused(StewardError):
    """The Downloads file was not accepted. The reason is user-readable; nothing was changed."""

    def __init__(self, reason):
        super().__init__(reason, issue_kind="invalid_archive")
        self.reason = reason


@dataclass(frozen=True)
class PickupResult:
    path: Path      # The staged copy in Kitguide's own storage, named exactly as released.
    evidence: dict  # Provenance recorded beside `user_selected_zip`; never a publisher checksum.


def default_downloads_dir():
    """The user's Downloads known folder (FOLDERID_Downloads) on Windows, else `~/Downloads`."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]

            folder = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            out = ctypes.c_void_p()
            shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
            shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                                     ctypes.POINTER(ctypes.c_void_p)]
            shell32.SHGetKnownFolderPath.restype = ctypes.c_long
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            result = shell32.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(out))
            try:
                if result == 0 and out.value:
                    return Path(ctypes.wstring_at(out.value))
            finally:
                if out.value:
                    ole32.CoTaskMemFree(out)
        except (OSError, AttributeError, ValueError):
            pass
    return Path.home() / "Downloads"


def real_name(fd, path):
    """The opened file's on-disk name. Windows: the final path of the handle (NTFS matches names without
    case, so `Foo.zip` may open `foo.zip`). Elsewhere POSIX lookups are already exact: the given name."""
    if sys.platform != "win32":
        return Path(path).name
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel32.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
    if not 0 < length < len(buffer):
        raise PickupRefused("Kitguide could not confirm the downloaded file's exact name.")
    return re.split(r"[\\/]", buffer.value)[-1]


def decode_zone(data):
    """Strict text of a Zone.Identifier stream: a UTF-16 BOM, else UTF-8 (optional BOM), else cp1252."""
    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252")
    except UnicodeDecodeError:
        raise PickupRefused("The download's browser source record (Zone.Identifier) is unreadable.") from None
    if "\x00" in text:
        raise PickupRefused("The download's browser source record (Zone.Identifier) is unreadable.")
    return text


def read_zone_identifier(path):
    """The `Zone.Identifier` alternate data stream of `path` as text, or None when there is none (and on
    every system other than Windows). A stream above 64 KiB is refused, never truncated."""
    if sys.platform != "win32":
        return None
    try:
        with open(str(path) + ":Zone.Identifier", "rb") as stream:
            data = stream.read(ZONE_LIMIT + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        # Present but unreadable (access denied, sharing violation, I/O error) is not "no record".
        raise PickupRefused(f"The download's browser source record (Zone.Identifier) could not be read: "
                            f"{error.strerror or error}. Use \"Import downloaded ZIP & resume\" to choose the "
                            f"file yourself.") from None
    if len(data) > ZONE_LIMIT:
        raise PickupRefused("The download's browser source record (Zone.Identifier) is too large.")
    return decode_zone(data)


def parse_zone(text):
    """`{"host_url": ..., "zone_id": int | None}` from Zone.Identifier text, strictly.

    The raw text is checked once, before any splitting or trimming: any character in a Unicode `C*`
    category (controls including C1 such as `U+0085`, format characters such as `U+200B`, surrogates,
    private use, unassigned) other than tab, CR and LF, or a line/paragraph separator `U+2028`/`U+2029`,
    refuses the whole stream. Lines then end at `\n` with exactly one trailing `\r` dropped; any other
    `\r` refuses. Lines, keys and values are trimmed of ASCII space and tab only. Every line must be
    empty, a `;`/`#` comment, a `[Name]` header (non-empty name without `[`, `]` or `=`), or `Key=Value`
    inside a section with `Key` matching `[A-Za-z][A-Za-z0-9_.-]*`; any other line or a key before the
    first section refuses the whole stream. Exactly one `[ZoneTransfer]` section (name without case) must
    hold exactly one non-empty `HostUrl` (key without case). `ZoneId` is recorded when it is one plain
    ASCII integer, never required.
    """
    malformed = PickupRefused("The download's browser source record (Zone.Identifier) is malformed.")
    if not isinstance(text, str):
        raise malformed
    if any((unicodedata.category(char)[0] == "C" and char not in "\t\r\n") or char in "\u2028\u2029\x85"
           for char in text):
        raise malformed
    if not text.strip(" \t\r\n"):
        raise malformed
    sections, current = [], None
    for raw in text.split("\n"):
        line = raw.removesuffix("\r")
        if "\r" in line:
            raise malformed
        line = line.strip(" \t")
        if not line or line[0] in ";#":
            continue
        section = ZONE_SECTION.fullmatch(line)
        if section:
            label = section[1].strip(" \t")
            if not label:
                raise malformed
            current = (label.casefold(), [])
            sections.append(current)
            continue
        name, equals, value = line.partition("=")
        name = name.strip(" \t")
        if not (equals and current is not None and ZONE_KEY.fullmatch(name)):
            raise malformed
        current[1].append((name.casefold(), value.strip(" \t")))
    transfer = [entries for name, entries in sections if name == "zonetransfer"]
    if len(transfer) != 1:
        raise PickupRefused("The download's browser source record has no single [ZoneTransfer] section.")
    hosts = [value for name, value in transfer[0] if name == "hosturl"]
    if len(hosts) != 1 or not hosts[0]:
        raise PickupRefused("The download's browser source record does not name one download address (HostUrl).")
    zones = [value for name, value in transfer[0] if name == "zoneid"]
    zone_id = int(zones[0]) if len(zones) == 1 and re.fullmatch(r"[0-9]{1,3}", zones[0]) else None
    return {"host_url": hosts[0], "zone_id": zone_id}


def valid_release_name(name):
    """The one rule for a released file name Kitguide may open in Downloads and stage under.

    A `.zip` name of at most 200 characters before the extension, without path separators, `:` or the
    Windows-reserved `<>"|?*`, without `..`, surrounding whitespace or a device stem (`CON`, `COM1`, ...),
    and without any non-printing character: every Unicode `C*` category (controls including C1
    `U+0080`-`U+009F`, format characters such as `U+200B`, surrogates, private use, unassigned) and the
    line/paragraph separators `U+2028`/`U+2029` are refused.
    """
    return (isinstance(name, str) and bool(NAME.fullmatch(name)) and ".." not in name and name == name.strip()
            and not any(unicodedata.category(char)[0] == "C" or unicodedata.category(char) in ("Zl", "Zp")
                        for char in name)
            and not RESERVED.fullmatch(name.split(".", 1)[0]))


def expected_path(item, downloads_dir):
    """Row (a): the one path this item may read, `downloads_dir / release_file`, or refuse."""
    from portable_steward.desktop_updates import manual_resume
    try:
        curseforge = isinstance(item, dict) and link(item.get("source"))["provider"] == "curseforge"
    except (StewardError, TypeError, AttributeError):
        curseforge = False
    if not (curseforge and manual_resume(item) == USER_SELECTED_ZIP and item.get("release_sha256") is None
            and type(item.get("release_id")) is int and item["release_id"] > 0):
        raise PickupRefused("This release cannot be picked up from Downloads.")
    name = item.get("release_file")
    if not valid_release_name(name):
        raise PickupRefused("This release's file name cannot be looked up in Downloads.")
    try:
        return safe_path(Path(downloads_dir) / name)
    except StewardError as error:
        raise PickupRefused(str(error)) from None


def _checked_stat(path, item):
    """Rows (b) and (e): lstat the exact file and its exact partial siblings; never list the folder.

    `pickup` runs this before the copy and again after it, so every check here holds on both sides."""
    for suffix in PARTIAL_SUFFIXES:
        try:
            os.lstat(path.with_name(path.name + suffix))
        except FileNotFoundError:
            continue
        except OSError:
            pass
        raise PickupRefused(f"{path.name} is {STILL_DOWNLOADING}.")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise PickupRefused(f"{path.name} is not in your Downloads folder.") from None
    except OSError:
        raise PickupRefused(f"{path.name} in Downloads cannot be read.") from None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
        raise PickupRefused(f"{path.name} in Downloads is a link, not the downloaded file.")
    if stat.S_ISDIR(info.st_mode):
        raise PickupRefused(f"{path.name} in Downloads is a folder, not a ZIP.")
    if not stat.S_ISREG(info.st_mode):
        raise PickupRefused(f"{path.name} in Downloads is not a regular file.")
    if info.st_size == 0:
        raise PickupRefused(f"{path.name} in Downloads is empty.")
    if info.st_size > size_policy.MAX_ARCHIVE_BYTES:
        raise PickupRefused(f"{path.name} in Downloads is larger than {size_policy.archive_limit()}.")
    size = item.get("release_size")
    if type(size) is int and info.st_size != size:
        raise PickupRefused(f"{path.name} in Downloads is not the size CurseForge released.")
    return info


def _same(a, b):
    return (a.st_size, a.st_mtime_ns, a.st_dev, a.st_ino) == (b.st_size, b.st_mtime_ns, b.st_dev, b.st_ino)


def _copy_to_staging(path, before, staged, resolve):
    """Rows (a, exact name) and (f): copy from the opened handle, then confirm through the same handle
    that its identity, size, mtime and exact on-disk name still hold. `pickup` re-checks the path."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise PickupRefused(f"{path.name} is locked or {STILL_DOWNLOADING}.") from None
    hasher, copied = hashlib.sha256(), 0
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not _same(opened, before):
            raise PickupRefused(f"{path.name} changed while reading: {STILL_DOWNLOADING}.")
        if resolve(fd, path) != path.name:
            raise PickupRefused(f"Downloads holds a differently named file, not exactly {path.name}.")
        with os.fdopen(os.dup(fd), "rb") as source, open(staged, "xb") as target:
            while chunk := source.read(1024 * 1024):
                copied += len(chunk)
                if copied > before.st_size:
                    raise PickupRefused(f"{path.name} changed while reading: {STILL_DOWNLOADING}.")
                hasher.update(chunk)
                target.write(chunk)
        if copied != before.st_size or not _same(os.fstat(fd), before):
            raise PickupRefused(f"{path.name} changed while reading: {STILL_DOWNLOADING}.")
        if resolve(fd, path) != path.name:
            raise PickupRefused(f"Downloads holds a differently named file, not exactly {path.name}.")
    finally:
        os.close(fd)
    return hasher.hexdigest()


def staging_safe(path):
    """Row (f2): `path` absolute, with neither it nor any ancestor a symlink, junction or reparse point.

    The one check is `addon_files.safe_path` (lstat of the path and every parent for `S_ISLNK` or
    FILE_ATTRIBUTE_REPARSE_POINT); `os.path.isjunction` is an extra belt where Python has it."""
    try:
        path = safe_path(path)
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction and any(isjunction(part) for part in (path, *path.parents)):
            raise StewardError("junction")
    except (StewardError, OSError):
        raise PickupRefused(STAGING_LINK) from None
    return path


def _real_directory(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT


def make_staging_root(staging_root):
    """Row (f2): check `staging_root` and every ancestor before creating anything, then create each missing
    level alone (never `parents=True`) and re-check the whole chain after each, so no level can be a link
    when the next one is created inside it. Returns the checked absolute root, a real directory."""
    root = staging_safe(staging_root)
    missing, level = [], root
    while not os.path.lexists(level) and level.parent != level:
        missing.append(level)
        level = level.parent
    for level in reversed(missing):
        try:
            level.mkdir()
        except FileExistsError:
            pass
        except OSError:
            raise PickupRefused("Kitguide could not create its staging folder, so nothing was staged.") from None
        staging_safe(level)
    staging_safe(root)
    if not _real_directory(root):
        raise PickupRefused(STAGING_LINK)
    return root


def remove_pickup_folder(folder, staging_root):
    """Row (f2): remove one pickup's own folder, and only when it is a real `pickup-*` directory that is a
    direct child of `staging_root` with no link or reparse point at it or any ancestor. Anything else is
    left exactly as it is (nothing outside Kitguide's staging is ever deleted). True when removed."""
    try:
        root, folder = staging_safe(staging_root), staging_safe(folder)
    except PickupRefused:
        return False
    if folder.parent != root or not folder.name.startswith(PICKUP_PREFIX) or not _real_directory(folder):
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return True


def pickup(item, staging_root, *, downloads_dir=None, read_zone=None, resolve=None):
    """Stage the waiting `item`'s exact released ZIP from Downloads, or raise PickupRefused.

    `staging_root` is Kitguide's own folder. Each pickup creates its own fresh, uniquely named subfolder
    (`tempfile.mkdtemp`) and removes only that one on refusal; the caller owns it afterwards and removes
    only it, through `remove_pickup_folder`. `staging_root`, every ancestor, the folder and the staged file
    are refused when they are (or sit under) a link or reparse point (row f2). Nothing here ever removes or reuses `staging_root` or another pickup's folder. `downloads_dir`, `read_zone` and `resolve` are injectable for tests and resolved at call time.
    """
    path = expected_path(item, downloads_dir if downloads_dir is not None else default_downloads_dir())
    read_zone, resolve = read_zone or read_zone_identifier, resolve or real_name
    before = _checked_stat(path, item)
    text = read_zone(path)
    if text is None:
        raise PickupRefused(f"{path.name} has no browser download record (Zone.Identifier), so Kitguide cannot "
                            "confirm it came from CurseForge.")
    zone = parse_zone(text)
    if not cdn_download_matches(zone["host_url"], item["release_id"], path.name):
        raise PickupRefused(f"{path.name} was not downloaded from this release's CurseForge file address.")
    root = make_staging_root(staging_root)
    # AW-11: the staged copy needs the file's size free on the staging volume before anything is copied
    # (a typed `low_space` StewardError, not a refusal of the file itself). It is held in the shared
    # space ledger while the copy runs, so a transfer running beside it counts it too.
    with Reservation() as held:
        require_space((root, before.st_size, "the ZIP picked up from Downloads"), hold=held)
        return _stage_pickup(path, item, before, text, zone, root, resolve, read_zone, held)


def _stage_pickup(path, item, before, text, zone, root, resolve, read_zone, held):
    try:
        folder = Path(tempfile.mkdtemp(prefix=PICKUP_PREFIX, dir=root))
    except OSError:
        raise PickupRefused("Kitguide could not create its staging folder, so nothing was staged.") from None
    staged = folder / path.name

    def own_folder(*paths):
        # Row (f2): the folder is a real direct child of the checked root, with no link or reparse point
        # at it, the staged file (when given) or any ancestor.
        if staging_safe(folder).parent != root or not _real_directory(folder):
            raise PickupRefused(STAGING_LINK)
        for checked in paths:
            staging_safe(checked)
    try:
        own_folder()  # Before the staged file is opened; `open(staged, "xb")` never follows an existing link.
        sha256 = _copy_to_staging(path, before, staged, resolve)
        held.wrote(before.st_size)  # The copy is on disk; the ledger stops counting it.
        own_folder(staged)
        # Row (f): no pre-copy check is pre-copy only. The same stream (so the same, already matched
        # HostUrl), then every `_checked_stat` check (partial siblings, link/reparse, regular file, size,
        # release_size) and the same identity, size and mtime as before the copy.
        if read_zone(path) != text:
            raise PickupRefused(f"{path.name} changed while reading: {STILL_DOWNLOADING}.")
        if not _same(_checked_stat(path, item), before):
            raise PickupRefused(f"{path.name} changed while reading: {STILL_DOWNLOADING}.")
        try:  # AW-11: only the bounded end records are read; no zipfile index is built here.
            zip_index_bounds(staged)
        except NotZipArchive as error:
            raise PickupRefused(f"{path.name} in Downloads is not a ZIP.") from error
        except StewardError as error:
            raise PickupRefused(f"{path.name} in Downloads cannot be reviewed: {error}") from error
        own_folder(staged)  # Row (f2): still in Kitguide's own real folder when handed over.
    except BaseException:
        remove_pickup_folder(folder, root)
        raise
    return PickupResult(staged, {"source": "downloads", "evidence_class": EVIDENCE_CLASS,
                                 "zone_host_url": zone["host_url"], "zone_id": zone["zone_id"],
                                 "staged_sha256": sha256, "size": before.st_size})
