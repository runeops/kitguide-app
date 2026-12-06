"""Shared deterministic filesystem and addon archive inspection."""

from __future__ import annotations

from collections import namedtuple
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import tempfile
import time
import zipfile
import zlib
from http.client import HTTPException

import size_policy


class StewardError(Exception):
    def __init__(self, message, *, issue_kind=None):
        super().__init__(message)
        self.issue_kind = issue_kind


def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    return h.hexdigest()
def read_json(path):
    with open(path,encoding='utf-8-sig') as f:return json.load(f)
def write_json(path,data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    # Local receipts only. Atomically replace the file rather than partially writing it.
    fd,tmp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(data,f,indent=2);f.write('\n')
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def is_link(path):
    try:s=path.lstat()
    except FileNotFoundError:return False
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s,'st_file_attributes',0)&0x400)
class LinkedPath(StewardError):
    """A path, or one of its ancestors, is a link or Windows reparse point (junction, symlink, mount point)."""


class PathUnavailable(StewardError):
    """KG-01c: a location that must exist could not be found or opened, so it has no canonical identity yet."""


def safe_path(path):
    path=Path(os.path.abspath(os.path.expanduser(str(path))))
    for part in (path,*path.parents):
        if is_link(part):raise LinkedPath(f'Link or Windows reparse point requires a separate reviewed workflow: {part}')
    return path


# KG-01c: canonical path identity. A game root, AddOns folder, executable, manager profile or receipt can be
# recorded or selected in a Windows 8.3 spelling (C:\PROGRA~2\WORLDO~1) or another case, while the OS reports
# processes, and resolved paths come back, in the long form. Every class-A compare (selection, record and
# compare time) goes through canonical_path, or through values it already produced, so one installation has
# one spelling. It never bare-resolves a recorded path: links are refused on the spelling as given first.

def _resolve_existing(path):
    """The OS's final spelling of an existing path: 8.3 components expanded, true case (Windows), no links."""
    return path.resolve(strict=True)


def canonical_path(path,*,must_exist=True):
    """KG-01c: the one identity of a recorded or selected location.

    1. The spelling as given must be absolute and free of `..` (refused otherwise, never normalized away).
    2. safe_path lstats it and every ancestor *in that spelling*: a link or reparse point is refused before
       anything is resolved, so resolving can never follow or hide a junction.
    3. The existing path is resolved (Path.resolve(strict=True): GetFinalPathNameByHandleW on Windows, which
       expands 8.3 names and returns the true case).
    4. The canonical spelling is checked for links again.
    With must_exist=False a path that does not exist yet (a new destination) is the canonical spelling of its
    nearest existing ancestor plus the remaining components, which step 2 already checked. Raises LinkedPath,
    PathUnavailable (missing or unreadable) or StewardError (relative or traversal).
    """
    given=Path(str(path))
    if not given.is_absolute() or '..' in given.parts:
        raise StewardError(f'Expected an absolute path without traversal: {path}')
    given=safe_path(given)
    existing,remainder=given,[]
    if not must_exist:
        while not os.path.lexists(existing) and existing.parent!=existing:
            remainder.insert(0,existing.name);existing=existing.parent
    try:canonical=_resolve_existing(existing)
    except (OSError,RuntimeError) as error:
        raise PathUnavailable(f'Location unavailable: {given}') from error
    return safe_path(canonical.joinpath(*remainder))


def same_path(first,second):
    """KG-01c: whether two spellings name the same existing location (each through canonical_path)."""
    return os.path.normcase(canonical_path(first))==os.path.normcase(canonical_path(second))


def under_root(path,root):
    """KG-01c: whether `path` is `root` or inside it, both through canonical_path (must_exist=False for `path`)."""
    path,root=canonical_path(path,must_exist=False),canonical_path(root)
    return os.path.normcase(path)==os.path.normcase(root) or Path(os.path.normcase(path)).is_relative_to(os.path.normcase(root))


def _spelling_key(text):
    return os.path.normcase(os.path.normpath(str(text))).casefold()


def location_keys(path):
    """KG-01c: comparison keys for a selected or recorded location in a process gate: its spelling as given and,
    when it exists, its canonical spelling. A link is refused (LinkedPath), never followed; a location that
    cannot be canonicalized now (missing, relative) keeps only its given spelling, as before KG-01c."""
    keys={_spelling_key(path)}
    try:keys.add(_spelling_key(canonical_path(path)))
    except LinkedPath:raise
    except StewardError:pass
    return keys


def _long_path_name(text):
    """Windows' long spelling of an existing path (GetLongPathNameW), or None when Windows cannot expand it.
    Off Windows there are no short names: the spelling is returned unchanged."""
    if os.name!='nt':return text
    import ctypes
    from ctypes import wintypes
    kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
    get_long=kernel32.GetLongPathNameW
    get_long.argtypes=(wintypes.LPCWSTR,wintypes.LPWSTR,wintypes.DWORD)
    get_long.restype=wintypes.DWORD
    size=get_long(text,None,0)
    if not size:return None
    buffer=ctypes.create_unicode_buffer(size)
    written=get_long(text,buffer,size)
    return buffer.value if 0<written<size else None


def _final_path(text):
    """The OS's final spelling of the nearest ancestor of `text` (itself first) that opens, joined with the
    components below it as reported; None when nothing on the path opens (an unavailable drive or share).
    Each step is os.path.realpath(strict=True), the same primitive canonical_path uses for the game root
    (GetFinalPathNameByHandleW on Windows: 8.3 names expanded, true case)."""
    head,tail=str(text),[]
    while head:
        try:return os.path.join(os.path.realpath(head,strict=True),*tail)
        except (OSError,ValueError):pass
        parent,name=os.path.split(head)
        if parent==head:return None
        if name:tail.insert(0,name)
        head=parent
    return None


def process_path_keys(executable,*,fail_closed=True):
    """KG-01c: comparison keys for a process's reported ExecutablePath: as reported, its long form
    (GetLongPathNameW), for write gates its final path (_final_path), and its resolved form.

    GetLongPathNameW fails for any path that does not exist (an exe that exited, was renamed by an updater or
    is a test fixture) or cannot be looked up, so its failure alone says nothing about where the process is.
    For write gates (`fail_closed`, the default) the location is proven instead with _final_path, and None (the
    gate blocks) is returned only when expansion failed and either the spelling contains `~` (a possible 8.3
    alias, as before) or nothing on the path opens at all.

    Why a tilde-free alias of the game root R cannot evade a write gate (a short name set by hand with
    fsutil file setshortname needs no `~`): the gate's root keys include R's canonical spelling, which
    canonical_path just obtained by opening R. A process inside R is reported as some spelling of R plus a
    tail. Walking that path leaf-upward reaches the spelling of R at the latest, and it opens because R does.
    The kernel returns its long final name, so that key starts with R and the gate blocks, even when
    GetLongPathNameW fails and the exe itself cannot be opened.

    Why a missing or inaccessible exe elsewhere does not block: the walk stops at its nearest ancestor that
    opens, which is outside R, so no key starts with R. (If that ancestor is R or inside it, the key does start
    with R and the process blocks, as it should.)

    Residual limit: a spelling that stopped naming R after the process started (a removed junction or short
    name) is not recognized; a removed subst drive or unavailable share opens nothing and so blocks.
    With fail_closed=False (running_game, not a write gate) the rule is unchanged: a possible 8.3 alias (`~`)
    returns None, any other unexpandable path is compared by spelling and realpath. Off Windows nothing fails
    to expand."""
    text=str(executable)
    keys={_spelling_key(text)}
    expanded=_long_path_name(text)
    if expanded is not None:keys.add(_spelling_key(expanded))
    elif '~' in text:return None
    if fail_closed:
        final=_final_path(text)
        if final is not None:keys.add(_spelling_key(final))
        elif expanded is None:return None
    try:keys.add(_spelling_key(os.path.realpath(text)))
    except (OSError,ValueError):pass
    return keys


def process_matches(executable,*,files=(),roots=(),fail_closed=True):
    """KG-01c: whether a process's ExecutablePath is one of `files` or inside one of `roots` (key sets from
    location_keys), in any spelling. An empty path never matches here: callers check process names first and
    an unreported path is not evidence of anything. A path process_path_keys cannot prove outside the game
    matches when `fail_closed` (write gates)."""
    if not executable:return False
    keys=process_path_keys(executable,fail_closed=fail_closed)
    if keys is None:return fail_closed
    files=set(files)
    prefixes={root.rstrip('\\/')+os.sep for root in roots}
    return any(key in files or any(key.startswith(prefix) for prefix in prefixes) for key in keys)

def walk_files(root):
    root=safe_path(root)
    if not root.is_dir():raise StewardError(f'Not a directory: {root}')
    result=[]
    for current,dirs,files in os.walk(root,followlinks=False):
        for name in dirs+files:
            child=Path(current)/name
            if is_link(child):raise StewardError(f'Linked content is not copied or followed: {child}')
        for name in sorted(files):
            child=Path(current)/name
            if not child.is_file():raise StewardError(f'Non-regular file: {child}')
            result.append(child)
    return sorted(result)

def tree_state(root):
    root=safe_path(root)
    return {p.relative_to(root).as_posix():{'size':p.stat().st_size,'sha256':digest(p)} for p in walk_files(root)}

def parse_toc(path):
    fields={}
    with open(path,encoding='utf-8-sig',errors='replace') as f:
        for line in f:
            m=re.match(r'##\s*([^:]+):\s*(.*)',line)
            if m and m.group(1).strip().lower() in {'title','version','interface','dependencies','requireddeps','optionaldeps','loadondemand','allowloadgametype','x-curse-project-id','x-wago-id'}:
                fields[m.group(1).strip()]=m.group(2).strip()
    return fields


RESERVED={'con','prn','aux','nul',*[f'com{i}' for i in range(1,10)],*[f'lpt{i}' for i in range(1,10)]}
BAD_EXT={'.exe','.com','.dll','.msi','.ps1','.psm1','.bat','.cmd','.vbs','.js','.sh','.py','.scr','.lnk'}
QUESTIE_DATA_TOCS = {f"QuestieDB/QuestieDB_{flavor}.toc" for flavor in
                    ("Camelot", "Mists", "TBC", "Vanilla", "Forever", "Wrath", "Cata")}

def require_archive_size(size):
    """AW-11: the one compressed-size rule (size_policy) every route applies before trusting an archive."""
    problem=size_policy.archive_size_problem(size)
    if problem:raise StewardError(problem,issue_kind='invalid_archive')


def invalid_archive(message):
    return StewardError(message,issue_kind='invalid_archive')


class NotZipArchive(StewardError):
    """The file has no ZIP end record at all (as opposed to a ZIP whose records cannot be trusted)."""

    def __init__(self, message='This file is not a ZIP archive.'):
        super().__init__(message, issue_kind='invalid_archive')


ZipIndex=namedtuple('ZipIndex','entries cd_size cd_offset end_offset zip64')
_EOCD=struct.Struct('<4s4H2LH'); _EOCD_SIG=b'PK\x05\x06'
_Z64_LOCATOR=struct.Struct('<4sLQL'); _Z64_LOCATOR_SIG=b'PK\x06\x07'
_Z64_EOCD=struct.Struct('<4sQ2H2L4Q'); _Z64_EOCD_SIG=b'PK\x06\x06'
_CENTRAL_RECORD_MIN=46
_MAX_COMMENT=0xFFFF


def _read_exact(handle,offset,size):
    handle.seek(offset)
    data=handle.read(size)
    if len(data)!=size:raise invalid_archive('The ZIP is truncated: its end records are incomplete.')
    return data


def zip_index_bounds(path):
    """AW-11: check a ZIP's end records before zipfile reads its central directory.

    zipfile.ZipFile reads the whole central directory into memory and builds one ZipInfo per record
    while it opens the file, so an entry-count limit checked afterwards comes too late. This reads only
    the end of central directory record (from the last 22 + 65,535 bytes), the ZIP64 locator and the
    ZIP64 end record (20 + 56 bytes) if there is one, in a fixed number of reads. It refuses, with a
    typed `invalid_archive` StewardError, any archive whose end records are missing, truncated,
    multi-disk or inconsistent, or that declares more than `size_policy.MAX_ENTRIES` entries or a central
    directory above `size_policy.MAX_CENTRAL_DIRECTORY_BYTES`. Returns a ZipIndex.

    The end record is the one zipfile itself would use: the last 22 bytes when they are an end record
    without a comment, otherwise the last signature in the tail. It is accepted only when its comment
    length reaches exactly to the end of the file. A record found by a signature inside a comment or
    inside data would not reach the end, so the archive is refused rather than read some other way.
    """
    try:
        with open(path,'rb') as handle:
            size=os.fstat(handle.fileno()).st_size
            if size<_EOCD.size:raise NotZipArchive()
            tail=_read_exact(handle,size-_EOCD.size,_EOCD.size)
            if tail[:4]==_EOCD_SIG and tail[-2:]==b'\0\0':
                end=size-_EOCD.size
            else:
                base=max(0,size-_EOCD.size-_MAX_COMMENT)
                tail=_read_exact(handle,base,size-base)
                start=tail.rfind(_EOCD_SIG)
                if start<0:raise NotZipArchive()
                end=base+start
                tail=tail[start:start+_EOCD.size]
                if len(tail)!=_EOCD.size:raise invalid_archive('The ZIP end record is truncated.')
            (_,disk,cd_disk,disk_entries,entries,cd_size,cd_offset,comment)=_EOCD.unpack(tail)
            if end+_EOCD.size+comment!=size:
                raise invalid_archive('The ZIP end record does not reach the end of the file; it may be a signature inside a comment or data.')
            saturated=0xFFFF in (disk,cd_disk,disk_entries,entries) or 0xFFFFFFFF in (cd_size,cd_offset)
            locator=end-_Z64_LOCATOR.size
            found=locator>=0 and _read_exact(handle,locator,_Z64_LOCATOR.size)
            zip64=bool(found) and found[:4]==_Z64_LOCATOR_SIG
            if saturated and not zip64:raise invalid_archive('The ZIP end record refers to a ZIP64 record that is missing.')
            if zip64:
                _,z64_disk,record,disks=_Z64_LOCATOR.unpack(found)
                if z64_disk!=0 or disks>1:raise invalid_archive('ZIP archives split across several disks are not supported.')
                if record+_Z64_EOCD.size>locator:raise invalid_archive('The ZIP64 locator points outside the file or past itself.')
                (sig,record_size,_,_,disk,cd_disk,disk_entries,entries,cd_size,cd_offset)=_Z64_EOCD.unpack(
                    _read_exact(handle,record,_Z64_EOCD.size))
                if sig!=_Z64_EOCD_SIG:raise invalid_archive('The ZIP64 end record is missing where its locator points.')
                if record_size<_Z64_EOCD.size-12 or record+12+record_size!=locator:
                    raise invalid_archive('The ZIP64 end record declares an impossible size.')
                end=record
    except OSError as error:
        raise invalid_archive(f'The ZIP could not be read ({error.strerror or error}).') from error
    if disk!=0 or cd_disk!=0:raise invalid_archive('ZIP archives split across several disks are not supported.')
    if disk_entries!=entries:raise invalid_archive('The ZIP end record declares inconsistent entry counts.')
    if entries>size_policy.MAX_ENTRIES:raise StewardError(f'Archive has more than {size_policy.MAX_ENTRIES:,} entries, too many for automatic review.',issue_kind='invalid_archive')
    if cd_size>size_policy.MAX_CENTRAL_DIRECTORY_BYTES:
        raise invalid_archive(f'The ZIP central directory is {cd_size:,} bytes; automatic review reads at most {size_policy.exact_size(size_policy.MAX_CENTRAL_DIRECTORY_BYTES)}.')
    if cd_size<entries*_CENTRAL_RECORD_MIN:raise invalid_archive('The ZIP central directory is too small for the entries it declares.')
    if cd_offset+cd_size>end:raise invalid_archive('The ZIP central directory extends past its end record.')
    return ZipIndex(entries,cd_size,cd_offset,end,zip64)


class DownloadStalled(StewardError):
    """AW-11: a transfer made no progress for the policy's stall window, or passed its overall ceiling."""

    def __init__(self, message):
        super().__init__(message, issue_kind='publisher_interaction')


def manual_route_fixes(error):
    """AW-11: whether downloading by hand from the publisher page can fix this failed background download.

    True for an untyped fetch or HTTP failure and for `publisher_interaction` (a stall, the ceiling, an
    interrupted transfer, a publisher challenge). False for any other typed cause, such as `low_space`,
    `storage_unavailable`, or `invalid_archive` for bytes beyond or short of the declared size. Those
    keep their own kind, so the next action they show is theirs (free space, check storage, review the
    archive), not "open the publisher page".
    """
    return getattr(error,'issue_kind',None) in (None,'publisher_interaction')


def stream_reader(source):
    """`read1` when the source has it: returns what arrived instead of blocking for a whole chunk."""
    return getattr(source,'read1',None) or source.read


def receive_file(read,path,*,expected=None,what='download',progress=None,stall_seconds=None,ceiling_seconds=None,
                 clock=time.monotonic,probe_end=True,activity=None):
    """Stream `read(n)` into the new file `path` in policy-sized chunks. Returns (bytes, sha256 hex).

    AW-11 rules, shared by every download and import route:
    * `expected` (a declared size) must be inside the policy; then exactly that many bytes are accepted,
      and more or fewer is `invalid_archive`. Without one, at most the policy cap is accepted. After the
      declared size one more read must find the end (`probe_end`); a caller whose source is framed by
      that size and would block there instead (a request body on a kept-alive socket) passes False.
    * fewer than STALL_MIN_BYTES in any STALL_SECONDS window, a silent source (the caller's socket timeout
      is the same window), or exceeding the size-derived overall ceiling is `DownloadStalled`. A slow
      transfer that keeps progressing is not stopped by a fixed wall-clock deadline.
    * Free space on the destination volume is the running `portable_steward.storage.SpaceGuard` rule
      (named `activity` in its message): checked before the file is created, then before each write that
      passes the last confirmed window, so a source without a declared size cannot fill the volume past
      the reserve; its reservation in the one per-volume ledger also counts against every other writer
      running at the same time, and is released when this returns or raises. Low space is the guard's
      typed `low_space` StewardError.
    * On any failure the partial file is removed, so no later run can mistake it for a complete one;
      nothing here resumes a partial transfer.
    """
    from portable_steward.storage import SpaceGuard  # storage imports this module
    if expected is not None:require_archive_size(expected)
    target=size_policy.MAX_ARCHIVE_BYTES if expected is None else expected
    watch=size_policy.ProgressWatch(clock,expected,stall_seconds=stall_seconds,ceiling_seconds=ceiling_seconds)
    hasher=hashlib.sha256(); count=0
    path=Path(path)
    space=SpaceGuard(path.parent,activity or f'the {what}',expected)
    try:space.observe(0,upcoming=0)  # before the file exists
    except BaseException:
        space.close();raise
    try:
        with path.open('xb') as sink:
            while True:
                want=min(size_policy.CHUNK_BYTES,target-count+(expected is None or probe_end))
                if not want:break
                try:block=read(want)
                except TimeoutError as error:
                    raise DownloadStalled(f'The {what} received nothing for {watch.stall:g} seconds and was stopped.') from error
                except (OSError,HTTPException) as error:
                    raise StewardError(f'The {what} was interrupted after {count:,} bytes.',issue_kind='publisher_interaction') from error
                if not block:break
                count+=len(block)
                if count>target:
                    raise invalid_archive(f'The {what} is larger than its declared {target:,} bytes.' if expected is not None
                                          else f'The {what} is larger than {size_policy.archive_limit()}.')
                space.observe(count-len(block),upcoming=len(block))
                # Flushed before the ledger is told, so a byte counted as written is in free space already.
                sink.write(block);sink.flush();space.wrote(count);hasher.update(block)
                if progress:progress(count,expected)
                watch.observe(count)
                problem=watch.problem()
                if problem and count<target:raise DownloadStalled(f'The {what} {problem} and was stopped.')
        if expected is not None and count!=expected:
            raise invalid_archive(f'The {what} stopped after {count:,} of {expected:,} bytes.')
        if not count:raise invalid_archive(f'The {what} is empty.')
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        space.close()  # The shared ledger reservation is released however the transfer ends.
    return count,hasher.hexdigest()


def check_declared_sizes(info,archive_bytes,offsets):
    """AW-11: refuse central-directory sizes no honest archive of `archive_bytes` bytes can have."""
    name=info.filename
    if info.file_size<0 or info.compress_size<0 or info.header_offset<0:raise invalid_archive(f'Archive entry {name} declares a negative size.')
    if info.file_size>size_policy.MAX_ENTRY_BYTES:raise invalid_archive(f'Archive entry {name} is {info.file_size:,} bytes; one file may be at most {size_policy.exact_size(size_policy.MAX_ENTRY_BYTES)}.')
    if info.is_dir() and (info.file_size or info.compress_size>2):raise invalid_archive(f'Archive folder entry {name} declares file contents.')
    if info.compress_type==zipfile.ZIP_STORED and info.compress_size!=info.file_size:raise invalid_archive(f'Archive entry {name} declares inconsistent stored sizes.')
    if info.header_offset+info.compress_size>archive_bytes:raise invalid_archive(f'Archive entry {name} declares more data than the ZIP contains.')
    if info.header_offset in offsets:raise invalid_archive(f'Archive entries share stored data ({name}).')
    offsets.add(info.header_offset)


def copy_entry(bundle,info,write=None):
    """Stream one entry in policy-sized chunks and count the bytes it actually yields.

    zipfile stops an entry at its declared size and accepts a short one whose CRC was crafted to match,
    so the entry is opened with a limit one byte above its declared size: an entry that yields more or
    fewer bytes than its central-directory record, or a damaged one, raises a typed `invalid_archive`
    StewardError. Returns the byte count (always the declared size).
    """
    probe=copy.copy(info); probe.file_size=info.file_size+1
    count=0
    try:
        with bundle.open(probe) as source:
            while block:=source.read(size_policy.CHUNK_BYTES):
                count+=len(block)
                if count>info.file_size:raise invalid_archive(f'Archive entry {info.filename} expands beyond its declared {info.file_size:,} bytes.')
                if write:write(block)
    except (zipfile.BadZipFile,zlib.error,EOFError,NotImplementedError,RuntimeError) as error:
        if count>info.file_size:raise invalid_archive(f'Archive entry {info.filename} expands beyond its declared {info.file_size:,} bytes.') from error
        raise invalid_archive(f'Archive entry {info.filename} is damaged or does not match its declared contents.') from error
    if count!=info.file_size:raise invalid_archive(f'Archive entry {info.filename} yields {count:,} bytes, not its declared {info.file_size:,}.')
    return count


def expanded_cap(max_bytes=None):
    """A caller may only lower the declared expanded-size cap, never raise it."""
    return size_policy.MAX_EXPANDED_BYTES if max_bytes is None else min(max_bytes,size_policy.MAX_EXPANDED_BYTES)


def audit_archive(archive,protected=(),max_bytes=None,*,large_tocs=(),protected_fragments=()):
    archive=safe_path(archive); seen=set(); files=[]; toc_paths=[]; total=0
    max_bytes=expanded_cap(max_bytes)
    archive_bytes=archive.stat().st_size; offsets=set(); compressed=0
    require_archive_size(archive_bytes)
    index=zip_index_bounds(archive)  # Before zipfile builds its index of the central directory.
    protected={x.casefold() for x in protected}
    protected_fragments=tuple(fragment.casefold() for fragment in protected_fragments)
    with zipfile.ZipFile(archive) as z:
        if len(z.infolist())>size_policy.MAX_ENTRIES:raise StewardError(f'Archive has more than {size_policy.MAX_ENTRIES:,} entries, too many for automatic review.')
        if len(z.infolist())!=index.entries:raise invalid_archive('The ZIP central directory holds a different number of entries than its end record declares.')
        for info in z.infolist():
            name=info.filename.replace('\\','/')
            parts=name.rstrip('/').split('/')
            if not name or name.startswith('/') or any(part in ('','.','..') or ':' in part for part in parts):raise StewardError(f'Unsafe archive path: {name}')
            if any(part.rstrip(' .')!=part or any(ord(c)<32 for c in part) or any(c in part for c in '<>"|?*') or part.split('.')[0].casefold() in RESERVED for part in parts):raise StewardError(f'Unsafe Windows name: {name}')
            if any(part.casefold() in protected or any(fragment in part.casefold() for fragment in protected_fragments) for part in parts):raise StewardError(f'Protected project collision: {name}')
            folded=name.rstrip('/').casefold()
            if folded in seen:raise StewardError(f'Duplicate/case-colliding archive path: {name}')
            seen.add(folded)
            mode=info.external_attr>>16
            if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0,stat.S_IFREG,stat.S_IFDIR):raise StewardError(f'Archive link or special file: {name}')
            if info.flag_bits&1:raise StewardError('Encrypted archive requires manual review.')
            check_declared_sizes(info,archive_bytes,offsets)
            compressed+=info.compress_size
            if compressed>archive_bytes:raise invalid_archive('Archive entries declare more compressed data than the ZIP contains.')
            if PurePosixPath(name).suffix.lower() in BAD_EXT:raise StewardError(f'Unexpected executable/script requires manual review: {name}')
            total+=info.file_size
            if total>max_bytes:raise StewardError(f'Archive expands beyond the {size_policy.format_size(max_bytes)} review limit.')
            if info.file_size>size_policy.RATIO_MIN_BYTES and info.file_size>max(1,info.compress_size)*size_policy.MAX_RATIO:raise StewardError('Suspicious compression ratio.')
            if info.is_dir():continue
            files.append(name)
            if name.lower().endswith('.toc'):
                limit=64*1024**2 if name in large_tocs else 1024**2
                if info.file_size>limit:raise StewardError(f'Addon file list {name} is {info.file_size:,} bytes; its review limit is {limit:,} bytes.')
                # Reading validates this entry's CRC and exact size; full extraction is delegated to the manager.
                copy_entry(z,info)
                toc_paths.append(PurePosixPath(name))
        if not toc_paths:raise StewardError('No addon TOC found.')
        # Every addon folder must have a direct TOC. A library may also carry
        # its own nested TOC inside an addon folder; it is not another addon.
        direct_tocs=[t for t in toc_paths if len(t.parts)==2]
        wrapper=None
        if not direct_tocs:
            wrapper_candidates=[t for t in toc_paths if len(t.parts)==3]
            if not wrapper_candidates or len({t.parts[0] for t in wrapper_candidates})!=1:raise StewardError('TOCs are not directly inside addon folders, or nested layouts are mixed.')
            wrapper=wrapper_candidates[0].parts[0]
            direct_tocs=wrapper_candidates
        folders=sorted({t.parts[1] if wrapper else t.parts[0] for t in direct_tocs})
        normalized=[]
        for name in files:
            parts=PurePosixPath(name).parts
            if wrapper:
                if parts[0]!=wrapper or len(parts)<3:raise StewardError('Unexpected file outside packaging wrapper.')
                parts=parts[1:]
            if len(parts)<2 or parts[0] not in folders:raise StewardError('Unowned root content in archive; review before installation.')
            normalized.append('/'.join(parts))
        # Reject file-vs-directory prefix conflicts, including case variants.
        nf={n.casefold() for n in normalized}
        for name in nf:
            for parent in PurePosixPath(name).parents:
                if str(parent)!='.' and str(parent) in nf:raise StewardError('Archive file/directory prefix collision.')
    return {'archive':str(archive),'sha256':digest(archive),'expanded_bytes':total,'files':len(files),'addon_folders':folders,'wrapper_to_strip':wrapper,'status':'archive_structure_passed','compatibility':'not_verified','runtime':'not_tested'}
