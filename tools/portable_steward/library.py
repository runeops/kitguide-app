"""Own only explicitly installed addon folders for a user-selected Forever client."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
import csv
import ctypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
from random import SystemRandom
import re
import shutil
import stat
import subprocess
import tempfile
import sys
import threading
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from addon_files import (RESERVED, QUESTIE_DATA_TOCS, LinkedPath, PathUnavailable, StewardError, audit_archive,
                         canonical_path, copy_entry, digest, is_link, location_keys, process_matches, read_json,
                         require_archive_size, safe_path, same_path, write_json)
from addon_labels import display_name
from portable_steward.storage import Reservation, require_space

if __name__ == "library":  # Compatibility for older standalone entry points.
    sys.modules.setdefault("portable_steward.library", sys.modules[__name__])


# Processes that block addon writes: the game itself and competing addon managers.
# Battle.net, its Agent and Helper do not read or write Interface\AddOns, so they may stay open.
WOW_PROCESSES = {"wow.exe", "wow-64.exe", "wowclassic.exe", "wowclassic-64.exe"}
GAME_PROCESSES = WOW_PROCESSES | {"wowup.exe", "wowup-cf.exe", "curseforge.exe", "instawow.exe"}
TOKEN = re.compile(r"[0-9a-f]{32}")
HASH = re.compile(r"[0-9a-f]{64}")
FOREVER_TYPES = {"camelot", "mainline"}
COMPLETED_LIMIT = 25


def require(condition, message, *, issue_kind=None):
    if not condition:
        raise StewardError(message, issue_kind=issue_kind)


@contextmanager
def typed_issue(kind):
    """AW-12: a reviewed Undo blocker always names its cause; an untyped refusal inside takes `kind`."""
    try:
        yield
    except StewardError as error:
        if error.issue_kind is None:
            error.issue_kind = kind
        raise


def windows_query(script, **environment):
    response = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, **environment}, capture_output=True, encoding="utf-8",
        errors="replace", timeout=35, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    require(response.returncode == 0, "Windows could not verify the game or running processes.")
    return response.stdout.strip()


@dataclass(frozen=True)
class Game:
    root: Path
    version: str
    # KG-01c: the folder as it was selected, before canonicalization (Game.find): the spelling desktop.json saves,
    # the as-selected library key Library looks at first (KG-01e moves that collection to the canonical key and
    # leaves a tombstone there), and the one a desktop update job may be recorded under
    # (desktop_updates.is_job_target). Never compared as an installation and never a write target.
    selected: str | None = field(default=None, compare=False, repr=False)

    @property
    def addons(self):
        return self.root / "Interface" / "AddOns"

    @property
    def interface(self):
        major, minor, patch, _ = map(int, self.version.split("."))
        return str(major * 10000 + minor * 100 + patch)

    @classmethod
    def find(cls, location):
        # KG-01c: canonical_path refuses a relative, traversing or linked selection on the spelling given before
        # anything is resolved, then expands it (8.3, case): root, AddOns and Wow.exe have one spelling for every
        # compare, lock, library key and record. A folder that does not exist keeps its checked spelling, so the
        # message below still asks for the right folder.
        try:
            root = canonical_path(location, must_exist=False)
            chose_forever = root.name.casefold() == "_forever_"  # After expansion: an 8.3 leaf names it too.
            if not chose_forever:
                root = canonical_path(root / "_forever_", must_exist=False)
        except PathUnavailable as error:  # Not even a drive to start from.
            raise StewardError("Choose the World of Warcraft folder or its _forever_ folder.") from error
        # The pre-KG-01c spelling: the library key and desktop.json keep it. A leaf that is only an alias of
        # _forever_ (8.3) was never accepted before KG-01c, so no collection is keyed by it: it takes the canonical
        # root, never "<alias>/_forever_" (a folder that does not exist, which would fail after a restart).
        selected = safe_path(location)
        if selected.name.casefold() != "_forever_":
            selected = root if chose_forever else selected / "_forever_"
        executable = safe_path(root / "Wow.exe")
        info = safe_path(root.parent / ".build.info")
        require(executable.is_file() and info.is_file(),
                "Choose the World of Warcraft folder or its _forever_ folder.")
        with info.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream, delimiter="|")
            rows.fieldnames = [field.split("!", 1)[0] for field in rows.fieldnames or []]
            builds = {row.get("Version") for row in rows
                      if row.get("Product") == "wowf" and row.get("Active") == "1"}
        version = windows_query(
            '[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
            '(Get-Item -LiteralPath $env:STEWARD_GAME_EXE -ErrorAction Stop).VersionInfo.FileVersion',
            STEWARD_GAME_EXE=str(executable),
        )
        match = re.search(r"\b\d+\.\d+\.\d+\.\d+\b", version)
        require(match and match[0] in builds,
                "The installed executable and Battle.net metadata must agree on an active WoW Forever build.")
        game = cls(root, match[0], str(selected))
        addons = safe_path(game.addons)
        require(not addons.exists() or addons.is_dir(), "The AddOns location is not a folder.")
        return game

    def same_installation(self, other):
        """KG-01c: the same build of the same installation, whichever spelling either Game was built from
        (Game.find is canonical; the dashboard builds its Game from the session's recorded spelling)."""
        if self == other:
            return True
        if not isinstance(other, Game) or self.version != other.version:
            return False
        try:
            return same_path(self.root, other.root)
        except StewardError:
            return False

    def require_closed(self):
        raw = windows_query(
            '[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
            '@(Get-CimInstance Win32_Process -ErrorAction Stop | '
            'Select-Object Name,ExecutablePath) | ConvertTo-Json -Compress'
        )
        rows = json.loads(raw or "[]")
        rows = [rows] if isinstance(rows, dict) else rows
        # KG-01c: the root in every spelling (as selected and canonical; a linked root is refused here) against
        # each ExecutablePath as reported and expanded, so an 8.3 spelling on either side cannot hide a process.
        # A path Windows cannot expand is located by its nearest ancestor that opens; it blocks when it may be a
        # short alias (`~`) or nothing on it opens. Named processes block with or without a path.
        roots = location_keys(self.root)
        running = {row["Name"] for row in rows if row["Name"].casefold() in GAME_PROCESSES
                   or process_matches(row.get("ExecutablePath"), roots=roots)}
        if running:
            error = StewardError("Exit WoW and other addon managers first. Open: " + ", ".join(sorted(running)),
                                 issue_kind="game_open")
            # Whether WoW itself is one of the blockers, so callers never parse process names from the message.
            error.game_running = any(name.casefold() in WOW_PROCESSES for name in running)
            raise error


def ordinary_tree(folder):
    """Hash files without following links or accepting shared hard links."""
    folder = safe_path(folder)
    if not folder.exists():
        return None
    entries = {item.relative_to(folder).as_posix(): digest(item) for item, _ in ordinary_files(folder)}
    return sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def unchanged(folder, identity):
    """Whether `folder` is an ordinary, unlinked folder with exactly this reviewed identity."""
    try:
        return identity is not None and not is_link(folder) and ordinary_tree(folder) == identity
    except (StewardError, OSError):
        return False


def ordinary_files(folder):
    require(folder.is_dir(), f"{folder.name} is not an ordinary addon folder.")
    stack = [folder]
    while stack:
        for item in stack.pop().iterdir():
            info = item.lstat()
            require(not item.is_symlink() and not getattr(info, "st_file_attributes", 0) & 0x400,
                    f"{folder.name} contains a linked file or folder.")
            if item.is_dir():
                stack.append(item)
            else:
                require(item.is_file() and info.st_nlink == 1, f"{folder.name} contains a nonordinary file.")
                yield item, info.st_size


class TocHeaderCache:
    """Bounded reuse of parsed TOC *header metadata* only.

    A hit means the selected TOC path, size, modification time and file id still
    match a header already read. It says nothing about any other addon file and
    is never file-integrity or receipt evidence; those checks stay separate.
    """

    def __init__(self, limit=2048):
        self.limit = limit
        self.entries = {}

    def clear(self):
        self.entries.clear()

    def lookup(self, folder, toc, token):
        entry = self.entries.get(folder)
        if entry is not None and entry[0] == (toc, token):
            return dict(entry[1])
        return None

    def store(self, folder, toc, token, values):
        self.entries.pop(folder, None)
        if len(self.entries) >= self.limit:
            self.entries.pop(next(iter(self.entries)))
        self.entries[folder] = ((toc, token), dict(values))

    def forget(self, folder):
        self.entries.pop(folder, None)


def toc_fields(folder, interface, *, cache=None):
    if cache is None:
        toc = selected_toc(folder)
        if toc is None or is_link(toc) or not toc.is_file():
            return {}, False
        return toc_result(read_toc_header(toc), interface)
    key = os.path.normcase(os.path.abspath(folder))

    def refuse():
        cache.forget(key)
        return {}, False

    # A linked or unusable folder is rejected before it is enumerated, opened or cached.
    if is_link(folder):
        return refuse()
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode):
            return refuse()
        toc = selected_toc(folder)
    except OSError:
        return refuse()
    if toc is None or is_link(toc):
        return refuse()
    token = toc_token(toc)
    if token is None:
        return refuse()
    values = cache.lookup(key, str(toc), token)
    if values is None:
        try:
            with open_toc(toc) as stream:
                opened = os.fstat(stream.fileno())
                values = parse_toc_header(stream)
        except OSError:
            return refuse()
        # Never keep or return a header whose path became a link, vanished, or is no
        # longer the regular file inspected above, or that was read from a different
        # file than the one inspected (even if the path was swapped back afterwards).
        if (is_link(toc) or toc_token(toc) != token or not stat.S_ISREG(opened.st_mode)
                or (opened.st_size, opened.st_mtime_ns, opened.st_dev, opened.st_ino) != token):
            return refuse()
        cache.store(key, str(toc), token, values)
    return toc_result(values, interface)


def selected_toc(folder):
    candidates = {path.name.casefold(): path for path in folder.glob("*.toc")}
    order = [f"{folder.name}{suffix}.toc".casefold()
             for suffix in ("_Camelot", "_Forever", "_Mainline", "", "_Vanilla")]
    return next((candidates[name] for name in order if name in candidates), None)


def toc_token(toc):
    """Identity of a regular, non-link TOC file, or None."""
    try:
        info = toc.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        return None
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def open_toc(toc):
    """Open a TOC for reading without following a final link."""
    if os.name == "nt":
        return open_toc_windows(toc)
    descriptor = os.open(toc, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        return os.fdopen(descriptor, encoding="utf-8-sig", errors="replace")
    except BaseException:
        os.close(descriptor)
        raise


# Windows has no O_NOFOLLOW; CreateFileW with FILE_FLAG_OPEN_REPARSE_POINT opens a
# final link (symlink or junction) itself instead of its target.
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ_WRITE_DELETE = 0x00000007
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class HandleInformation(ctypes.Structure):
    """BY_HANDLE_FILE_INFORMATION; only ``attributes`` is inspected."""
    _fields_ = [("attributes", ctypes.c_uint32), ("times", ctypes.c_uint32 * 6),
                ("volume_serial", ctypes.c_uint32), ("size_high", ctypes.c_uint32),
                ("size_low", ctypes.c_uint32), ("links", ctypes.c_uint32),
                ("index_high", ctypes.c_uint32), ("index_low", ctypes.c_uint32)]


def windows_kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.GetFileInformationByHandle.argtypes = (ctypes.c_void_p, ctypes.POINTER(HandleInformation))
    kernel.GetFileInformationByHandle.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel.CloseHandle.restype = ctypes.c_int
    return kernel


def create_file(kernel, path, flags):
    """Open an existing file for reading with CreateFileW; ``flags`` is dwFlagsAndAttributes."""
    handle = kernel.CreateFileW(str(path), _GENERIC_READ, _FILE_SHARE_READ_WRITE_DELETE, None,
                                _OPEN_EXISTING, flags, None)
    if handle is None or handle == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def open_toc_windows(toc):
    """Open the TOC entry itself and refuse it, unread, if the handle is a link or directory."""
    kernel = windows_kernel()
    handle = create_file(kernel, toc, FILE_FLAG_OPEN_REPARSE_POINT)
    try:
        info = HandleInformation()
        if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & (_FILE_ATTRIBUTE_DIRECTORY | _FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError(errno.ELOOP, "TOC is a link or not an ordinary file", str(toc))
        import msvcrt

        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    try:
        return os.fdopen(descriptor, encoding="utf-8-sig", errors="replace")
    except BaseException:
        os.close(descriptor)  # the descriptor now owns the handle
        raise


def read_toc_header(toc):
    with toc.open(encoding="utf-8-sig", errors="replace") as stream:
        return parse_toc_header(stream)


def parse_toc_header(stream):
    values = {}
    # Some Forever databases encode megabytes of data after the TOC header.
    # Only bounded header metadata is relevant to discovery and compatibility.
    for line in stream.read(65536).splitlines():
        if match := re.match(r"##\s*([^:]+):\s*(.*)", line):
            key, value = match[1].strip().lower(), match[2].strip()
            if len(value) > 8192:
                continue
            inline = {rule.lower(): words(args) for rule, args in re.findall(
                r"\[(AllowLoadGameType|ExcludeLoadGameType)\s+([^\]]+)\]", value, flags=re.I)}
            if permitted(inline.get("allowloadgametype", set()), inline.get("excludeloadgametype", set())):
                values[key] = value.split("[", 1)[0].rstrip() if inline else value
    return values


def toc_result(values, interface):
    allow = words(values.get("allowloadgametype", ""))
    exclude = words(values.get("excludeloadgametype", ""))
    interfaces = values.get("interface-camelot", values.get("interface", ""))
    return values, permitted(allow, exclude) and interface in words(interfaces)


def words(value):
    return set(re.findall(r"[^,\s]+", value.lower()))


def permitted(allow, exclude):
    return (not allow or bool(allow & FOREVER_TYPES)) and not exclude & FOREVER_TYPES


def required(fields):
    return words(fields.get("dependencies", "")) | words(fields.get("requireddeps", ""))


def built_in(name):
    """Blizzard_* modules ship inside the game client, not in Interface\\AddOns."""
    return name.casefold().startswith("blizzard_")


def valid_folders(folders):
    return isinstance(folders, dict) and all(
        isinstance(name, str) and name and name not in (".", "..") and name.rstrip(" .") == name
        and not re.search(r'[<>:"/\\|?*\x00-\x1f]', name) and name.split(".")[0].casefold() not in RESERVED
        and isinstance(value, str) and HASH.fullmatch(value)
        for name, value in folders.items()
    ) and len(folders) == len({name.casefold() for name in folders})


def valid_packages(packages):
    return isinstance(packages, dict) and all(
        isinstance(key, str) and TOKEN.fullmatch(key) and isinstance(row, dict)
        and valid_folders(row.get("folders"))
        and all(isinstance(row.get(field), str) for field in ("name", "source", "version"))
        for key, row in packages.items()
    )


def recovery_datetime(value):
    if isinstance(value, str):
        try:
            if datetime.fromisoformat(value).tzinfo is not None:
                return value
        except ValueError:
            pass
    return None


def unpack(archive, audit, destination, reserved=None):
    """Extract a reviewed archive into a new folder outside the game, counting every byte written.

    AW-11: each entry must yield exactly its declared size, and the total may not exceed the reviewed
    `expanded_bytes`. Otherwise (or on any damaged entry) the staged folder is removed and a typed
    `invalid_archive` StewardError is raised; nothing is ever written to the game folder here.
    `reserved` (a storage.Reservation held for this unpack) is told the bytes written after each entry,
    so the shared space ledger stops counting them once they are on disk.
    """
    destination.mkdir()
    wrapper = bool(audit["wrapper_to_strip"])
    reviewed = audit["expanded_bytes"]
    written = 0
    try:
        with ZipFile(archive) as bundle:
            for entry in bundle.infolist():
                if entry.is_dir():
                    continue
                parts = entry.filename.replace("\\", "/").split("/")[wrapper:]
                if parts[0] in audit.get("omitted_folders", []):
                    continue
                if written + entry.file_size > reviewed:
                    raise StewardError("The ZIP expands beyond the size that was reviewed. Inspect it again.",
                                       issue_kind="invalid_archive")
                output = destination.joinpath(*parts)
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("xb") as sink:
                    written += copy_entry(bundle, entry, sink.write)
                if reserved is not None:
                    reserved.wrote(written)
    except BaseException as error:
        shutil.rmtree(destination, ignore_errors=True)
        if isinstance(error, BadZipFile):
            raise StewardError("The ZIP could not be read. Inspect it again.", issue_kind="invalid_archive") from error
        raise


def refuse_links(path):
    """Never follow a junction or link inside a folder owned by a transaction (checked before deleting)."""
    pending = [path]
    while pending:
        for item in pending.pop().iterdir():
            require(not is_link(item), "A recovery folder contains a link. Leave it for manual inspection.")
            if item.is_dir():
                pending.append(item)


def discard_tree(path, parent, pattern):
    path = safe_path(path)
    require(path.parent == safe_path(parent) and re.fullmatch(pattern, path.name), "Unexpected cleanup path.")
    if path.exists():
        refuse_links(path)
        shutil.rmtree(path)


# AW-11: a change workspace is Interface/.steward-<token>. Its ownership marker is written before any
# content and deleted last, so a workspace whose deletion was cut short still proves who made it.
WORKSPACE = r"\.steward-[0-9a-f]{32}"
WORKSPACE_MARKER = "addonwell-workspace.json"


def discard_workspace(path, interface):
    """discard_tree's rules for a change workspace (a direct child of Interface named by WORKSPACE,
    no link at it, above it or anywhere inside it), deleting its ownership marker last."""
    path = safe_path(path)
    require(path.parent == safe_path(interface) and re.fullmatch(WORKSPACE, path.name), "Unexpected cleanup path.")
    if not path.exists():
        return
    refuse_links(path)
    for item in sorted(path.iterdir()):
        if item.name != WORKSPACE_MARKER:
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    (path / WORKSPACE_MARKER).unlink(missing_ok=True)
    path.rmdir()


class UpdateJobBusy(StewardError):
    """A different update job already has the installation lease."""


@contextmanager
def exclusive(home, *, filename="writer.lock"):
    import msvcrt

    home.mkdir(parents=True, exist_ok=True)
    with safe_path(home / filename).open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if filename == "update-job.lock":
                if error.errno == errno.EACCES:
                    raise UpdateJobBusy("Another update is running for this installation") from error
                raise
            raise StewardError("Steward is already open for this Windows account.") from error
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def installation_identity(root):
    """KG-01c: the spelling that identifies an installation in lock keys: canonical_path of its root
    (links refused on the spelling given, then 8.3 and case expanded). The root as given when it cannot be
    canonicalized now (missing, e.g. an unplugged drive; or linked, which every writer refuses on its own), so a
    path is never followed through a link and an unavailable game still finds its own lock."""
    try:
        return canonical_path(root)
    except StewardError:
        return Path(root)


_SAFE_PATH_LINKED = "Link or Windows reparse point requires a separate reviewed workflow: "


def _refused_link(error, checked):
    """KG-01h: the link safe_path refused while checking `checked`. Taken from its message while that keeps its fixed
    prefix; otherwise found again the way safe_path walks (the path itself, then each ancestor), else `checked`."""
    message = str(error)
    if message.startswith(_SAFE_PATH_LINKED):
        return message[len(_SAFE_PATH_LINKED):]
    path = Path(os.path.abspath(checked))
    for part in (path, *path.parents):
        try:
            if is_link(part):
                return str(part)
        except OSError:
            break
    return str(path)


def _linked_lock_home(error, *, home=None, candidate=None):
    """KG-01g: the one friendly refusal for a lock home (or the temporary folder it will be in) behind a link."""
    link = _refused_link(error, home if home is not None else candidate)
    if home is not None:
        where = f"Kitguide keeps small lock files in {home}. That folder is behind a link or junction"
    else:
        where = f"Kitguide keeps small lock files in your temporary folder; {candidate} is behind a link or junction"
    return LinkedPath(f"{where} ({link}), so Kitguide will not write there. Nothing was changed. Fix or remove the "
                      "link, then reopen Kitguide.")


# KG-01h: tempfile._bin_openflags (read-write, as Python's probe opens; a folder granting write but not read fails it).
_PROBE_FLAGS = (os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_BINARY", 0))
_PROBE_NAME_CHARACTERS = "abcdefghijklmnopqrstuvwxyz0123456789_"  # tempfile._RandomNameSequence's: 8 per name.
_probe_names = SystemRandom()


def _probe_temp_candidate(candidate):
    """Whether a file can be created, written and deleted in `candidate`, as tempfile._get_default_tempdir tests it."""
    for _attempt in range(100):  # Python tries a few random names per folder too.
        # KG-01h: as short as Python's name, so a candidate near MAX_PATH passes or fails as it does in Python.
        filename = os.path.join(candidate, "".join(_probe_names.choices(_PROBE_NAME_CHARACTERS, k=8)))
        try:
            fd = os.open(filename, _PROBE_FLAGS, 0o600)
            try:
                try:
                    os.write(fd, b"blat")
                finally:
                    os.close(fd)
            finally:
                os.unlink(filename)
            return True
        except FileExistsError:
            pass
        except PermissionError:
            # Windows reports a folder of that name as a permission error; Python tries another name then.
            if not (os.name == "nt" and os.path.isdir(candidate) and os.access(candidate, os.W_OK)):
                return False
        except OSError:
            return False
    return False


def _temp_root():
    """KG-01g: the temporary folder for the lock homes. The first tempfile.gettempdir() of a process probes its
    candidates in order (TMPDIR, TEMP, TMP, the OS folders, the current folder) by creating, writing and deleting a
    file in each until one works, without a link check, and a probe can fail in a writable folder (a full disk) and
    move on. So Kitguide runs that probe itself, in the same order: each candidate is link-checked right before it is
    probed (a link refuses before anything is created in it), a candidate never reached is never checked or refused,
    and the folder found becomes tempfile.tempdir, so Python's own probe never runs afterwards. _lock_home's
    whole-path check then covers it. KG-01h: an already-set tempfile.tempdir (str or bytes) is returned through
    os.fsdecode, as gettempdir() returns it. Only os.* and safe_path run under tempfile's once-lock: it is not
    reentrant, so calling into tempfile there would deadlock."""
    if tempfile.tempdir is not None:
        return os.fsdecode(tempfile.tempdir)
    candidates = None
    listed = getattr(tempfile, "_candidate_tempdir_list", None)  # Private; fall back to the variables it reads first.
    if callable(listed):
        try:
            candidates = list(listed())
        except (OSError, TypeError, ValueError, AttributeError):
            candidates = None
    if candidates is None:
        candidates = [os.environ[name] for name in ("TMPDIR", "TEMP", "TMP") if os.environ.get(name)]
    once = getattr(tempfile, "_once_lock", None)  # Python's gettempdir() waits on it while a probe runs.
    with once if once is not None else nullcontext():
        if tempfile.tempdir is not None:
            return os.fsdecode(tempfile.tempdir)
        for candidate in candidates:
            if candidate != os.curdir:  # Spelled as the probe spells it.
                candidate = os.path.abspath(candidate)
            try:
                safe_path(candidate)
            except LinkedPath as error:
                raise _linked_lock_home(error, candidate=os.path.abspath(candidate)) from error
            except OSError:
                continue  # Not checkable (below a file, unreadable), so not probed: nothing is written there.
            if _probe_temp_candidate(candidate):
                tempfile.tempdir = candidate  # As Python does after its own probe.
                return candidate
        raise FileNotFoundError(errno.ENOENT, f"No usable temporary directory found in {candidates}")


def _lock_home(spelling):
    # KG-01g: every lock home is link-checked here, whole path (TEMP and its ancestors too), before exclusive()
    # creates any of it; otherwise its missing parts would be made inside a link's target (a WoW folder).
    target = os.path.normcase(os.path.abspath(spelling))
    home = Path(_temp_root()) / "Addonwell-installation-locks" / sha256(target.encode()).hexdigest()
    try:
        return safe_path(home)
    except LinkedPath as error:
        raise _linked_lock_home(error, home=home) from error


def installation_lock_home(game):
    # KG-01c: keyed by installation_identity, so every spelling of one installation shares one lock home. Lock
    # files carry no state, so nothing is migrated; see _lock_homes for the older spellings' homes.
    return _lock_home(installation_identity(game.root))


def _lock_homes(game):
    """The canonical lock home first, then the homes an Addonwell from before KG-01c would use for this Game's
    own spellings (as given, and as selected), so a writer still running an older build is excluded too."""
    homes = [installation_lock_home(game)]
    for spelling in (game.root, getattr(game, "selected", None)):  # Any object with a root (tests, older callers).
        home = _lock_home(spelling) if spelling is not None else None
        if home is not None and home not in homes:
            homes.append(home)
    return homes


# KG-01e: the writer-lock homes this thread holds right now (installation_lock_home of each guarded Game). Library.read()
# moves a collection to its canonical key only while the calling thread holds that installation's writer lock; a
# reader without it, or another thread of the same process, never stamps, copies or moves anything.
_writer_locks = threading.local()


@contextmanager
def _exclusive_all(game, filename="writer.lock"):
    with ExitStack() as stack:
        for home in _lock_homes(game):
            stack.enter_context(exclusive(home, filename=filename))
        if filename != "writer.lock":
            yield
            return
        held = _writer_locks.__dict__.setdefault("homes", [])
        held.append(installation_lock_home(game))
        try:
            yield
        finally:
            held.pop()


def writer_lock_held(game):
    """KG-01e: whether this thread holds the installation writer lock (installation_guard) for `game`."""
    try:
        return installation_lock_home(game) in getattr(_writer_locks, "homes", ())
    except (StewardError, OSError, ValueError, TypeError, AttributeError):
        return False


def installation_guard(game):
    """Both interfaces share a nonblocking write lock for the selected game."""
    return _exclusive_all(game)


def update_job_guard(game):
    """Reserve the entire update while allowing its own writer transactions."""
    return _exclusive_all(game, filename="update-job.lock")


# KG-01f: the per-collection sibling lock. One installation has one collection, so the lock is per installation:
# a file in its canonical lock home (installation_lock_home, beside writer.lock), shared by every spelling and never
# inside libraries/. Every sibling writer binds its path under it (Library.sibling), and the mover holds it for the
# whole move (Library._sibling_locks), so a writer that holds it sees nothing move, and a mover that finds it busy
# moves nothing now. Lock order (every lock is nonblocking, so contention refuses rather than waits):
# update-job.lock -> writer.lock (installation_guard) -> siblings.lock -> the source's `.features.lock` -> the
# source's `.change-history.lock`. A writer holding siblings.lock never takes writer.lock and never calls read().
SIBLING_LOCK = "siblings.lock"
SIBLING_BUSY = ("Another Kitguide window is saving or moving this game folder's collection files right now. Nothing "
                "was saved. Try again in a moment.")
SIBLING_MOVED = ("This game folder's Kitguide collection was moved while this was being saved. Nothing was saved. "
                 "Try again.")


class SiblingBusy(StewardError):
    """KG-01f: the sibling lock is held by another writer or by a move (not a hold)."""


@contextmanager
def sibling_guard(game):
    """KG-01f: hold the sibling lock of `game`'s collection, or raise SiblingBusy at once."""
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive(installation_lock_home(game), filename=SIBLING_LOCK))
        except LinkedPath:
            raise  # KG-01g: a linked lock home is refused as a link, never reported as busy.
        except (StewardError, OSError) as error:
            raise SiblingBusy(SIBLING_BUSY) from error
        yield


def library_key(spelling):
    return sha256(str(spelling).casefold().encode()).hexdigest()


# KG-01e: library re-key migration. One collection per installation, under the key of its canonical root.
#
# Siblings: every file the code keeps beside a collection `<key>.json` as `library.file.with_suffix(suffix)`.
# Derived from the code (tests/test_kg01e_library_rekey.py scans tools/ for `.file.with_suffix(` and checks this
# list): `.protected.json` (Library.protected_folders), `.sources.json` (discovery.py), `.features.json`
# (desktop_bridge.py, feature_preferences.py, project_store.py), `.updates.json` (desktop_bridge.py,
# project_store.py), `.last-update.json` (desktop_bridge.py) and `.change-history.json` (change_history.py). The
# collection itself (`.json`) is copied last. Lock files carry no state and are not migrated or moved:
# `<key>.features.lock` (feature_plan.locked) and the `<key>.change-history.lock` folder (ChangeHistory.record via
# exclusive()); both stay where they are, beside the tombstone.
# KG-01f: every write of a sibling binds its path with Library.sibling(suffix) (under the sibling lock, re-located;
# tests/test_kg01f_sibling_lock.py derives the writers from the code and fails on a write outside it). Readers may
# keep `library.file.with_suffix(suffix)`; Library.relocate() refreshes `file` first where a read feeds a later save.
LIBRARY_SIBLINGS = (".protected.json", ".sources.json", ".features.json", ".updates.json", ".last-update.json",
                    ".change-history.json")
EPHEMERAL_SIBLINGS = (".features.lock", ".change-history.lock")
MIGRATED_SUFFIXES = LIBRARY_SIBLINGS + (".json",)  # `<key>.json`.with_suffix(".json") is the collection itself.
MIGRATION_SUFFIX = ".migration.json"
MIGRATION_KIND = "kitguide-library-migration"
MIGRATION_STATES = ("planned", "switched", "tombstoned", "done")
TOMBSTONE_SCHEMA = 2
COLLECTION_NAME = re.compile(r"[0-9a-f]{64}\.json")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def _fsync_directory(folder):
    """Flush a directory's entries (a create, replace or rename in it) to disk.

    POSIX only: Windows cannot open a directory with os.open. There NTFS journals the rename itself, and its
    durability across a power cut is not claimed (see durable_write_bytes)."""
    if os.name == "nt":
        return
    descriptor = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def durable_write_bytes(path, data):
    """KG-01e: write `data` to `path` so it is on disk before this returns.

    addon_files.write_json replaces atomically but never fsyncs; it is unchanged. The migration's marker,
    stamps, copies and tombstone use this instead: a temporary name in the same folder, flushed and fsynced,
    os.replace onto `path`, then the folder fsynced (POSIX). An interrupted write leaves the old file or the new
    one, never a partial one; the temporary file is removed if the write fails before the replace."""
    path = safe_path(path)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    _fsync_directory(path.parent)


def json_bytes(value):
    """The bytes addon_files.write_json writes for `value`."""
    return (json.dumps(value, indent=2) + "\n").encode("utf-8")


def durable_write_json(path, value):
    durable_write_bytes(path, json_bytes(value))


def _read_bytes(path):
    """A regular, unlinked file's bytes, or None when nothing is there."""
    path = safe_path(path)
    if not os.path.lexists(path):
        return None
    require(path.is_file() and path.stat().st_nlink == 1, f"{path.name} is not an ordinary file.")
    return path.read_bytes()


def collection_problem(data):
    """Why read() refuses `data` as a collection, or None when it accepts it (Library.read and collection_view)."""
    if not (isinstance(data, dict) and data.get("schema") == 1 and "pending" in data
            and isinstance(data.get("packages"), dict)):
        return "The local addon library is unreadable."
    if not valid_packages(data["packages"]):
        return "The library contains an invalid addon record. Game files are held."
    pending = data.get("pending")
    if not (pending is None or (
            isinstance(pending, dict) and isinstance(pending.get("token"), str)
            and TOKEN.fullmatch(pending["token"]) and all(valid_folders(pending.get(k)) for k in ("before", "after")))):
        return "The library contains an invalid recovery record. Game files are held."
    return None


def collection_view(path):
    """KG-01e: ("absent" | "collection" | "tombstone" | "unreadable", data) for a `libraries/<key>.json` file.

    A collection is exactly what read() accepts (collection_problem: schema 1, valid `packages`, a valid or absent
    `pending` recovery); extra keys such as the `installation` stamp are allowed. Anything read() would refuse is
    unreadable here too, so it is never stamped, copied, moved or tombstoned (M1). A tombstone is schema 2 with
    `moved_to` naming another collection file."""
    try:
        path = safe_path(path)
        if not os.path.lexists(path):
            return "absent", None
        data = read_json(path)
    except (OSError, ValueError, StewardError):
        return "unreadable", None
    if collection_problem(data) is None:
        return "collection", data
    if (isinstance(data, dict) and data.get("schema") == TOMBSTONE_SCHEMA and isinstance(data.get("moved_to"), str)
            and COLLECTION_NAME.fullmatch(data["moved_to"])):
        return "tombstone", data
    return "unreadable", None


def unstamped(data):
    """A collection's content without its installation stamp: what M4 compares."""
    return {key: value for key, value in data.items() if key != "installation"}


@dataclass
class Located:
    """KG-01e: where this installation's collection is right now (Library._locate, read only).

    `file` is the collection to read and write (the truth); `target` the canonical-key file; `canon` the canonical
    root (None when it cannot be canonicalized now: nothing is stamped or moved); `marker` an unfinished migration;
    `sources` the collection files of this installation still to be moved to `target`; `conflict` the message that
    holds the game files when two of them differ (M4)."""
    file: Path
    selected: Path
    target: Path
    canon: str | None
    marker: dict | None = None
    sources: list = field(default_factory=list)
    conflict: str | None = None


class Library:
    def __init__(self, home, game):
        self.home = safe_path(home)
        self.game = game
        self.workspace_notices = []  # AW-11: change workspaces the last sweep left in place, and why
        self.migration_notice = None  # KG-01e: why the last attempt to move this collection stopped, if it did
        # KG-01e: the collection is found from content (Library._locate): the as-selected key (Game.selected, else
        # the root as given; desktop.json saves that spelling), a tombstone there followed to where it moved, an
        # unfinished migration's marker, or the canonical key. Under the writer lock, read() stamps and moves it to
        # the canonical key. A hold found here is reported by read(); constructing never fails on it.
        self.file = self._selected_file()
        try:
            self.file = self._locate().file
        except (StewardError, OSError, ValueError, TypeError, AttributeError):
            pass

    def _selected_file(self):
        """The pre-KG-01e library file: keyed by the folder as it was selected, else the root as given."""
        return self._library_file(getattr(self.game, "selected", None) or self.game.root)

    def _library_file(self, spelling):
        return safe_path(self.home / "libraries" / f"{library_key(spelling)}.json")

    # --- KG-01e: locating the collection (read only) -----------------------------------------------------------

    def _canonical_root(self):
        try:
            return str(canonical_path(self.game.root))
        except (StewardError, OSError, ValueError, TypeError):
            return None

    def _stamped_ours(self, data):
        stamp = data.get("installation") if isinstance(data, dict) else None
        return isinstance(stamp, str) and bool(stamp) and self.same_game(stamp)

    def _ours(self, path, view=None):
        """Rule T's proof (re-plan 2, review 6): `path` is a collection read() accepts and it is stamped for this
        installation. `view` is collection_view(path) when the caller already read it."""
        kind, data = view if view is not None else collection_view(path)
        return kind == "collection" and self._stamped_ours(data)

    def _marker(self, target):
        """The unfinished migration recorded beside `target`, or None. An unreadable or foreign one holds."""
        path = target.with_suffix(MIGRATION_SUFFIX)
        if not os.path.lexists(path):
            return None
        try:
            data = read_json(safe_path(path))
        except (OSError, ValueError, StewardError):
            data = None
        files = data.get("files") if isinstance(data, dict) else None
        # Every field the move reads is checked here, so a damaged marker gives this hold, never a KeyError or
        # TypeError later (Library.__init__ does not catch those): `retired` is exactly this move's folder,
        # `installation` is the canonical root `to` is keyed by, and each row has its copy flag and digests.
        valid = (isinstance(data, dict) and data.get("schema") == 1 and data.get("kind") == MIGRATION_KIND
                 and isinstance(data.get("id"), str) and TOKEN.fullmatch(data["id"])
                 and data.get("to") == target.name and isinstance(data.get("from"), str)
                 and COLLECTION_NAME.fullmatch(data["from"]) and data["from"] != target.name
                 and data.get("retired") == f"retired/{Path(data['from']).stem}-{data['id']}"
                 and isinstance(data.get("installation"), str) and data["installation"] != ""
                 and f"{library_key(data['installation'])}.json" == target.name
                 and data.get("state") in MIGRATION_STATES and isinstance(files, list)
                 and all(self._valid_marker_row(row) for row in files)
                 and len({row["suffix"] for row in files}) == len(files)
                 and ".json" in {row["suffix"] for row in files})  # _plan always writes the collection's own row.
        require(valid, f"An unfinished move of this game folder's Kitguide collection is recorded in {path.name} in "
                f"{path.parent}, and that record cannot be read. Game files are held. Move that file away only "
                "after checking both collection files it names, then reopen Kitguide.",
                issue_kind="installation_changed")
        return data

    @staticmethod
    def _valid_marker_row(row):
        """A marker's file row as _plan writes it: a migrated suffix, a boolean `copy`, the source and write digests,
        and a replace digest or null."""
        def digest(value):
            return isinstance(value, str) and SHA256_HEX.fullmatch(value) is not None

        return (isinstance(row, dict) and row.get("suffix") in MIGRATED_SUFFIXES and isinstance(row.get("copy"), bool)
                and digest(row.get("source_sha256")) and digest(row.get("write_sha256"))
                and "replace_sha256" in row and (row["replace_sha256"] is None or digest(row["replace_sha256"])))

    def _locate(self):
        """KG-01e: find this installation's collection from content. Reads only; raises the holds.

        Ownership is read from the `installation` stamp, never guessed from a spelling. Ours are: the as-selected
        file and the canonical-key file (by their keys), and any other `libraries/<64 hex>.json` collection whose
        stamp is this installation (same_game). Unstamped files under other keys are never ours (R2 still holds
        on them while they record a recovery). The truth is, in order: the source of an unfinished migration
        until it is `switched`, then its target; the as-selected file, or where its tombstone points; the
        canonical-key file; a stamped file of ours. Every other collection of ours must have the same content
        apart from the stamp (M4); a difference holds and nothing is merged.

        Rule T (re-plan 2, review 6): with no marker, each tombstone that is the as-selected file, or whose
        `moved_to` is the canonical-key file, is a claim on the file it names. The tombstone is the receipt that
        this collection was moved there, and a move only ever writes a stamped collection, so the stamp is the
        proof: every claimed file must be a collection read() accepts and stamped for this installation, or this
        holds (installation_changed). The check runs after the scan and before the truth is chosen, so every
        spelling (as-selected, canonical, a third one never used) holds the same way, and nothing (not even the
        stamp, _stamp and _write) is written to a claimed file that fails: read() raises before _settle. A forged
        stamp, or a replacement made after the tombstone was also removed (an ordinary library then), is not
        detected."""
        selected = self._selected_file()
        folder = selected.parent
        canon = self._canonical_root()
        target = self._library_file(canon) if canon else selected
        located = Located(selected, selected, target, canon)
        marker = self._marker(target) if canon else None
        if marker is not None:
            located.marker = marker
            source = folder / marker["from"]
            located.file = target if marker["state"] != "planned" else source
            if marker["state"] == "planned":
                self._require_planned_source(marker, source, target)
            else:
                # The finish gate, on every read (a lockless one too): a file of the old identity that is not
                # spent, or a canonical file the marker names that is missing or unreadable, holds. A pending
                # recovery in the canonical file does not hold here: read() returns it (M1, no transition).
                self._require_finishable(marker, source, target)
            return located
        views = {path: collection_view(path) for path in {selected, target}}
        for path, (kind, data) in views.items():
            require(kind != "collection" or "installation" not in data or self._stamped_ours(data),
                    f"The Kitguide collection file {path.name} in {folder} is stamped for another game folder "
                    f"({data.get('installation') if kind == 'collection' else ''}). Game files are held. Choose "
                    "that game folder, or move that file away, then reopen Kitguide.",
                    issue_kind="installation_changed")
        names = sorted(entry.name for entry in os.scandir(safe_path(folder))) if folder.is_dir() else []
        stamped, claims = [], {}  # claims: a claimed file -> the tombstone that names it (Rule T)
        moved = []  # KG-01f: (tombstone, the file it claims) for every claim, for the stray-sibling backstop
        for name in names:
            path = folder / name
            if not COLLECTION_NAME.fullmatch(name):
                continue
            kind, data = views[path] if path in views else collection_view(path)
            if kind == "tombstone":
                if path == selected:
                    claims[folder / data["moved_to"]] = name  # The as-selected tombstone's own claim names it.
                    moved.append((path, folder / data["moved_to"]))
                elif data["moved_to"] == target.name:
                    claims.setdefault(target, name)
                    moved.append((path, target))
            elif kind == "collection" and path not in views and self._stamped_ours(data):
                stamped.append(path)
                views[path] = kind, data
            elif kind == "unreadable" and path not in views:
                # M1: a file stamped for this installation that read() would refuse holds; it is never skipped
                # (which would open empty beside it) and never moved.
                try:
                    raw = read_json(safe_path(path))
                except (OSError, ValueError, StewardError):
                    raw = None
                require(not self._stamped_ours(raw),
                        f"The Kitguide collection file {name} in {folder} is this game folder's, and it cannot be read. "
                        "Game files are held. Restore it from a copy, or move it out of that folder (keep a copy), "
                        "then reopen Kitguide.", issue_kind="installation_changed")
        # Rule T: every claimed file is proven before the truth is chosen. Missing (moved away by hand), unreadable,
        # or an unstamped or foreign collection in its place holds, whichever spelling was selected.
        for claimed, old in claims.items():
            if claimed not in views:
                views[claimed] = collection_view(claimed)
            require(self._ours(claimed, views[claimed]),
                    f"This game folder's Kitguide collection was moved from {old} to {claimed.name} in {folder}, "
                    f"and {claimed.name} is missing, unreadable, or not the collection that was moved. Game files "
                    f"are held. Put it back (the earlier file is kept in {folder / 'retired'}), or, if "
                    f"{claimed.name} is meant to be this game folder's collection, move {old} out of that folder "
                    "(keep a copy), then reopen Kitguide.",
                    issue_kind="installation_changed")
        for old, claimed in moved:
            self._require_no_stray(old, claimed)
        kind, data = views[selected]
        if kind == "tombstone":
            located.file = folder / data["moved_to"]  # Claimed: proven above.
        elif kind != "absent":
            located.file = selected  # An unreadable one is reported by read(), as before KG-01e.
        elif views[target][0] != "absent" or not stamped:
            located.file = target  # Absent here only when no tombstone claims it (Rule T).
        else:
            located.file = stamped[0]
        truth_kind, truth = views.get(located.file, ("absent", None))
        peers =[path for path in (selected, target, *stamped)
                 if path != located.file and views[path][0] == "collection"]
        for path in dict.fromkeys(peers):
            if truth_kind == "collection" and unstamped(views[path][1]) != unstamped(truth):
                located.conflict = (
                    f"Two Kitguide collection files are recorded for this game folder and they differ ({path.name} "
                    f"and {located.file.name} in {folder}). Kitguide does not merge collections. Game files are "
                    "held. Move the one you no longer use out of that folder (keep a copy), then reopen Kitguide.")
                break
        if truth_kind == "collection":
            located.sources = [path for path in dict.fromkeys((located.file, *peers)) if path != target]
        return located

    def _require_no_stray(self, old, claimed):
        """KG-01f backstop (read only; every read, a lockless one too): once a move's marker is retired, the old
        name is a tombstone and its siblings are in retired/. A sibling found beside `old` (a tombstone that names
        this collection, `claimed`) was saved there after the move, by a writer that did not bind under the sibling
        lock (an older Kitguide, or a file put back by hand). It holds unless it has the same content as the
        sibling beside `claimed` (_sibling_spent with no marker row: the history's key stem may differ). It is never
        merged, moved or deleted; the two exits are manual."""
        folder = old.parent
        for suffix in LIBRARY_SIBLINGS:
            stray, canonical_file = old.with_suffix(suffix), claimed.with_suffix(suffix)
            try:
                data = _read_bytes(stray)
                if data is None:
                    continue
                canonical = _read_bytes(canonical_file)
                spent = self._sibling_spent(suffix, data, None, canonical, old, claimed)
            except (OSError, StewardError):
                spent, canonical = False, None
            require(spent,
                    f"A Kitguide file was saved beside this game folder's moved collection: {stray.name} in {folder} "
                    f"is beside {old.name}, which records that the collection was moved to {claimed.name}, and it "
                    f"differs from {canonical_file.name}{'' if canonical is not None else ' (missing or unreadable)'}. "
                    f"Kitguide does not merge or move it. Game files are held. Move {stray.name} out of that folder "
                    f"(keep a copy), or, if it holds the changes you want, copy it over {canonical_file.name}, then "
                    "reopen Kitguide.", issue_kind="installation_changed")

    # --- KG-01e: moving the collection (only under the writer lock, from read()) --------------------------------

    def _settle(self):
        """Stamp, then move this installation's collection to the canonical key, resuming an unfinished move.

        Called by read() only while this thread holds the installation writer lock, after the R2 and M4 holds
        passed. Nothing happens while either side records a pending recovery or is unreadable (M1). A hold raises;
        any other failure leaves the files as they are (the old key stays the truth until `switched`, M2), is kept
        in `migration_notice`, and is retried by the next locked read."""
        for _ in range(8):  # Bounded: each pass finishes one move, stamps, or returns.
            located = self._locate()
            self.file = located.file
            if located.canon is None or located.conflict:
                return
            try:
                if located.marker is not None:
                    if not self._resume(located):
                        return
                elif not self._stamp(located):
                    source = next(iter(located.sources), None)
                    if source is None or not self._migrate(located, source):
                        return
            except (StewardError, OSError) as error:
                if getattr(error, "issue_kind", None) == "installation_changed":
                    raise
                self.migration_notice = f"Kitguide did not finish moving this collection to its new name: {error}"
                self.file = self._locate().file
                return

    def _stamp(self, located):
        """M1/step 1: write the canonical root into the as-selected and canonical-key collections when they have
        no stamp, and neither of them records a pending recovery or is unreadable. Returns whether anything was
        stamped. Rule T: never a file a tombstone claims unless it is already stamped for this installation, since
        _locate (run by read() and _settle just before this) holds first on a claimed file without that stamp; an
        unstamped file stamped here is one no tombstone names."""
        stamped = False
        views = {path: collection_view(path) for path in dict.fromkeys((located.selected, located.target))}
        if any(kind == "unreadable" or (kind == "collection" and data.get("pending")) for kind, data in views.values()):
            return False  # M1: pending or unreadable on either side, nothing is written (not even a stamp).
        for path, (kind, data) in views.items():
            if kind == "collection" and "installation" not in data and not data.get("pending"):
                durable_write_json(path, {**data, "installation": located.canon})
                self.checkpoint("migration_stamped")
                stamped = True
        return stamped

    def _movable(self, source, target):
        """M1: a stamped collection of ours with no pending recovery, and a target that is absent or a collection
        with none."""
        kind, data = collection_view(source)
        target_kind, target_data = collection_view(target)
        return (kind == "collection" and self._stamped_ours(data) and not data.get("pending")
                and (target_kind == "absent" or (target_kind == "collection" and not target_data.get("pending"))))

    @contextmanager
    def _sibling_locks(self, source):
        """The sibling lock (KG-01f: every sibling writer binds under it), then the source's own sibling writers'
        locks (feature plan, change history), held for the whole move. Busy means another writer is saving one of
        them: nothing moves now (StewardError, not a hold; the next locked read retries)."""
        from feature_plan import locked

        with ExitStack() as stack:
            try:
                stack.enter_context(sibling_guard(self.game))
                stack.enter_context(locked(source.with_suffix(".features.json")))
                stack.enter_context(exclusive(safe_path(source.with_suffix(".change-history.json").with_suffix(".lock"))))
            except LinkedPath:
                raise  # KG-01g: a link is not another window saving; it reaches the caller unchanged.
            except (ValueError, StewardError, OSError) as error:
                raise StewardError(f"another window is saving this collection ({error})") from error
            yield

    def _plan(self, source, target, previous=None):
        """The files to copy from `source` to `target`, siblings first and the collection JSON last.

        A target file that is absent is copied; one that already has the same content is kept; one that differs
        holds (M4: never overwritten, never merged), unless it is exactly the copy an earlier plan for this same
        move wrote (`previous`), which is ours to replace. The change-history copy names the new key in its
        `installation` field (ChangeHistory.entries() compares it with the library file's stem); every other file
        is copied byte for byte."""
        earlier = {row["suffix"]: row for row in (previous or {}).get("files", [])}
        files = []
        for suffix in MIGRATED_SUFFIXES:
            data = _read_bytes(source.with_suffix(suffix))
            if data is None:
                continue
            write = self._migrated_bytes(suffix, data, source, target)
            existing = _read_bytes(target.with_suffix(suffix))
            row = {"suffix": suffix, "source_sha256": sha256(data).hexdigest(),
                   "write_sha256": sha256(write).hexdigest(), "copy": existing is None, "replace_sha256": None}
            if existing is not None and not self._same_content(suffix, existing, write):
                mine = earlier.get(suffix, {})
                require(mine.get("copy") and sha256(existing).hexdigest() == mine.get("write_sha256"),
                        f"Two Kitguide collection files are recorded for this game folder and they differ "
                        f"({source.with_suffix(suffix).name} and {target.with_suffix(suffix).name} in "
                        f"{source.parent}). Kitguide does not merge collections. Game files are held. Move the one "
                        "you no longer use out of that folder (keep a copy), then reopen Kitguide.",
                        issue_kind="installation_changed")
                row.update(copy=True, replace_sha256=sha256(existing).hexdigest())
            files.append(row)
        return files

    @staticmethod
    def _migrated_bytes(suffix, data, source, target):
        if suffix != ".change-history.json":
            return data
        try:
            document = json.loads(data)
        except ValueError:
            return data
        if not isinstance(document, dict) or document.get("installation") != source.stem:
            return data
        return json_bytes({**document, "installation": target.stem})

    @staticmethod
    def _same_content(suffix, existing, write):
        if existing == write:
            return True
        try:
            old, new = json.loads(existing), json.loads(write)
        except ValueError:
            return False
        if suffix == ".json" and isinstance(old, dict) and isinstance(new, dict):
            return unstamped(old) == unstamped(new)
        return old == new

    def _migrate(self, located, source):
        """Steps 2-6 for one source: write-ahead marker, copy, switch, tombstone, retire."""
        target = located.target
        if not self._movable(source, target):
            return False
        with self._sibling_locks(source):
            if not self._movable(source, target):
                return False
            marker = {"schema": 1, "kind": MIGRATION_KIND, "id": uuid4().hex, "from": source.name, "to": target.name,
                      "installation": located.canon, "state": "planned", "files": self._plan(source, target),
                      "started_at": datetime.now(timezone.utc).isoformat()}
            marker["retired"] = f"retired/{source.stem}-{marker['id']}"
            durable_write_json(target.with_suffix(MIGRATION_SUFFIX), marker)
            self.checkpoint("migration_planned")
            return self._run(marker, source, target)  # False: deferred after the switch (canonical pending).

    def _resume(self, located):
        """M3: continue an unfinished move from the state its marker records. A `planned` move is planned again
        first (its source may have changed while the old key was the truth); a move past `switched` only
        finishes the tombstone and retirement."""
        marker, target = located.marker, located.target
        source = target.parent / marker["from"]
        with self._sibling_locks(source):
            if marker["state"] == "planned":
                # The canonical file may hold the last readable copy: a source gone or unreadable since the crash
                # holds, so _plan(previous=marker) never replaces that copy.
                self._require_planned_source(marker, source, target)
                if not self._movable(source, target):
                    self.migration_notice = ("Kitguide did not finish moving this collection to its new name: one "
                                             "of the two files records an interrupted change or cannot be read.")
                    return False
                marker = {**marker, "files": self._plan(source, target, marker)}
                durable_write_json(target.with_suffix(MIGRATION_SUFFIX), marker)
            return self._run(marker, source, target)  # False: deferred after the switch (canonical pending).

    def _authentic(self, path, marker, digest_field):
        """Whether `path` is a collection read() accepts that is provably this move's: stamped for this installation,
        or exactly the bytes the marker recorded for it (the `.json` row's `digest_field`). The move only ever
        plans a stamped collection (_movable), and every write this build makes keeps the stamp (_write), so a
        collection without it here was put there by something else (an empty or other collection dropped in by
        hand, a file another installation's build wrote) and is never trusted as this collection.

        Used for the planned source only (_require_planned_source), where the old file is still the truth. The
        canonical side, after the switch and after the marker is retired, takes Rule T instead (_ours: stamped,
        no recorded-bytes exception; re-plan 2), so a move never finishes into a file _locate then holds on."""
        kind, data = collection_view(path)
        if kind != "collection":
            return False
        if self._stamped_ours(data):
            return True
        recorded = next((row[digest_field] for row in marker["files"] if row["suffix"] == ".json"), None)
        try:
            raw = _read_bytes(path)
        except (OSError, StewardError):
            return False
        return recorded is not None and raw is not None and sha256(raw).hexdigest() == recorded

    def _require_switched_target(self, marker, target):
        """M1 after the switch: the canonical file is the truth, so before anything reads it, compares with it, or
        tombstones or retires the old file, it must be a collection read() accepts that is stamped for this
        installation (fixup 3, review 4; re-plan 2 Rule T, the same proof _locate asks of a tombstone's claim once
        the marker is retired). The move's own copy is always stamped (the source must be, _movable, and the copy
        is byte for byte), so the recorded-bytes exception is gone: it could only let a move finish into a state
        Rule T then holds. Missing, unreadable, unstamped (an empty collection dropped in, say, even one whose bytes
        a hand-made marker records) or stamped for another installation holds; nothing is written and nothing
        opens empty."""
        require(self._ours(target),
                f"This game folder's Kitguide collection was being moved from {marker['from']} to {target.name} in "
                f"{target.parent}, and {target.name} is missing, unreadable, or not this game folder's collection. "
                f"Game files are held. Put it back (the earlier file is {marker['from']}, or is kept in "
                f"{target.parent / marker['retired']}), then reopen Kitguide.", issue_kind="installation_changed")

    def _require_planned_source(self, marker, source, target):
        """M2 before the switch: the old file is the truth, so it must be a collection read() accepts that is provably
        this collection: stamped for this installation, or exactly the bytes the marker recorded for it (fixup 3
        audit: the move only plans a stamped source). Missing, unreadable, unstamped with other bytes or stamped
        for another installation holds: the canonical file may already hold the last readable copy, so nothing
        opens empty, nothing is written, and the move is not treated as switched."""
        require(self._authentic(source, marker, "source_sha256"),
                f"This game folder's Kitguide collection was being moved from {source.name} to {target.name} in "
                f"{target.parent}, and {source.name} is missing, unreadable, or not this game folder's collection. "
                f"Game files are held. Put it back (a copy made by the unfinished move may be in {target.name}; keep "
                "both), then reopen Kitguide.", issue_kind="installation_changed")

    def _switched_source_needs_tombstone(self, marker, source, target):
        """M4 after the switch, before the tombstone: what is at the old name must be this move's tombstone,
        absent, or a collection with nothing the canonical file lacks: either the very bytes the move copied
        (unchanged since; the canonical file may have changed after the switch), or the canonical content apart
        from the stamp. Anything else holds (a change written there after the switch, or a file that cannot be
        read): nothing is merged, overwritten or tombstoned. Returns whether the old name still needs the
        tombstone. Call after _require_switched_target."""
        folder = target.parent
        kind, data = collection_view(source)
        if kind == "absent":
            return True
        if kind == "tombstone" and data["moved_to"] == target.name:
            return False
        try:
            raw = _read_bytes(source) if kind == "collection" else None
        except (OSError, StewardError):
            raw = None
        require(raw is not None,
                f"This game folder's Kitguide collection was moved from {source.name} to {target.name} in {folder}, "
                f"and {source.name} was changed after that and cannot be read. Game files are held. Move "
                f"{source.name} out of that folder (keep a copy), then reopen Kitguide.",
                issue_kind="installation_changed")
        copied = next((row.get("source_sha256") for row in marker["files"] if row["suffix"] == ".json"), None)
        if copied is not None and sha256(raw).hexdigest() == copied:
            return True
        target_kind, target_data = collection_view(target)
        require(target_kind == "collection" and ("installation" not in data or self._stamped_ours(data))
                and unstamped(data) == unstamped(target_data),
                f"Two Kitguide collection files are recorded for this game folder and they differ ({source.name} "
                f"and {target.name} in {folder}): {source.name} was changed after the collection was moved to "
                f"{target.name}. Kitguide does not merge collections. Game files are held. Move the one you no "
                "longer use out of that folder (keep a copy), then reopen Kitguide.",
                issue_kind="installation_changed")
        return True

    def _require_finishable(self, marker, source, target):
        """The finish gate (KG-01e re-plan, review 3). Read only; raises the hold.

        After `switched`, a file at the old name, or in this move's retired folder, is "spent" only if it is the
        exact bytes the marker recorded or has the same content as its canonical counterpart (the old JSON's
        retired copies included, fixup 3); every canonical file the marker names must exist and be readable, and
        the canonical collection must be stamped for this installation (_require_switched_target, Rule T).
        Anything unspent holds (`installation_changed`, naming both
        files), so nothing of the old identity is tombstoned, retired or left behind while it holds a change the
        canonical collection lacks. A pending recovery in the canonical file is not checked here (it defers in
        _finishable, never holds: Recover starts from read()). Called by _locate for every state but `planned`,
        and by _run before each write after the switch."""
        self._require_switched_target(marker, target)
        folder = target.parent
        if marker["state"] == "switched":
            self._switched_source_needs_tombstone(marker, source, target)
        else:
            # Past the tombstone, the old JSON is this move's tombstone, or gone (moved away by hand).
            kind, data = collection_view(source)
            require(kind == "absent" or (kind == "tombstone" and data["moved_to"] == target.name),
                    f"This game folder's Kitguide collection was moved from {source.name} to {target.name} in "
                    f"{folder}, and {source.name} was written again after that. Game files are held. Move "
                    f"{source.name} out of that folder (keep a copy), then reopen Kitguide.",
                    issue_kind="installation_changed")
        retired = folder / marker["retired"]
        # The old JSON's retired copies (fixup 3, review 4): the one _keep writes under the old name, and any it
        # kept beside it under a digest name. Each must be the bytes the move copied, or a collection with the
        # canonical content apart from the stamp (_old_json_spent, the test the bytes passed when they were kept).
        kept_json, listed = [retired / source.name], True
        try:
            if os.path.lexists(retired):
                kept_json += [retired / name for name in sorted(entry.name for entry in os.scandir(safe_path(retired)))
                              if re.fullmatch(rf"{re.escape(source.stem)}\.[0-9a-f]{{16}}\.json", name)]
        except (OSError, StewardError):
            listed = False  # Not a folder, a link, or unreadable: what it holds cannot be checked.
        require(listed,
                f"This game folder's Kitguide collection was moved from {source.name} to {target.name} in {folder}, "
                f"and {marker['retired']}, where the earlier files are kept, is not an ordinary folder or cannot be "
                "read. Game files are held. Move it out of that folder (keep a copy), then reopen Kitguide.",
                issue_kind="installation_changed")
        for kept in kept_json:
            try:
                raw = _read_bytes(kept)
                spent = raw is None or self._old_json_spent(marker, raw, target)
            except (OSError, StewardError):
                spent = False
            require(spent,
                    f"Two Kitguide collection files are recorded for this game folder and they differ "
                    f"({kept.relative_to(folder).as_posix()} and {target.name} in {folder}): {kept.name} was changed "
                    f"after the collection was moved to {target.name}, or cannot be read. Kitguide does not merge "
                    f"collections. Game files are held. Move {kept.name} out of that folder (keep a copy), then "
                    "reopen Kitguide.", issue_kind="installation_changed")
        rows = {row["suffix"]: row for row in marker["files"]}
        for suffix in LIBRARY_SIBLINGS:
            row, canonical_file = rows.get(suffix), target.with_suffix(suffix)
            try:
                canonical = _read_bytes(canonical_file)
                if canonical is not None:
                    json.loads(canonical)
            except (OSError, ValueError, StewardError):
                canonical = None
            require(row is None or canonical is not None,
                    f"This game folder's Kitguide collection was moved from {source.name} to {target.name} in "
                    f"{folder}, and {canonical_file.name} is missing or cannot be read. Game files are held. Put it "
                    f"back (the earlier file is {source.with_suffix(suffix).name}, or is kept in {retired}), then "
                    "reopen Kitguide.", issue_kind="installation_changed")
            for old in (source.with_suffix(suffix), retired / source.with_suffix(suffix).name):
                try:
                    spent = self._sibling_spent(suffix, _read_bytes(old), row, canonical, source, target)
                except (OSError, StewardError):
                    spent = False
                require(spent,
                        f"Two Kitguide collection files are recorded for this game folder and they differ "
                        f"({old.relative_to(folder).as_posix()} and {canonical_file.name} in {folder}): "
                        f"{old.name} was changed or written after the collection was moved to {target.name}, or "
                        f"cannot be read. Kitguide does not merge collections. Game files are held. Move "
                        f"{old.name} out of that folder (keep a copy), or copy it over {canonical_file.name}, then "
                        "reopen Kitguide.", issue_kind="installation_changed")

    def _sibling_spent(self, suffix, data, row, canonical, source, target):
        """Whether an old-identity sibling's bytes (`data`; None when absent) hold nothing the canonical sibling
        (`canonical`; None when absent or unreadable) lacks: the very bytes the marker recorded for it, or the
        canonical content (as copied, or byte for byte). A sibling the marker has no row for passes only when
        absent or equal to the canonical one."""
        if data is None:
            return True
        if row is not None and sha256(data).hexdigest() == row["source_sha256"]:
            return True
        return canonical is not None and (
            self._same_content(suffix, canonical, data)
            or self._same_content(suffix, canonical, self._migrated_bytes(suffix, data, source, target)))

    def _finishable(self, marker, source, target):
        """The finish gate, then the M1 defer: False (nothing written, `migration_notice` set) while the canonical
        file records a pending recovery. read() then returns that collection and Recover can run from it; the move
        finishes on a later locked read once the recovery is cleared."""
        self._require_finishable(marker, source, target)
        kind, data = collection_view(target)
        if kind == "collection" and data.get("pending"):
            self.migration_notice = ("Kitguide did not finish moving this collection to its new name: it records "
                                     "an interrupted change. Finish the recovery first.")
            return False
        return True

    def _old_json_spent(self, marker, raw, target):
        """_switched_source_needs_tombstone's test on bytes already read (`raw`), so the bytes kept in retired/
        are the bytes checked: the bytes the move copied, or a collection with the canonical content apart from
        the stamp (stamped for this installation, if stamped)."""
        copied = next((row["source_sha256"] for row in marker["files"] if row["suffix"] == ".json"), None)
        if copied is not None and sha256(raw).hexdigest() == copied:
            return True
        try:
            data = json.loads(raw)
        except ValueError:
            return False
        target_kind, target_data = collection_view(target)
        return (target_kind == "collection" and collection_problem(data) is None
                and ("installation" not in data or self._stamped_ours(data))
                and unstamped(data) == unstamped(target_data))

    def _run(self, marker, source, target):
        """Steps 4-6 from the marker's state. Returns False when the move is deferred after the switch (the
        canonical file records a pending recovery: no transition, nothing written); a hold raises."""
        marker_path = target.with_suffix(MIGRATION_SUFFIX)
        retired = target.parent / marker["retired"]
        if marker["state"] == "planned":
            # Step 4: copy, siblings first, the collection JSON last (MIGRATED_SUFFIXES order); verify; switch.
            for row in marker["files"]:
                if not row["copy"]:
                    continue
                destination = target.with_suffix(row["suffix"])
                data = _read_bytes(source.with_suffix(row["suffix"]))
                require(data is not None and sha256(data).hexdigest() == row["source_sha256"],
                        f"{source.with_suffix(row['suffix']).name} changed during the move")
                existing = _read_bytes(destination)
                current = sha256(existing).hexdigest() if existing is not None else None
                if current == row["write_sha256"]:
                    continue  # Copied before an interruption.
                require(current is None or current == row["replace_sha256"],
                        f"{destination.name} changed during the move")
                durable_write_bytes(destination, self._migrated_bytes(row["suffix"], data, source, target))
                self.checkpoint("migration_copied")
            for row in marker["files"]:
                data = _read_bytes(source.with_suffix(row["suffix"]))
                written = _read_bytes(target.with_suffix(row["suffix"]))
                require(data is not None and sha256(data).hexdigest() == row["source_sha256"]
                        and written is not None and (sha256(written).hexdigest() == row["write_sha256"] or (
                            not row["copy"] and self._same_content(
                                row["suffix"], written, self._migrated_bytes(row["suffix"], data, source, target)))),
                        f"the copy of {source.with_suffix(row['suffix']).name} could not be verified")
            marker = {**marker, "state": "switched"}
            durable_write_json(marker_path, marker)  # M2: the switch point. The canonical file is the truth now.
            self.file = target
            self.checkpoint("migration_switched")
        self.file = target
        # After the switch nothing is written until the finish gate passes (_finishable), on entering this part,
        # before the tombstone, before each rename and before `done`: everything of the old identity is spent, and
        # every canonical file the marker names is readable, or it holds. A pending recovery in the canonical file
        # defers (False up to _settle), never holds (M1).
        if not self._finishable(marker, source, target):
            return False
        if marker["state"] == "switched":
            # Step 5: keep the old JSON's bytes in retired/, then tombstone it so an older read() refuses it (M6).
            # Never while the canonical file is missing or unreadable (M1): that would hide the only readable copy.
            # Never while the old file holds a change the canonical one lacks, or cannot be read (M4): that change
            # would leave the active collection.
            if self._switched_source_needs_tombstone(marker, source, target):
                self._retired_folder(retired)
                try:
                    old = _read_bytes(source)
                except (OSError, StewardError):
                    old = b""
                # The bytes kept are the bytes checked here, not a second read.
                require(old is None or self._old_json_spent(marker, old, target),
                        f"Two Kitguide collection files are recorded for this game folder and they differ "
                        f"({source.name} and {target.name} in {target.parent}): {source.name} was changed after "
                        f"the collection was moved to {target.name}, or cannot be read. Kitguide does not merge "
                        "collections. Game files are held. Move the one you no longer use out of that folder (keep "
                        "a copy), then reopen Kitguide.", issue_kind="installation_changed")
                if old is not None:
                    self._keep(retired, source.name, old)
                if not self._finishable(marker, source, target):
                    return False
                durable_write_json(source, {"schema": TOMBSTONE_SCHEMA, "moved_to": target.name,
                                            "installation": marker["installation"],
                                            "moved_at": datetime.now(timezone.utc).isoformat()})
            marker = {**marker, "state": "tombstoned"}
            durable_write_json(marker_path, marker)
            self.checkpoint("migration_tombstoned")
        if marker["state"] == "tombstoned":
            # Step 6: move the old siblings into retired/ (never deleted). One that is already there stays; a file
            # written at the old name after that is left where it is rather than moved over it. Each rename, and
            # `done`, waits for the gate: a file changed under the old name since the last check holds, and the
            # marker stays `tombstoned` (so the next read, locked or not, holds too).
            self._retired_folder(retired)
            for suffix in LIBRARY_SIBLINGS:
                old = safe_path(source.with_suffix(suffix))
                kept = retired / old.name
                if os.path.lexists(old) and not os.path.lexists(kept):
                    if not self._finishable(marker, source, target):
                        return False
                    os.rename(old, kept)
                    _fsync_directory(retired)
                    _fsync_directory(old.parent)
                    self.checkpoint("migration_retired")
            if not self._finishable(marker, source, target):
                return False
            marker = {**marker, "state": "done"}
            durable_write_json(marker_path, marker)
            self.checkpoint("migration_done")
        if os.path.lexists(marker_path):
            self._retired_folder(retired)
            kept = retired / marker_path.name
            require(not os.path.lexists(kept), f"{kept} already exists")
            os.rename(marker_path, kept)
            _fsync_directory(retired)
            _fsync_directory(marker_path.parent)
        return True

    def _write(self, state):
        """Write the collection. KG-01e: a collection this build writes without a pending recovery carries the
        installation stamp (the canonical root) from its first write, so the stamp step never has to rewrite it
        later; a stamp read from the file is kept as it is. Not a durable write (addon_files.write_json, as before).
        Rule T: every caller passes the state read() returned, and read() holds (raises) before returning a file a
        tombstone claims unless that file is stamped for this installation, so the stamp added here never reaches a
        claimed file that failed the proof, and a stamp read from a claimed file is kept (a later read still
        passes)."""
        if "installation" not in state and not state.get("pending"):
            canon = self._canonical_root()
            if canon is not None:
                state = {**state, "installation": canon}
        write_json(self.file, state)

    @staticmethod
    def _retired_folder(retired):
        """`libraries/retired/<old key>-<move id>`: one folder per move, so no retired name can collide."""
        retired = safe_path(retired)
        if not retired.is_dir():
            retired.mkdir(parents=True, exist_ok=True)
            _fsync_directory(retired.parent)
            _fsync_directory(retired.parent.parent)
        return retired

    @staticmethod
    def _keep(retired, name, data):
        """Keep `data` in `retired` as `name`; a different earlier copy keeps its name and this one gets its digest."""
        kept = retired / name
        existing = _read_bytes(kept)
        if existing == data:
            return
        if existing is not None:
            kept = retired / f"{Path(name).stem}.{sha256(data).hexdigest()[:16]}.json"
            if _read_bytes(kept) == data:
                return
        durable_write_bytes(kept, data)

    @staticmethod
    def _records_pending(path):
        try:
            return bool(read_json(safe_path(path)).get("pending"))
        except (OSError, ValueError, AttributeError, StewardError):
            return True  # Unreadable (or a link, or not an object) counts as pending.

    def _held_by_another_collection(self):
        """KG-01c (re-plan R2): the message that holds this library while another collection file records an
        interrupted change that is, or may be, this installation's; None when there is none.

        The library key is the folder as selected, so one installation chosen in two spellings (8.3, case, with or
        without `_forever_`) has two collection files. Every other `libraries/<64 hex>.json` is read, never
        written. It holds when it is unreadable, a link or not an object, or records a pending recovery whose game
        is this one (same_game), is missing, or does not canonicalize (missing drive, link), or when this game's
        own root does not. It is skipped only without a pending recovery, or when the recorded game is a different
        existing folder. An unrelated installation can therefore hold this one (an unplugged drive, a journal
        without a game); that is deliberate: open empty is never chosen while a recovery may be this game's."""
        folder = self.file.parent
        names = sorted(entry.name for entry in os.scandir(safe_path(folder))) if folder.is_dir() else []
        for name in names:
            if name == self.file.name or not re.fullmatch(r"[0-9a-f]{64}\.json", name):
                continue
            path = folder / name
            if not self._records_pending(path):
                continue
            try:
                game = read_json(safe_path(path))["pending"].get("game")
            except (OSError, ValueError, AttributeError, KeyError, TypeError, StewardError):
                game = None
            if isinstance(game, str) and game and not self.same_game(game):
                try:
                    if os.path.normcase(canonical_path(game)) != os.path.normcase(canonical_path(self.game.root)):
                        continue  # Another existing installation's recovery.
                except StewardError:
                    pass  # In doubt: held.
            return (f"An interrupted change is recorded in another Kitguide collection file that is, or may be, "
                    f"for this game folder ({name} in {folder}; recorded folder: "
                    f"{game if isinstance(game, str) and game else 'not recorded'}). Game files are held. Open "
                    "Kitguide the way that collection was opened and finish its recovery, or move that file away, "
                    "then reopen Kitguide.")
        return None

    # --- KG-01f: sibling files bind under the sibling lock -----------------------------------------------------

    @contextmanager
    def sibling(self, suffix):
        """The one way to write a collection sibling (`suffix` in LIBRARY_SIBLINGS): yields the path to write.

        Takes the sibling lock (sibling_guard; busy raises SiblingBusy, nothing written), then re-runs _locate():
        `file` is rebound once to the collection as it is now (where a tombstone points, or an unfinished move's
        truth: the target after `switched`, which the finish gate accepts a change to), and nothing moves while the
        lock is held, so the path stays right until the save is done. A hold (Rule T, M4, R2, the finish gate, a
        stray sibling, an unreadable marker) raises with its issue_kind and nothing is written. Call read() before,
        never inside: a move needs this lock."""
        require(suffix in LIBRARY_SIBLINGS, f"{suffix} is not a Kitguide collection file.")
        with sibling_guard(self.game):
            located = self._locate()
            self.file = located.file
            held = self._held_by_another_collection()
            require(held is None, held, issue_kind="installation_changed")
            require(located.conflict is None, located.conflict, issue_kind="installation_changed")
            yield safe_path(located.file.with_suffix(suffix))

    def require_bound(self, path, suffix):
        """KG-01f: a save's re-check under its own file lock (FeaturePlan): `path` must still be the `suffix` sibling
        of the collection as it is now. sibling() already rebound once; a second move (a build without the sibling
        lock) is not followed: it refuses and nothing is written."""
        require(safe_path(self._locate().file.with_suffix(suffix)) == safe_path(path), SIBLING_MOVED)

    def relocate(self):
        """KG-01f, for readers only: refresh `file` to the collection as it is now (a lockless _locate, as __init__
        does), so a read that feeds a later bound save reads the same file. A hold keeps the current file (read()
        reports it). Never a path to write: writers use sibling()."""
        try:
            self.file = self._locate().file
        except (StewardError, OSError, ValueError, TypeError, AttributeError):
            pass
        return self.file

    def protected_folders(self):
        path = safe_path(self.file.with_suffix(".protected.json"))
        return {name.casefold() for name in read_json(path)} if path.exists() else set()

    def protect(self, folders):
        require(not {name.casefold() for name in folders} & self.protected_folders(),
                "A selected folder belongs to a protected local project.")

    def save_adoption(self, records, expected):
        from addon_workflow import identity
        state = self.read()
        require(identity(state["packages"]) == expected and not state["pending"], "The collection changed. Refresh adoption.")
        for row in records:
            state["packages"][row["id"]] = {key: value for key, value in row.items() if key != "id"}
        self._write(state)

    def save_source(self, key, source):
        state = self.read()
        require(key in state["packages"] and not state["pending"], "Refresh this addon before changing its publisher.")
        self.protect(state["packages"][key]["folders"])
        state["packages"][key]["update_source"] = source
        self._write(state)

    def read(self):
        # KG-01e: find the collection from content first (a tombstone is followed, an unfinished move's marker
        # decides which side is the truth); a stamp for another game folder or a moved file that is missing holds.
        located = self._locate()
        self.file = located.file
        # KG-01c (re-plan R2): every reader, and so every writer (each starts from read() under the installation
        # lock), is held while another collection records a recovery that may be this installation's.
        held = self._held_by_another_collection()
        require(held is None, held, issue_kind="installation_changed")
        # KG-01e (M4): two collections of this installation that differ hold; nothing is merged.
        require(located.conflict is None, located.conflict, issue_kind="installation_changed")
        if writer_lock_held(self.game):
            # KG-01e: stamp and move to the canonical key, only under this thread's writer lock (M5).
            self._settle()
            held = self._held_by_another_collection()
            require(held is None, held, issue_kind="installation_changed")
        if not self.file.exists():
            return {"schema": 1, "packages": {}, "pending": None}
        data = read_json(safe_path(self.file))
        problem = collection_problem(data)
        require(problem is None, problem)
        return data

    def folders(self):
        addons = safe_path(self.game.addons)
        if not addons.exists():
            return {}
        return {item.name.casefold(): item for item in addons.iterdir()}

    @property
    def toc_headers(self):
        # Created lazily so subclasses with their own __init__ also get an isolated cache.
        cache = self.__dict__.get("_toc_headers")
        if cache is None:
            cache = self.__dict__["_toc_headers"] = TocHeaderCache()
        return cache

    def toc_fields(self, folder):
        """Read-only TOC header metadata, reused until its TOC identity changes.

        Not a file-integrity check: ownership and change reviews still hash folders.
        """
        return toc_fields(folder, self.game.interface, cache=self.toc_headers)

    def inventory(self, *, state=None, folders=None):
        state = self.read() if state is None else state
        folders = self.folders() if folders is None else folders
        owners = {name.casefold() for row in state["packages"].values() for name in row["folders"]}
        other = []
        for key, path in sorted(folders.items()):
            if key in owners or (not path.is_dir() and not is_link(path)):
                continue
            fields, _ = ({}, False) if is_link(path) else self.toc_fields(path)
            other.append((path.name, display_name(fields.get("title"), path.name), fields.get("version", "")))
        return state["packages"], other

    def inspect(self, archive, *, name, source, version="", asset=None):
        path = safe_path(archive)
        require_archive_size(path.stat().st_size)  # AW-11: the declared size policy, before hashing or review.
        publisher_hash = (asset or {}).get('sha256')
        if publisher_hash:
            require(digest(path) == publisher_hash, "Downloaded ZIP differs from the publisher digest.", issue_kind="invalid_archive")
        # QuestieDB intentionally embeds its database in generated TOCs. Share the
        # existing exact-publisher exception with the dashboard, before CRC review.
        questie = source.casefold().rstrip('/') in {
            'https://github.com/questie/questie', 'https://github.com/questie/questiedb'}
        try:
            audit = audit_archive(path, large_tocs=QUESTIE_DATA_TOCS if questie and publisher_hash else ())
        except StewardError as error:
            raise StewardError(str(error), issue_kind="invalid_archive") from error
        folders = audit["addon_folders"]
        require(len(folders) == len({name.casefold() for name in folders}),
                "The ZIP contains addon folders that differ only by capitalization.", issue_kind="invalid_archive")
        require(not asset or not asset.get("sha256") or audit["sha256"] == asset["sha256"],
                "Downloaded ZIP differs from the publisher digest.", issue_kind="invalid_archive")
        return {"name": name, "source": source, "version": version, "asset": asset,
                "archive": path, "audit": audit}

    def review(self, preview, old=None):
        """Check an archive outside the game, including existing dependencies."""
        require(digest(Path(preview["archive"])) == preview["audit"]["sha256"], "Archive changed since download.")
        # AW-11: the review files are reserved in the shared space ledger until they are removed again.
        with Reservation() as held:
            require_space((self.home, preview["audit"]["expanded_bytes"], "addon review files"), hold=held)
            self.home.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="inspect-", dir=self.home) as temporary:
                staged = Path(temporary) / "new"
                unpack(Path(preview["archive"]), preview["audit"], staged, held)
                new = {"folders": {name: ordinary_tree(staged / name) for name in preview["audit"]["addon_folders"]},
                       "version": preview["version"]}
                self.check_scope(old, new, staged)
                preview["version"] = new["version"]

    def review_remove(self, selected):
        merged = {}
        for row in selected.values():
            require(not set(merged) & set(row["folders"]), "Selected packages share owned folders.")
            merged.update(row["folders"])
        self.check_scope({"folders": merged}, None, self.home)

    def remove_many(self, keys, progress=None):
        self.change(package_id=list(keys))
        if progress:
            for key in keys:
                progress("removed", key, "Removed; saved settings kept")

    def check_scope(self, old, new, staged, *, restoring=False):
        if restoring:
            # AW-12: for an Undo, a linked, changed or protected current folder is a typed reviewed blocker.
            with typed_issue("changed_files"):
                return self._check_scope(old, new, staged, restoring=True)
        return self._check_scope(old, new, staged)

    def _check_scope(self, old, new, staged, *, restoring=False):
        self.protect(set((old or {}).get("folders", {})) | set((new or {}).get("folders", {})))
        present = self.folders()
        before = old["folders"] if old else {}
        after = new["folders"] if new else {}
        incoming = {key.casefold() for key in after}
        outgoing = {key.casefold() for key in before}
        require(not {name.casefold() for name in before.keys() ^ after.keys()} & incoming & outgoing,
                "The update changes a folder's capitalization. Review it manually.")
        # A physical collision with a folder Steward does not own stays `ownership`; owned files that
        # changed on disk are `changed_files`. Neither is a hold: Steward leaves those files unchanged.
        claiming = incoming - outgoing
        if claiming:
            # AW-10: a folder another managed package owns stays with it, even from the same repository
            # and even when that folder is missing from disk: its ownership record still names the owner.
            owned = {name.casefold(): row.get("name") or key for key, row in self.read()["packages"].items()
                     for name in row.get("folders", {})}
            claimed = sorted({owned[name] for name in claiming if name in owned})
            require(not claimed, f"This ZIP also contains a folder owned by {', '.join(claimed)}. "
                    "It stays with that addon, and its files were left unchanged.", issue_kind="ownership")
        collision = claiming & present.keys()
        require(not collision, "A folder with this name is already installed outside Steward.", issue_kind="ownership")
        # Checked before hashing: `ordinary_tree()` refuses a linked folder with an untyped error.
        require(not any(is_link(self.game.addons / folder) for folder in before)
                and all(folder not in present or not is_link(present[folder]) for folder in outgoing),
                "An owned folder became a link. Its files were left unchanged.", issue_kind="changed_files")
        require(all(ordinary_tree(self.game.addons / folder) == identity for folder, identity in before.items()),
                "An owned addon folder was changed or removed outside Steward. Its files were left unchanged.",
                issue_kind="changed_files")
        removed = outgoing - incoming
        available = ({name for name, path in present.items() if not is_link(path) and path.is_dir()}
                     - outgoing) | incoming
        metadata = {folder: toc_fields(staged / folder, self.game.interface) for folder in after}
        active = {folder for folder, (fields, compatible) in metadata.items() if compatible}
        # A file check on this exact ZIP's TOC headers, never a claim about how it runs in WoW.
        require(not after or active, f"The ZIP has no matching Forever TOC for interface {self.game.interface}.",
                issue_kind="incompatible_artifact")
        require(restoring or not before or not after or active.intersection(before),
                "This release no longer supports an installed Forever component.", issue_kind="incompatible_artifact")
        for folder in active:
            fields, _ = metadata[folder]
            # Only the install check skips built-in modules; the removal check below stays strict.
            missing = {name for name in required(fields) - available if not built_in(name)}
            require(not missing, f"{folder} needs {', '.join(sorted(missing))}. Install those dependencies first.", issue_kind="dependency")
            if not new["version"] and fields.get("version"):
                new["version"] = fields["version"]
        if removed:
            for name, path in present.items():
                if name not in outgoing and not is_link(path) and path.is_dir():
                    fields, compatible = toc_fields(path, self.game.interface)
                    require(not compatible or not removed & required(fields), f"{path.name} still depends on a folder being removed.",
                            issue_kind="dependency" if restoring else None)

    def change(self, preview=None, package_id=None):
        state = self.read()
        require(not state["pending"], "Recover the interrupted change before making another one.", issue_kind="recovery_required")
        packages = state["packages"]
        removal = package_id if isinstance(package_id, list) else None
        if removal:
            require(preview is None and len(set(removal)) == len(removal) and all(key in packages for key in removal), "Refresh the selected addons.")
            self.review_remove({key: packages[key] for key in removal})
            old = {"folders": {folder: value for key in removal for folder, value in packages[key]["folders"].items()}}
        else:
            old = packages.get(package_id)
        require(package_id is None or old is not None, "This addon is no longer in the managed library.")
        require(preview or old, "Choose an addon change.")
        provider_identity = None
        if preview:
            # AW-13: the one identity rule decides whether this source is still the package's project (the
            # same project ID, possibly at a repaired address) or its explicitly saved publisher. A different
            # project, a redirect without a recorded matching ID, or a missing ID is refused before any write.
            from portable_steward.publishers import kept_identity
            provider_identity = kept_identity(preview, old)
        if old and preview:
            require(set(old["folders"]) & set(preview["audit"]["addon_folders"]),
                    "The new ZIP does not include a folder owned by the selected addon.")
        def prepare(staged):
            if preview is None:
                return None
            archive = safe_path(preview["archive"])
            audit = preview["audit"]
            require(digest(archive) == audit["sha256"], "ZIP changed after review. Inspect it again.")
            unpack(archive, audit, staged)
            require(digest(archive) == audit["sha256"], "ZIP changed while preparing. Inspect it again.")
            new = {key: preview[key] for key in ("name", "source", "version", "asset")}
            # AW-10: a manual GitHub ZIP's public family pattern; a publisher asset replaces it. An update
            # whose preview names none (`download.zip`) keeps the one already known, whoever called this.
            from portable_steward.publishers import kept_family
            family = kept_family(preview, old)
            if family:
                new["family"] = family
            if provider_identity:
                new["provider_identity"] = provider_identity
            for field in ("project_key", "include_beta"):
                if old and field in old:
                    new[field] = old[field]
            new["folders"] = {name: ordinary_tree(staged / name) for name in audit["addon_folders"]}
            new["archive_sha256"] = audit["sha256"]
            return new

        def apply_rows(packages, new, token):
            if new:
                packages[package_id or token] = new
            else:
                for key in removal or [package_id]:
                    del packages[key]

        action = ("update" if old else "add") if preview else "remove"
        expanded = preview["audit"]["expanded_bytes"] if preview else None
        return self.place_change(state, old, prepare, apply_rows, expanded, action)

    def completed_proofs(self, state):
        """The receipt fingerprints this library stored in the same commit as each completed change.

        AW-12: only a fingerprint written into the library file at commit time proves a receipt. A library
        from an older Addonwell (no `completed_history`) has no Undo history: a fingerprint derived from a
        receipt's current bytes would accept a receipt and retained folder edited to match each other.
        """
        indexed = state.get("completed_history")
        return indexed[:COMPLETED_LIMIT] if isinstance(indexed, list) else []

    def completed_record(self, token, expected_digest):
        """The receipt for `token`, only if its bytes still have the fingerprint stored at commit time."""
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            return None
        if not isinstance(expected_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
            return None
        try:
            path = safe_path(self.home / "recovery" / token / "receipt.json")
            if not path.is_file() or path.stat().st_nlink != 1:
                return None
            raw = path.read_bytes()
            fingerprint = sha256(raw).hexdigest()
            if fingerprint != expected_digest:
                return None
            record = json.loads(raw)
        except (OSError, ValueError, StewardError):
            return None
        if not isinstance(record, dict):
            return None
        if not self.recorded_target(record):
            return None
        if not all(valid_folders(record.get(key)) for key in ("before", "after")):
            return None
        if not all(valid_packages(record.get(key)) for key in ("packages_before", "packages_after")):
            return None
        return record, fingerprint

    def completed_undo(self, proof):
        if not isinstance(proof, dict) or not isinstance(proof.get("sha256"), str):
            return None
        token = proof.get("id")
        result = self.completed_record(token, proof["sha256"])
        if not result:
            return None
        record, fingerprint = result
        before, after = record["packages_before"], record["packages_after"]
        keys = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
        if not keys or any(key not in before for key in keys):
            return None
        if all(key not in after for key in keys):
            action = "remove"
        elif len(keys) == 1 and keys[0] in after:
            action = "update"
        else:
            return None
        if record.get("action", action) != action:
            return None
        previous = {key: before[key] for key in keys}
        current = {key: after[key] for key in keys if key in after}
        for rows, field in ((previous, "before"), (current, "after")):
            folders = [(name, value) for row in rows.values() for name, value in row["folders"].items()]
            if len(folders) != len({name.casefold() for name, _ in folders}) or dict(folders) != record[field]:
                return None
        if not record["before"]:
            return None
        info = {"receipt": token, "action": action,
                "completed_at": recovery_datetime(record.get("completed_at")),
                "addons": [{"name": before[key]["name"],
                            "from_version": current[key]["version"] if key in current else None,
                            "to_version": before[key]["version"]} for key in keys]}
        return info, record, previous, current, fingerprint

    def undo_history(self):
        entries = []
        for proof in self.completed_proofs(self.read()):
            result = self.completed_undo(proof)
            if result:
                entries.append(result[0])
        return {"entries": entries}

    def validate_undo(self, state, receipt):
        require(not state["pending"], "Recover the interrupted change before undoing a completed change.",
                issue_kind="recovery_required")
        proof = next((item for item in self.completed_proofs(state)
                      if isinstance(item, dict) and item.get("id") == receipt), None)
        if proof is None:
            # AW-12: no fingerprint stored at commit time means no Undo, whatever the receipt file says now.
            legacy = not isinstance(state.get("completed_history"), list)
            raise StewardError(
                "This change was recorded by an older Addonwell without a fingerprint, so it cannot be undone. "
                "Nothing was changed." if legacy else
                "This change has no fingerprint in the Undo history: it was recorded by an older Addonwell "
                "without one, or it is no longer in the history. It cannot be undone. Nothing was changed.",
                issue_kind="receipt_unverified")
        result = self.completed_undo(proof)
        # AW-12: a missing, unindexed, tampered, linked or hard-linked receipt is never a restore plan.
        require(result, "This completed change is unavailable or its receipt could not be verified.",
                issue_kind="receipt_unverified")
        info, record, previous, current, fingerprint = result
        with typed_issue("installation_changed"):
            require(Game.find(self.game.root).same_installation(self.game),
                "Re-select the current Forever client before undoing a change.")
        packages = state["packages"]
        require(all(packages.get(key) == current.get(key) for key in previous),
                "One of these addons changed after this receipt. Review its current version and publisher.",
                issue_kind="ownership")
        before, after = record["after"], record["before"]
        names = {name.casefold() for name in before.keys() | after.keys()}
        require(not any(name.casefold() in names
                        for key, row in packages.items() if key not in previous for name in row["folders"]),
                "Another package now owns a folder needed for this undo.", issue_kind="ownership")
        with typed_issue("ownership"):
            self.protect(names)
        with typed_issue("recovery_copy_unverified"):
            # A linked recovery folder, a link inside a retained copy, or a changed copy is held, never followed.
            backup = safe_path(self.home / "recovery" / receipt)
            require(all(ordinary_tree(backup / name) == value for name, value in after.items()),
                    "A previous addon folder is missing or differs from its recovery record.")
        old = {"folders": before} if before else None
        new = {"folders": after, "version": "restored"}
        self.check_scope(old, new, backup, restoring=True)
        with typed_issue("recovery_copy_unverified"):
            expanded = self.folder_bytes(backup, after)
        require_space((self.game.addons.parent, expanded, "previous addon files"),
                      (self.home, self.folder_bytes(self.game.addons, before), "addon recovery copies and records"))
        folders = [{"name": name, "action": ("replace" if name in before else "restore")
                    if name in after else "remove"} for name in sorted(before.keys() | after.keys(), key=str.casefold)]
        # The review id binds the exact receipt and what this review saw, so a change to any ownership row,
        # installed folder or dependency between preview and apply makes the review stale.
        seen = json.dumps([receipt, fingerprint, self.undo_evidence(state)], sort_keys=True)
        review = {"id": sha256(seen.encode()).hexdigest(), "receipt": receipt,
                  "action": info["action"], "addons": info["addons"], "folders": folders}
        return review, previous, old, new, backup, expanded

    def undo_evidence(self, state):
        """Every ownership row and each installed folder's kind and required dependencies, for an Undo review."""
        present = {}
        for name, path in sorted(self.folders().items()):
            if is_link(path) or not path.is_dir():
                present[name] = "link" if is_link(path) else "file"
                continue
            fields, compatible = toc_fields(path, self.game.interface)
            present[name] = sorted(required(fields)) if compatible else "inactive"
        return {"packages": state["packages"], "folders": present}

    def journal_pending(self):
        """AW-12: whether an interrupted change is recorded right now, read fresh after a refused Undo.

        The interfaces route to Recover on this, never on the refused request's error kind: WoW opening
        between folder writes is `game_open` yet leaves a journal. An unreadable library counts as pending,
        so the user is sent to Recover (which reports it) rather than to a re-review that cannot succeed.
        """
        try:
            return bool(self.read()["pending"])
        except (StewardError, OSError, ValueError, KeyError):
            return True

    def undo_preview(self, receipt):
        # AW-12: a restore is only reviewed with WoW and other addon managers closed (typed `game_open`).
        # The history list stays readable while the game is open: it reads receipts and writes nothing.
        # Apply keeps its own checks: place_change requires a closed game before and between writes.
        self.game.require_closed()
        return self.validate_undo(self.read(), receipt)[0]

    def undo_apply(self, receipt, expected):
        # The caller holds the installation lock; every check runs again here, before the shared writer.
        state = self.read()
        review, previous, old, new, backup, expanded = self.validate_undo(state, receipt)
        require(review["id"] == expected, "The undo review changed: installed folders, library records or "
                "dependencies differ from what you reviewed. Review this change again.", issue_kind="stale_review")

        def prepare(staged):
            staged.mkdir()
            with typed_issue("recovery_copy_unverified"):
                for name, value in new["folders"].items():
                    require(ordinary_tree(backup / name) == value, f"The previous copy of {name} changed.")
                    # Links are copied as links, so the staged check below refuses them instead of following them.
                    shutil.copytree(backup / name, staged / name, symlinks=True)
                    require(ordinary_tree(staged / name) == value, f"The previous copy of {name} could not be verified.")
            return new

        def apply_rows(packages, _new, _token):
            # Exactly the receipt's earlier rows: Undo adds no hold, pin, ignore or version lock.
            packages.update(previous)

        token = self.place_change(state, old, prepare, apply_rows, expanded, "undo", consumed=receipt)
        return {"message": "Restored the previous addon files and library records. Saved settings were not changed.",
                "receipt": token}

    @staticmethod
    def folder_bytes(root, names):
        return sum(size for name in names for _, size in ordinary_files(safe_path(root / name)))

    def workspace_owner(self, token):
        """The ownership marker of change workspace `token`: this token, this game, this library."""
        return {"schema_version": 1, "token": token, "game": str(self.game.root), "library": str(self.file)}

    def owns_workspace(self, recorded, token):
        """KG-01c: a marker is this installation's when it is workspace_owner(token) with the game in any spelling
        and this library file."""
        expected = self.workspace_owner(token)
        return (isinstance(recorded, dict) and recorded.keys() == expected.keys()
                and all(recorded[key] == expected[key] for key in ("schema_version", "token"))
                and self.same_game(recorded["game"]) and recorded["library"] == str(self.file))

    def sweep_workspaces(self, state):
        """AW-11: remove change workspaces a change left in Interface while the game was open.

        `cleanup_work` deletes nothing while the game is open, and no journal names a workspace whose
        change never wrote one, so a prepared copy (up to the expanded cap) could stay in
        Interface/.steward-<token> forever. Called at the start of `place_change` and `recover`, with the
        installation lock held by their callers and the game already checked closed. Only direct children
        of Interface whose name fully matches WORKSPACE are considered. A workspace named by the pending
        journal is left for Recover. A candidate is deleted only when it is a real folder with this
        installation's ownership marker for its token, no link or reparse point at it or anywhere inside
        it, and the game still closed (checked again for each one); `discard_workspace` deletes its
        marker last. Anything else, or any error, leaves it where it is and returns a typed
        `workspace_kept` notice instead; nothing outside the workspace is touched.
        """
        notices = []
        pending = state.get("pending") if isinstance(state, dict) else None
        journal = pending.get("token") if isinstance(pending, dict) else None
        try:
            interface = safe_path(self.game.addons.parent)
            names = sorted(entry.name for entry in os.scandir(interface)) if interface.is_dir() else []
        except (StewardError, OSError) as error:
            self.workspace_notices = [{"issue_kind": "workspace_kept", "workspace": None,
                                       "reason": f"Kitguide could not look for leftover change workspaces: {error}."}]
            return self.workspace_notices
        for name in names:
            if not re.fullmatch(WORKSPACE, name) or (isinstance(journal, str) and name == f".steward-{journal}"):
                continue
            path = interface / name
            try:
                require(not is_link(path) and path.is_dir(), "it is a link or not a folder")
                marker = path / WORKSPACE_MARKER
                require(not is_link(marker) and marker.is_file(), "it has no Kitguide ownership marker")
                with marker.open("rb") as stream:
                    recorded = stream.read(4097)
                require(len(recorded) <= 4096 and self.owns_workspace(json.loads(recorded), name[len(".steward-"):]),
                        "its ownership marker is not this installation's")
                self.game.require_closed()
                discard_workspace(path, interface)
            except (StewardError, OSError, ValueError) as error:
                notices.append({"issue_kind": "workspace_kept", "workspace": name,
                                "reason": f"Kitguide left {name} in the Interface folder: {error}."})
        self.workspace_notices = notices
        return notices

    def place_change(self, state, old, prepare, apply_rows, expanded, action, *, consumed=None):
        """AW-11: the prepared files and the recovery copies are held in the shared space ledger.

        The prepared-files reservation ends once `prepare` has written them (they are then in free space
        itself); the recovery-copy reservation is admitted again by the re-check before the writes and
        held until the copies exist. Both are released however the change ends.
        """
        with Reservation() as prepared, Reservation() as recovery:
            return self._place_change(state, old, prepare, apply_rows, expanded, action, consumed, prepared, recovery)

    def _place_change(self, state, old, prepare, apply_rows, expanded, action, consumed, prepared_held, recovery_held):
        require(Game.find(self.game.root).same_installation(self.game),
                "The game was updated. Re-select its folder and review the addon again.")
        self.game.require_closed()
        self.sweep_workspaces(state)  # Before the space preflight: a swept workspace frees its bytes.
        token = uuid4().hex
        interface = safe_path(self.game.addons.parent)
        work = safe_path(interface / f".steward-{token}")
        recovery = safe_path(self.home / "recovery" / token)
        before = old["folders"] if old else {}
        self.protect(before)
        proofs = self.completed_proofs(state)
        recovery_need = (recovery, self.folder_bytes(self.game.addons, before), "addon recovery copies and records")
        needs, holds = [recovery_need], [recovery_held]
        if expanded is not None:
            needs.append((work, expanded, "prepared addon files"))
            holds.append(prepared_held)
        require_space(*needs, hold=holds)
        self.game.require_closed()
        work.mkdir(parents=True)
        journal_written = False
        try:
            # The ownership marker comes before any content, so a workspace left behind proves its owner.
            with (work / WORKSPACE_MARKER).open("x", encoding="utf-8") as marker:
                json.dump(self.workspace_owner(token), marker)
                marker.flush()
                os.fsync(marker.fileno())
            new = prepare(work / "new")
            prepared_held.release()  # The prepared files are on disk now; free space already shows them.
            self.check_scope(old, new, work / "new", restoring=action == "undo")
            require_space(recovery_need, hold=recovery_held)
            self.game.require_closed()
            (work / "old").mkdir()
            (work / "discard").mkdir()
            safe_path(self.game.addons).mkdir(exist_ok=True)
            after = new["folders"] if new else {}
            original_packages = state["packages"]
            state["pending"] = {"token": token, "before": before, "after": after,
                                "packages_before": original_packages, **self.recovery_target(),
                                "started_at": datetime.now(timezone.utc).isoformat()}
            self._write(state)
            journal_written = True
            self.checkpoint("journal_written")
            moved = []

            def refuse(message):
                # AW-12: nothing new is placed yet, so the change is withdrawn rather than left for Recover.
                nonlocal journal_written
                error = self.put_back(state, work, moved, message)
                journal_written = state["pending"] is not None
                raise error

            # Each owned folder is moved only while it still has the exact identity that was reviewed.
            for name in before:
                self.checkpoint("before_old_folder_saved")
                self.game.require_closed()
                source, saved = self.game.addons / name, work / "old" / name
                if not unchanged(source, before[name]):
                    refuse(f"{name} changed after this change was reviewed.")
                source.rename(saved)
                moved.append(name)
                if not unchanged(saved, before[name]):
                    refuse(f"{name} changed while it was being saved.")
                self.checkpoint("old_folder_saved")
            # No new folder is placed until every old one is saved and verified and every target is free.
            for name, identity in after.items():
                target = self.game.addons / name
                if is_link(target) or target.exists():
                    refuse(f"{name} appeared in AddOns during the change.")
                if not unchanged(work / "new" / name, identity):
                    refuse(f"The prepared files for {name} changed before they were placed.")
            for name, identity in after.items():
                self.game.require_closed()
                target, prepared = safe_path(self.game.addons / name), work / "new" / name
                require(not is_link(target) and not target.exists(),
                        f"{name} appeared during the change. Recover before retrying.")
                require(unchanged(prepared, identity),
                        f"The prepared files for {name} changed before they were placed. Recover before retrying.")
                prepared.rename(target)
                require(unchanged(target, identity), f"{name} failed the post-install file check.")
                self.checkpoint("new_folder_placed")
            packages = original_packages.copy()
            apply_rows(packages, new, token)
            recovery.mkdir(parents=True)
            for name in before:
                saved = work / "old" / name
                require(unchanged(saved, before[name]), f"The saved copy of {name} changed. Recover before retrying.")
                # Links are copied as links, so the check below refuses them instead of following them.
                shutil.copytree(saved, recovery / name, symlinks=True)
                require(ordinary_tree(recovery / name) == before[name], "Recovery copy failed verification.")
            receipt = recovery / "receipt.json"
            record = {**self.recovery_target(), "action": action,
                "completed_at": datetime.now(timezone.utc).isoformat(), "before": before, "after": after,
                "packages_before": original_packages, "packages_after": packages}
            if consumed:
                record["undo_of"] = consumed
            write_json(receipt, record)
            if consumed:
                proofs = [proof for proof in proofs if not isinstance(proof, dict) or proof.get("id") != consumed]
            elif action in {"update", "remove"}:
                proofs = [{"id": token, "sha256": digest(receipt)}, *proofs][:COMPLETED_LIMIT]
            self.checkpoint("before_commit")
            state["packages"] = packages
            state["pending"] = None
            state["last_recovery"] = token
            state["completed_history"] = proofs
            self._write(state)
            journal_written = False
            self.checkpoint("committed")
        finally:
            if not journal_written:
                self.cleanup_work(work, interface)
        return token

    def put_back(self, state, work, moved, message):
        """Withdraw a change whose reviewed folders differ, before any new folder is placed.

        Every folder already moved goes back where the user had it, never over anything that appeared there,
        and the journal is cleared so the library reads exactly as before. The journal is first narrowed to
        the folders Steward moved, so Recover never holds on a folder the user changed and Steward did not
        move. Each saved folder goes back only while it is an unlinked folder with exactly its recorded
        identity, checked immediately before and after its move. On any mismatch or failure, putting back
        stops and the narrowed journal stays: Recover restores a verified saved copy (`awaiting_restore`) and
        holds (`blocked`) on one that changed, leaving those bytes in the workspace. The journal is cleared
        only once every moved folder was verified back in AddOns. Returns the error to raise.
        """
        pending = state["pending"]
        try:
            if moved:
                state["pending"] = {**pending, "before": {name: pending["before"][name] for name in moved},
                                    "after": {}}
                self._write(state)
            for name in reversed(moved):
                self.game.require_closed()
                identity = pending["before"][name]
                target, saved = safe_path(self.game.addons / name), safe_path(work / "old" / name)
                require(not is_link(target) and not target.exists(), f"{name} appeared in AddOns.")
                require(unchanged(saved, identity), f"The saved copy of {name} changed in the change workspace.")
                saved.rename(target)
                require(unchanged(target, identity), f"{name} failed verification after it was put back.")
                self.checkpoint("old_folder_put_back")
            require(not any(safe_path(work / "old").iterdir()), "The change workspace is not empty.")
            state["pending"] = None
            self._write(state)
        except (StewardError, OSError) as error:
            failed = StewardError(f"{message} Steward could not put back every folder it had already moved. "
                                  "Recover the interrupted change.", issue_kind="changed_files")
            failed.__cause__ = error
            return failed
        return StewardError(f"{message} Its files were left where they were. Review this change again.",
                            issue_kind="changed_files")

    def checkpoint(self, point):
        """Interruption injection boundary for isolated acceptance tests."""

    def recovery_target(self):
        return {"game": str(self.game.root), "build": self.game.version}

    def same_game(self, recorded):
        """KG-01c: whether a game path recorded in a journal, receipt or workspace marker is this installation in
        any spelling (it may predate Game.find's canonical spelling, or come from the other interface)."""
        if not isinstance(recorded, str):
            return False
        if recorded == str(self.game.root):
            return True
        try:
            return same_path(recorded, self.game.root)
        except StewardError:
            return False

    def recorded_target(self, record):
        """Whether `record` carries this installation's recovery_target (KG-01c: its game in any spelling)."""
        return self.same_game(record.get("game")) and record.get("build") == self.game.version

    def recovery_work(self, pending):
        return self.game.addons.parent / f".steward-{pending['token']}"

    def cleanup_work(self, work, interface):
        # If the game reopened, leave workspace cleanup for a closed session.
        try:
            if work.exists():
                self.game.require_closed()
                discard_workspace(work, interface)
        except (StewardError, OSError):
            pass

    def recovery_folders(self, state):
        pending = state["pending"]
        before, after = pending["before"], pending["after"]
        names = sorted(before.keys() | after.keys(), key=str.casefold)
        bound = any(key in pending for key in self.recovery_target())
        packages = pending.get("packages_before", state["packages"])
        valid = (bool(names) and len({name.casefold() for name in names}) == len(names)
                 and (not bound or self.recorded_target(pending))
                 and (not bound or "packages_before" in pending)
                 and valid_packages(packages) and packages == state["packages"])
        if valid:
            owned = {name.casefold(): (name, value)
                     for row in packages.values() for name, value in row["folders"].items()}
            valid = all(owned.get(name.casefold()) == (name, value) for name, value in before.items())
            valid = valid and all(name in before or name.casefold() not in owned for name in after)
        work = self.recovery_work(pending)
        try:
            self.protect(names)
        except (StewardError, OSError, ValueError):
            valid = False
        folders = []
        for name in names:
            folder_state = "blocked"
            if valid:
                try:
                    current = ordinary_tree(self.game.addons / name)
                    backup = ordinary_tree(work / "old" / name)
                    discarded = ordinary_tree(work / "discard" / name)
                    previous, replacement = before.get(name), after.get(name)
                    if discarded is None or discarded == replacement:
                        if current == previous and backup is None:
                            folder_state = "previous"
                        elif backup == previous and current is None:
                            folder_state = "awaiting_restore"
                        elif backup == previous and current == replacement and discarded is None:
                            # Destination must already exist as a safe directory for this rename.
                            if safe_path(work / "discard").is_dir():
                                folder_state = "replacement"
                except (StewardError, OSError):
                    pass
            folders.append({"name": name, "state": folder_state})
        return folders

    def recovery_status(self):
        state = self.read()
        pending = state["pending"]
        result = {"pending": None, "last_recovered": None}
        if pending:
            folders = self.recovery_folders(state)
            result["pending"] = {
                "id": pending["token"], "started_at": recovery_datetime(pending.get("started_at")),
                "folders": folders, "can_recover": bool(folders) and all(row["state"] != "blocked" for row in folders),
            }
        receipt = state.get("last_interrupted_recovery")
        if (isinstance(receipt, dict) and self.same_game(receipt.get("game"))
                and isinstance(receipt.get("id"), str) and TOKEN.fullmatch(receipt["id"])
                and recovery_datetime(receipt.get("recovered_at")) and isinstance(receipt.get("folders"), list)
                and all(isinstance(name, str) for name in receipt["folders"])):
            result["last_recovered"] = {
                "id": receipt["id"], "recovered_at": receipt["recovered_at"], "folders": receipt["folders"],
            }
        return result

    def recover(self, expected=None):
        state = self.read()
        pending = state["pending"]
        require(pending, "There is no interrupted change.")
        require(expected is None or expected == pending["token"], "The interrupted change changed. Review recovery again.")
        require(Game.find(self.game.root).same_installation(self.game), "Re-select the current Forever client first.")
        self.game.require_closed()
        self.sweep_workspaces(state)  # Never the journal's own workspace: that one is restored below.
        interface = self.game.addons.parent
        work = self.recovery_work(pending)
        folders = self.recovery_folders(state)
        require(folders, "The pending transaction has no verified addon folders. Automatic recovery is held.")
        for row in folders:
            require(row["state"] != "blocked",
                    f"Recovery evidence for {row['name']} could not be verified. Automatic recovery is held.")
        for row in folders:
            name = row["name"]
            target = safe_path(self.game.addons / name)
            saved = safe_path(work / "old" / name)
            # Each move re-checks the exact recorded identity immediately before and after it. A mismatch
            # raises with the journal kept, so the next status reads that folder as `blocked`.
            if row["state"] == "replacement":
                discard = safe_path(work / "discard" / name)
                replacement = pending["after"].get(name)
                self.game.require_closed()
                require(unchanged(target, replacement) and not is_link(discard) and not discard.exists(),
                        f"{name} changed after recovery verification. Review recovery again.")
                target.rename(discard)
                require(unchanged(discard, replacement),
                        f"{name} failed verification after it was set aside. The interrupted change is still recorded.")
                self.checkpoint("recovery_replacement_saved")
            if row["state"] != "previous" and name in pending["before"]:
                previous = pending["before"][name]
                self.game.require_closed()
                require(unchanged(saved, previous) and not is_link(target) and not target.exists(),
                        f"{name} changed after recovery verification. Review recovery again.")
                saved.rename(target)
                require(unchanged(target, previous),
                        f"{name} failed recovery verification. The interrupted change is still recorded.")
                self.checkpoint("recovery_previous_restored")
        for row in folders:
            name = row["name"]
            require(ordinary_tree(self.game.addons / name) == pending["before"].get(name),
                    f"{name} failed recovery verification. The interrupted change is still recorded.")
        state["pending"] = None
        state["packages"] = pending.get("packages_before", state["packages"])
        token = pending["token"]
        state["last_interrupted_recovery"] = {
            "id": token, **self.recovery_target(), "recovered_at": datetime.now(timezone.utc).isoformat(),
            "folders": [row["name"] for row in folders],
        }
        self._write(state)
        self.cleanup_work(work, interface)
        result = {"message": "Restored and verified the addon files and library.", "receipt": token}
        if self.workspace_notices:
            result["workspace_notices"] = self.workspace_notices
        return result
