"""Free-space preflight for scoped Kitguide writes."""

import ctypes
import os
from pathlib import Path
import shutil
import threading
import weakref

from addon_files import StewardError, invalid_archive, safe_path
import size_policy


RESERVE_BYTES = 16 * 1024**2


def volume_for(path):
    """Identify a volume without inferring it from the spelling of a path."""
    if os.name != "nt":
        return path.stat().st_dev
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    volume_path = ctypes.create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(str(path), volume_path, len(volume_path)):
        raise ctypes.WinError(ctypes.get_last_error())
    volume_id = ctypes.create_unicode_buffer(64)
    if not kernel.GetVolumeNameForVolumeMountPointW(volume_path, volume_id, len(volume_id)):
        raise ctypes.WinError(ctypes.get_last_error())
    return volume_id.value.casefold()


# AW-11: the one process-wide reservation ledger. Writers running at the same time (prepare_updates'
# three GitHub transfers and its Firefox stage, a dashboard upload during a job, replacement staging)
# each hold a Reservation for bytes they were admitted to write and have not written yet, keyed by
# `volume_for`. Every check, one-off or running, passes only when free space covers the reserve, its own
# need and every other outstanding reservation on that volume. Bytes a writer Kitguide controls has
# flushed are in free space itself, so its reservation counts only `reserved - written`; a browser
# download (BrowserReservation) never records any as written and holds all of it until it is verified. The lock covers measuring free space and
# admitting, so two writers cannot both be admitted against the same free bytes. Holders release in
# `finally`; the ledger holds them weakly as well, so a holder that is dropped without releasing (a
# programming error) cannot keep bytes reserved for the rest of a long-running dashboard process.
_LEDGER_LOCK = threading.RLock()
_LEDGER = {}  # volume key -> WeakSet of Reservation


class Reservation:
    """Bytes one writer was admitted to write on one volume (`reserved`) and how many it has written.

    Admitted only through `require_space(..., hold=reservation)`. `wrote(n)` records bytes now on disk,
    so the outstanding part shrinks as they land; `release()` (also on leaving a `with` block) removes
    it from the ledger. Every holder releases in `finally`, so success, failure, cancel and
    KeyboardInterrupt all leave the ledger as it was.
    """

    def __init__(self):
        self.key, self.reserved, self.written, self.released = None, 0, 0, False

    @property
    def outstanding(self):
        return max(self.reserved - self.written, 0)

    def wrote(self, written):
        with _LEDGER_LOCK:
            self.written = max(self.written, written)

    def shrink(self, reserved):
        """Lower what is reserved (never raise it: growing needs a new check through `require_space`)."""
        with _LEDGER_LOCK:
            self.reserved = min(self.reserved, reserved)

    def _detach(self):
        holders = _LEDGER.get(self.key)
        if holders is not None:
            holders.discard(self)
            if not holders:
                _LEDGER.pop(self.key, None)
        self.key, self.reserved = None, self.written

    def release(self):
        """Final: a released reservation is never admitted again (a late report cannot re-reserve)."""
        with _LEDGER_LOCK:
            self._detach()
            self.released = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()


def _prune():
    for key in [key for key, holders in _LEDGER.items() if not holders]:
        del _LEDGER[key]  # Every holder of this volume is gone.


def outstanding(key):
    """Bytes reserved on volume `key` and not yet written (0 when nothing holds a reservation)."""
    with _LEDGER_LOCK:
        _prune()
        return sum(held.outstanding for held in _LEDGER.get(key, ()))


def require_space(*needs, hold=None):
    """Check (destination, additional bytes, activity) needs with one reserve per volume.

    Every outstanding ledger reservation on the same volume counts as already used. With `hold` the
    needs are also admitted into the ledger: a Reservation for a single need, or a sequence aligned with
    `needs` (None for a need checked only). Each held need replaces what its Reservation reserved
    before, measured from the bytes it has written, so a writer never counts its own bytes twice.
    """
    holds = list(hold) if isinstance(hold, (list, tuple)) else [hold]
    if hold is not None and len(holds) != len(needs):
        raise ValueError("Each held reservation needs exactly one destination.")
    holds = (holds + [None] * len(needs))[:len(needs)]
    with _LEDGER_LOCK:
        if any(held is not None and held.released for held in holds):
            raise ValueError("This transfer's space reservation was already released.")
        _prune()
        volumes, admitted = {}, []
        for (destination, additional_bytes, activity), held in zip(needs, holds):
            if additional_bytes < 0:
                raise ValueError("Additional storage cannot be negative.")
            path = safe_path(Path(destination))
            while not path.exists() and path.parent != path:
                path = path.parent
            try:
                key = volume_for(path)
                free = shutil.disk_usage(path).free
            except OSError as error:
                raise StewardError(f"Could not check available space for {activity}.",
                                   issue_kind="storage_unavailable") from error
            total, least_free, activities, drive = volumes.get(key, (RESERVE_BYTES, free, [], path.drive))
            volumes[key] = (total + additional_bytes, min(least_free, free), [*activities, activity], drive)
            if held is not None:
                admitted.append((held, key, additional_bytes))

        mine = {id(held) for held, _, _ in admitted}
        for key, (total, free, activities, drive) in volumes.items():
            total += sum(other.outstanding for other in _LEDGER.get(key, ()) if id(other) not in mine)
            if free < total:
                to_free = (total - free + 1024**2 - 1) // 1024**2
                location = f" on {drive}" if drive else ""
                raise StewardError(f"Free at least {to_free:,} MiB{location} for {' and '.join(activities)}, then retry.",
                                   issue_kind="low_space")

        for held, key, additional_bytes in admitted:
            if held.key != key:
                held._detach()
                held.key = key
                _LEDGER.setdefault(key, weakref.WeakSet()).add(held)
            held.reserved = held.written + additional_bytes


def reserve(destination, additional_bytes, activity):
    """Check and hold `additional_bytes` on the volume of `destination`; use as `with reserve(...) as held:`."""
    held = Reservation()
    require_space((destination, additional_bytes, activity), hold=held)
    return held


class SpaceGuard:
    """AW-11: the running free-space rule for a writer Kitguide itself controls.

    Only `addon_files.receive_file` uses it (GitHub, prepare_updates, a chosen ZIP, the dashboard
    upload): Python writes every block itself, asks before writing it and flushes it before recording
    it, so shrinking the reservation by the bytes written is sound. A browser is not such a writer; the
    browser routes use `BrowserReservation` below and never this window. Each check is `require_space`
    above with the guard's own ledger Reservation: the same volume detection, the same one reserve, every
    other writer's outstanding reservation on the volume, the same typed `low_space` StewardError.

    `observe(written, upcoming)` is called before `upcoming` more bytes are written at offset `written`
    (every byte before it already flushed). It runs a check
    * on the first call (before the file exists);
    * when `written + upcoming` passes the window last confirmed. A window is
      size_policy.SPACE_CHECK_BYTES: with the size unknown, the next window must fit (never the whole
      policy cap), so writing up to the next check cannot cross the reserve; with the size known
      (`total`), every byte still missing must fit again, so space taken by something else is noticed.
    The reservation is what the last check admitted: the next window, or every declared byte still
    missing. `wrote(n)` after each flush lets the outstanding part shrink as bytes land on disk. The
    writer itself refuses more bytes than declared or than the cap (receive_file). It calls `close()`
    (or leaves the `with` block) in `finally`, which releases the reservation.
    """

    def __init__(self, directory, activity, total=None):
        self.directory, self.activity = directory, activity
        self.total = total or None
        self.covered = None  # free space was confirmed for the bytes up to this offset
        self.held = Reservation()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.held.release()

    def wrote(self, written):
        """Bytes now on disk: the ledger stops counting them (free space shows them)."""
        self.held.wrote(written)

    def observe(self, written, upcoming):
        self.held.wrote(written)
        if self.total:
            upcoming = min(upcoming, max(self.total - written, 0))
        if self.covered is None or written + upcoming > self.covered:
            self._check(written, upcoming)

    def _check(self, written, upcoming):
        window = size_policy.SPACE_CHECK_BYTES
        missing = self.total - written if self.total else min(window, size_policy.MAX_ARCHIVE_BYTES - written)
        need = max(missing, upcoming, 0)
        require_space((self.directory, need, self.activity), hold=self.held)
        self.covered = written + max(min(need, window), upcoming)


class BrowserReservation:
    """AW-11 redesign: the space rule for a download a browser writes (Chromium, the Firefox helper).

    A browser writes first and reports afterwards, and nothing it reports is a byte Kitguide flushed,
    so no window driven by its reports can bound it and no report may free anything. Instead the whole
    download is reserved in the one per-volume ledger when this object is made, which every route does
    before the browser is allowed to start that download (before it can write its first byte): the size
    when a trustworthy one is known up front (`expected`), else size_policy.MAX_ARCHIVE_BYTES. Admission
    is `require_space`: free space must cover the reserve, this reservation and every other outstanding
    reservation on the volume, under the ledger lock. Not admitted is the typed `low_space` StewardError,
    and the browser is never asked to download.

    * `announce(total)`: a total the browser states later may lower the reservation to that total when
      it is no larger; it never raises it. A total above the reservation (so above the cap) is an
      immediate `invalid_archive` overrun.
    * `observe(seen)`: `seen` is what the browser has written as far as Kitguide can tell, the larger
      of its report and the bytes on disk. More than the reservation (which is the announced total once
      one is announced) is an immediate `invalid_archive` overrun. It never changes the reservation:
      progress frees nothing; the whole reservation is held for the whole transfer.
    * `complete(path)`: the hand-off, in this order: the browser reports the file complete -> its size
      is verified here (the announced total when one was announced, never more than the reservation,
      inside the policy) -> the reservation is released, the bytes now being on disk and so in free
      space. The download never checks space against itself again, so one that exactly fits is not
      refused; its bytes on disk count beside its reservation only against other writers admitted while
      it runs (conservative), and never after the release.
    * `release()`: idempotent; every route calls it in `finally`, after the browser was told to stop
      and the partial file removed, so cancel, failure, exception and KeyboardInterrupt all release it.
      An overrun or a failed check never releases by itself: the browser may still be writing until the
      caller has stopped it.
    """

    def __init__(self, directory, activity, expected=None):
        if expected is not None:
            problem = size_policy.archive_size_problem(expected)
            if problem:
                raise invalid_archive(problem)
        self.activity, self.total = activity, expected
        self.limit = size_policy.MAX_ARCHIVE_BYTES if expected is None else expected
        self.seen = 0
        self.held = Reservation()
        require_space((directory, self.limit, activity), hold=self.held)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()

    @property
    def released(self):
        return self.held.released

    def release(self):
        self.held.release()

    def _overrun(self):
        if self.total is not None:
            return invalid_archive(f"The {self.activity} is larger than the {self.total:,} bytes it announced.")
        return invalid_archive(f"The {self.activity} is larger than {size_policy.archive_limit()}.")

    def announce(self, total):
        if type(total) is not int or total <= 0 or total == self.total:
            return
        if total > self.limit:
            raise invalid_archive(size_policy.download_blocker() if total > size_policy.MAX_ARCHIVE_BYTES else
                                  f"The {self.activity} announced {total:,} bytes, more than the {self.limit:,} "
                                  "bytes reserved for it.")
        self.total = self.limit = total
        self.held.shrink(total)
        if self.seen > total:
            raise self._overrun()

    def observe(self, seen):
        self.seen = max(self.seen, seen if type(seen) is int else 0)
        if self.seen > self.limit or self.seen > size_policy.MAX_ARCHIVE_BYTES:
            raise self._overrun()

    def complete(self, path):
        """Verify the finished file at `path`, then release the reservation. Returns its size."""
        size = Path(path).stat().st_size
        self.observe(size)
        problem = size_policy.archive_size_problem(size)
        if problem:
            raise invalid_archive(problem)
        if self.total is not None and size != self.total:
            raise invalid_archive(f"The {self.activity} differs from the size the browser announced.")
        self.release()
        return size
