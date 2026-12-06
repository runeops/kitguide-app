"""Shared local evidence primitives. JSON remains authoritative; no game writes here."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time


ROOT = Path(os.environ["ADDONWELL_STEWARD_ROOT"]).resolve() if os.environ.get("ADDONWELL_STEWARD_ROOT") else Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"


def assert_local_path(path: Path) -> None:
    root = ROOT.absolute()
    candidate = path.absolute()
    if not candidate.is_relative_to(root) or ".." in candidate.parts:
        raise ValueError(f"local state path escapes steward workspace: {path}")
    for cursor in reversed((candidate, *candidate.parents)):
        try:
            info = cursor.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"local state path crosses a link: {cursor}")


def read_json(path: Path):
    assert_local_path(path)
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    assert_local_path(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def write_json_atomic(path: Path, value) -> None:
    assert_local_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(value, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def file_lock(path: Path, timeout_seconds: float = 10.0):
    """One-process writer lock; never break a held lock or infer a stale owner."""
    assert_local_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR)
    acquired = False
    try:
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b"\0")
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"another steward writer holds {path}")
                time.sleep(0.1)
        yield
    finally:
        try:
            if acquired:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


REVISION_INPUTS = (
    "tools/project_store.py",
    "tests/test_shared_store.py",
    "AGENTS.md",
    "launchers/START-WINDOWS.cmd",
    "launchers/STEWARD-CHECK.cmd",
    "launchers/FIREFOX-STAGE.cmd",
    "launchers/FIREFOX-TAB-CLOSER.cmd",
    "launchers/GUI-PREVIEW.cmd",
    ".codex/hooks.json",
    ".codex/agents/forever_addon_steward.toml",
    "config/addon-plan.json",
    "config/candidate-decisions.json",
    "config/configuration-plan.json",
    "config/feature-owners.json",
    "config/feature-preferences.json",
    "config/profiles.json",
    "config/smoke-tests.json",
    "config/official-staging-queue.json",
    "docs/OVERLAP.md",
    "docs/SETUP-RUNBOOK.md",
    "docs/SETUP.html",
    "config/distribution-allowlist.json",
    "reports/addon-lock.json",
    "reports/staging-audit.json",
    "reports/session-state.json",
    "reports/polestar-friend-settings.json",
    "reports/overlap-review-20261107.md",
    "reports/update-watch.json",
    "reports/feature-owners.json",
    "reports/smoke-tests.json",
    "reports/native-control-rules.json",
    "reports/ui-contracts.json",
    "reports/revalidation-decisions.json",
    "reports/placement-decisions.json",
    "tools/refresh_staging.py",
    "tools/steward.py",
    "tools/addon_files.py",
    "tools/size_policy.py",
    "tools/addon_workflow.py",
    "tools/public_changelogs.py",
    "tests/test_public_changelogs.py",
    "tools/collection_recipe.py",
    "tools/workflow_project.py",
    "tools/workflow_native.py",
    "tools/workflow_firefox.py",
    "tools/portable_steward/app.py",
    "tools/portable_steward/library.py",
    "tools/portable_steward/storage.py",
    "tools/portable_steward/publishers.py",
    "config/friend-edition.json",
    "config/windows-source-allowlist.json",
    "tools/export_windows_source.py",
    "tools/mirror_receipts.py",
    "tools/distribution_gate.py",
    "tools/harness.py",
    "tools/harness_state.py",
    "tools/live_preflight.py",
    "tools/install_verified_archives.py",
    "tools/launch_brief.py",
    "tools/check_updates.py",
    "tools/prepare_updates.py",
    "tools/replace_updates.py",
    "tools/replacement_plan.py",
    "tools/replacement_transaction.py",
    "tools/replacement_instawow.py",
    "tools/replacement_policy.py",
    "tools/live_replace_updates.py",
    "tools/live_replacement_candidate.py",
    "tools/live_replacement_transaction.py",
    "tests/instawow_recovery_fixture.py",
    "tools/portable_steward/publisher_browser.py",
    "tools/firefox-runner/catalogue-extension.js",
    "tools/firefox_stage_pending.py",
    "tools/gui/model.py",
    "tools/gui/jobs.py",
    "tools/gui/changelogs.py",
    "tools/feature_preferences.py",
    "tools/manager_binding.py",
    "tools/publisher_sources.py",
    "tools/gui/update_plan.py",
    "tools/gui/app.js",
    "tools/gui/index.html",
    "tools/gui/style.css",
    "tools/steward_gui.py",
    "tools/run_staging_cycle.py",
    "tools/ui_evidence.py",
    "tools/invoke_astra_watch.ps1",
    "tools/astra_inbox.py",
)

PROJECTION_INPUTS = (
    "reports/work-queue.json",
    "reports/shared-store.json",
)


def prepared_receipt_paths(root):
    directory = root / "reports/prepared-updates"
    assert_local_path(directory)
    return sorted(directory.glob("*.json"))


def revision_snapshot(extra_paths=()):
    evidence_paths = [path.relative_to(ROOT).as_posix() for path in prepared_receipt_paths(ROOT)]
    desktop_manifest = ROOT / "config/windows-source-allowlist.json"
    if desktop_manifest.is_file():
        desktop = read_json(desktop_manifest)
        evidence_paths.extend(desktop["files"])
        evidence_paths.extend(desktop["mappings"])
    for directory in (ROOT / "reports/ui-captures", ROOT / "reports/ui-events"):
        assert_local_path(directory)
        if directory.is_dir():
            evidence_paths.extend(path.relative_to(ROOT).as_posix() for path in directory.glob("*.json"))
    paths = sorted(set((*REVISION_INPUTS, *extra_paths, *evidence_paths)))
    inputs = {}
    for relative in paths:
        path = ROOT / relative
        assert_local_path(path)
        inputs[relative] = sha256_file(path) if path.is_file() else None
    generation = hashlib.sha256(canonical_json(inputs)).hexdigest()
    return {"schema_version": 1, "generation": generation, "inputs": inputs}


def projection_snapshot():
    for name in PROJECTION_INPUTS:
        assert_local_path(ROOT / name)
    return {name: sha256_file(ROOT / name) if (ROOT / name).is_file() else None
            for name in PROJECTION_INPUTS}
