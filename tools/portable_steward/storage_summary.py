"""Read-only size totals for Kitguide-owned archives and recovery copies."""

import os
from pathlib import Path
import re
import stat

from addon_files import StewardError, safe_path


ARCHIVE = re.compile(r"[a-f0-9]{64}\.zip")
RECOVERY = re.compile(r"[a-f0-9]{32}")
ENTRY_LIMIT = 100_000


def _measure(root, names, directories):
    total = {"bytes": 0, "count": 0, "complete": True}
    try:
        root = safe_path(root)
    except (OSError, StewardError):
        return total | {"complete": False}
    pending = [root]
    seen = 0
    while pending:
        folder = pending.pop()
        top = folder == root
        try:
            with os.scandir(safe_path(folder)) as entries:
                for entry in entries:
                    seen += 1
                    if seen > ENTRY_LIMIT:
                        return total | {"complete": False}
                    if top and not names.fullmatch(entry.name):
                        continue
                    try:
                        item = Path(entry.path)
                        info = item.lstat()
                    except OSError:
                        total["complete"] = False
                        continue
                    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        total["complete"] = False
                    elif directories and stat.S_ISDIR(info.st_mode):
                        pending.append(item)
                        total["count"] += int(top)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not (top and directories):
                        total["bytes"] += info.st_size
                        total["count"] += int(top)
                    else:
                        total["complete"] = False
        except FileNotFoundError:
            if not top:
                total["complete"] = False
        except (OSError, StewardError):
            total["complete"] = False
    return total


def storage_summary(home, cache=None):
    return {
        "archives": _measure(cache if cache is not None else home / "workflow" / "downloads", ARCHIVE, False),
        "recovery": _measure(home / "recovery", RECOVERY, True),
    }
