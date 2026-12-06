"""AW-11: the one declared supported-size policy for addon archives.

Every route that downloads, imports, audits or unpacks an addon ZIP reads these values at call time
(``size_policy.MAX_ARCHIVE_BYTES``, never a private copy), so one change here changes every route:
GitHub release metadata, the direct GitHub download, the developer preparation route
(prepare_updates), the CurseForge browser helpers (Python and the Firefox extension, whose
``MAX_ZIP_BYTES`` literal a test compares with this file), a manually chosen ZIP, a Downloads pickup
and the dashboard upload.

Why these values:

* ``MAX_ARCHIVE_BYTES`` (2 GiB compressed). Above the former 512 MiB cap, so a large voice or audio
  pack is no longer refused only for its size; below 4 GiB, so no route depends on ZIP64 offsets or
  on a 32-bit size field. Every route streams in fixed ``CHUNK_BYTES`` blocks, so memory does not grow
  with this number; disk use is checked per volume before each write (``portable_steward.storage``).
  The opt-in scale test (``AW11_SCALE=1``, tests/test_aw11_scale.py) measures a 640 MiB artifact
  through download, import, audit, review, placement, interruption and Recover.
* ``MAX_EXPANDED_BYTES`` (4 GiB). Twice the compressed cap: already-compressed audio barely shrinks,
  while text addons expand well under 2:1 on average. Review and placement need this many bytes
  free, so a larger number would only turn an archive bomb into a low-space refusal.
* ``MAX_ENTRY_BYTES`` (512 MiB). One file of an addon is loaded whole by the game; no ordinary addon
  file comes near this, and it bounds what one lying entry can make us write.
* ``MAX_ENTRIES`` (150,000) and the ratio rule (an entry over ``RATIO_MIN_BYTES`` may expand at most
  ``MAX_RATIO`` times its compressed size) are the earlier audit values, unchanged.
* ``MAX_CENTRAL_DIRECTORY_BYTES`` (32 MiB). Python's ``zipfile`` reads the whole central directory
  and builds one ``ZipInfo`` per record while it opens an archive, before any entry count can be
  checked. ``addon_files.zip_index_bounds`` therefore reads only the end records (at most the last
  65,557 bytes plus a 20-byte ZIP64 locator and its 56-byte record) and refuses an archive that
  declares more than ``MAX_ENTRIES`` entries or a central directory above this bound, before any
  ``zipfile`` call. The bound is ``MAX_ENTRIES`` records of about 224 bytes each: 46 fixed bytes plus
  about 178 bytes of name, extra field and comment. Measured addon releases (27 real archives, up to
  2,022 entries) average 83 bytes per record, and the largest average was 107 bytes, so an honest
  archive at the entry cap still fits more than twice over. Every central record is at least 46
  bytes, so a directory that understates its entry count still holds at most 32 MiB / 46 bytes,
  about 730,000 records. Measured on Python 3.13, ``zipfile`` builds that worst-case index with a
  peak under 300 MiB of Python memory (tracemalloc: 271 MiB for 729,444 empty-name records, 284 MiB
  for 633,102 records with 7-byte names). ``audit_archive`` then refuses the archive because its
  record count differs from the end record. The ``zipfile`` index cannot grow past that.

Downloads: a transfer fails as stalled when fewer than ``STALL_MIN_BYTES`` arrive in any
``STALL_SECONDS`` window (a silent socket times out after the same window). A slow transfer that
keeps progressing is never killed by a fixed wall-clock deadline; it only has to finish inside
``download_ceiling_seconds(size)``, a finite ceiling that grows with the declared size.

Free space while a transfer runs, in the one per-volume ledger of ``portable_steward.storage``:
* a writer Kitguide controls (``SpaceGuard``, used by ``addon_files.receive_file``): before the first
  byte and again every ``SPACE_CHECK_BYTES`` written, the next window (or, with a declared size, every
  byte still missing) must fit above the storage reserve. 64 MiB keeps the checks rare (at most 32 for a
  ZIP at the cap) while bounding how far an unknown-size transfer can run into a filling volume.
* a browser download (``BrowserReservation``): the browser writes before it reports, so the whole
  download, ``MAX_ARCHIVE_BYTES`` when no size is known up front, is reserved before the browser may
  start it and held until its finished size is verified; no progress report frees any of it.

Declaring a cap here is not a statement that any particular large addon is compatible: every archive
still passes the full archive review, compatibility, dependency and ownership checks.
"""

MiB = 1024**2
GiB = 1024**3

MAX_ARCHIVE_BYTES = 2 * GiB
MAX_EXPANDED_BYTES = 4 * GiB
MAX_ENTRY_BYTES = 512 * MiB
MAX_ENTRIES = 150_000
MAX_CENTRAL_DIRECTORY_BYTES = 32 * MiB
RATIO_MIN_BYTES = 10 * MiB
MAX_RATIO = 1000

CHUNK_BYTES = 1 * MiB
STALL_SECONDS = 60
STALL_MIN_BYTES = 64 * 1024
CEILING_BASE_SECONDS = 300
CEILING_MIN_RATE = 128 * 1024  # bytes per second, averaged over the whole transfer
SPACE_CHECK_BYTES = 64 * MiB


def download_ceiling_seconds(size=None):
    """The finite overall ceiling for one transfer of `size` bytes (the archive cap when unknown)."""
    size = MAX_ARCHIVE_BYTES if size is None else min(max(int(size), 0), MAX_ARCHIVE_BYTES)
    return CEILING_BASE_SECONDS + size / CEILING_MIN_RATE


def format_size(value):
    """A size as people read it: whole GiB or MiB when exact, otherwise MiB with one decimal."""
    for unit, name in ((GiB, "GiB"), (MiB, "MiB")):
        if value >= unit and value % unit == 0:
            return f"{value // unit:,} {name}"
    if value >= MiB:
        return f"{value / MiB:,.1f} MiB"
    return f"{value:,} bytes"


def exact_size(value):
    """A size with its exact byte count, e.g. "2 GiB (2,147,483,648 bytes)"."""
    readable = format_size(value)
    return readable if readable.endswith(" bytes") else f"{readable} ({value:,} bytes)"


def archive_limit():
    return exact_size(MAX_ARCHIVE_BYTES)


def expanded_limit():
    return exact_size(MAX_EXPANDED_BYTES)


def archive_size_problem(size):
    """None when a compressed archive of `size` bytes is inside the policy, else the reason."""
    if type(size) is not int or size <= 0:
        return "The addon ZIP is empty or its size is unknown."
    if size > MAX_ARCHIVE_BYTES:
        return f"Choose an addon ZIP no larger than {archive_limit()}; this one is {size:,} bytes."
    return None


def download_blocker():
    return (f"This ZIP exceeds the supported {format_size(MAX_ARCHIVE_BYTES)} download size. "
            "Choose a smaller publisher package.")


class ProgressWatch:
    """The stall and ceiling rule for one transfer, shared by every download route.

    `observe(received, total)` records the bytes received so far (and the size once it is announced);
    `problem()` returns None while the transfer may continue, else the reason to stop it:
    fewer than STALL_MIN_BYTES (or the bytes still missing, when fewer) arrived in the last
    STALL_SECONDS window, or the transfer passed `download_ceiling_seconds(total)`.
    """

    def __init__(self, clock, total=None, *, stall_seconds=None, ceiling_seconds=None):
        self.clock = clock
        self.stall = STALL_SECONDS if stall_seconds is None else stall_seconds
        self.fixed_ceiling = ceiling_seconds
        self.start = self.window = clock()
        self.received = self.window_base = 0
        self.total = total

    @property
    def ceiling(self):
        return download_ceiling_seconds(self.total) if self.fixed_ceiling is None else self.fixed_ceiling

    def observe(self, received, total=None):
        if total:
            self.total = total
        self.received = max(self.received, received or 0)

    def problem(self):
        now = self.clock()
        if now - self.start > self.ceiling:
            return f"did not finish within {self.ceiling:,.0f} seconds"
        if now - self.window >= self.stall:
            missing = (self.total - self.window_base) if self.total else STALL_MIN_BYTES
            if self.received - self.window_base < max(1, min(STALL_MIN_BYTES, missing)):
                return f"made almost no progress for {self.stall:g} seconds"
            self.window, self.window_base = now, self.received
        return None
