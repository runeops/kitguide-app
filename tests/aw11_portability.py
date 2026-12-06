"""AW-11 test helpers: link and letter-case fixtures that also run on an unprivileged Windows account.

Directory links reuse AW-12's `make_dir_link` / `remove_dir_link` (a symlink, else on Windows a junction,
else the calling (sub)test is skipped). A file link cannot be a junction, so `make_file_link` skips with a
clear reason when the account may not create symbolic links (WinError 1314). Whether the filesystem folds
letter case is probed on the filesystem itself, never assumed from `os.name`.
"""

import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_aw12_completed_undo import is_dir_link, make_dir_link, remove_dir_link  # noqa: E402,F401


def make_file_link(test, target, link):
    """`link` -> file `target` as a symlink; skips the calling (sub)test when symlinks are not allowed."""
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as error:
        test.skipTest(f"file symlinks are unavailable to this account (a junction cannot link a file): {error}")


def remove_file_link(link):
    """Remove a file symlink itself, never its target; absent is fine."""
    link = Path(link)
    if link.is_symlink():
        link.unlink()


def folds_case(directory):
    """True when the filesystem holding `directory` treats names differing only in letter case as one."""
    handle, probe = tempfile.mkstemp(prefix="aw11-case-probe-", dir=directory)
    os.close(handle)
    try:
        head, name = os.path.split(probe)
        return os.path.exists(os.path.join(head, name.upper()))
    finally:
        os.unlink(probe)
