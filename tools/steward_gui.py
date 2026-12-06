"""Launch the local Forever Steward preview and publisher metadata check."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
from urllib.parse import urlsplit
import webbrowser

# Imported dashboard modules bind their report paths at import time. Pass the
# explicit CLI workspace to them before importing any Steward-local module.
if __name__ == "__main__":
    for index, argument in enumerate(sys.argv[1:], 1):
        if argument == "--workspace-root" and index + 1 < len(sys.argv):
            os.environ["ADDONWELL_STEWARD_ROOT"] = sys.argv[index + 1]
            break
        if argument.startswith("--workspace-root="):
            os.environ["ADDONWELL_STEWARD_ROOT"] = argument.partition("=")[2]
            break

from gui.model import build_snapshot, diagnostic_summary
from gui.jobs import Jobs
from gui import changelogs
from feature_preferences import save as save_feature
from feature_preferences import action as feature_action
from harness_state import file_lock, read_json
from live_replace_updates import apply_confirmed, batch_allowed, preview, scoped_preflight
from steward import StewardError
from publisher_sources import save as save_publisher
from addon_workflow import Workflow, identity, link, recovery_status, undo_history, undo_preview
from workflow_project import ProjectLibrary
from workflow_firefox import FirefoxPublisher
from harness_state import write_json_atomic
from portable_steward.library import UpdateJobBusy, update_job_guard
import harness_state
import launch_brief
import steward
import size_policy
from addon_files import receive_file, stream_reader
from portable_steward.storage import require_space
import ui_evidence

ROOT = None  # Set only from the explicit --workspace-root argument in main().
ASSETS = Path(__file__).resolve().parent / "gui"


def workspace_root(value):
    root = Path(value).resolve()
    if not root.is_dir() or not (root / "tools/run_staging_cycle.py").is_file():
        raise argparse.ArgumentTypeError("Choose the Steward workspace folder containing tools/run_staging_cycle.py.")
    return root


def launch_wow(root):
    from portable_steward.platform import launch
    return launch(ProjectLibrary(root).game)

def shared_desktop(root, progress=None):
    from project_store import native
    from desktop_bridge import Desktop
    library = native(root)
    app = Desktop(library.home, channel="dashboard")
    app.library = library
    if progress:
        app.progress = progress
    return app


def run_update_check(root, progress=None):
    from project_store import binding, project
    if binding(root):
        shared_desktop(root, progress).request("check", {})
        project(root)
        return 200, {"synced": sync_records(root), "message": "Publisher results refreshed in both interfaces."}
    def run(script, argument, timeout):
        return subprocess.run([sys.executable, str(root / "tools" / script), argument], cwd=root,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0

    try:
        checked = run("check_updates.py", "--record", 240)
    except subprocess.TimeoutExpired:
        return 504, {"message": "Publisher check timed out. Try again."}
    except OSError:
        checked = False
    if not checked:
        return 502, {"message": "Publisher check failed. Refresh records to see any saved results, or retry from the Steward launcher."}
    try:
        synced = run("harness.py", "sync", 90)
    except (OSError, subprocess.TimeoutExpired):
        synced = False
    return 200, {"synced": synced}


def run_prepare(root, plan_id, keys=(), progress=None):
    if progress:
        from prepare_updates import prepare

        if root != ROOT:
            return 403, {"message": "Preparation is available only in the configured local workspace."}
        prepare(plan_id, keys, progress=progress)
        return 200, {"synced": sync_records(root)}
    command = [sys.executable, str(root / "tools/prepare_updates.py"), "prepare", "--plan", plan_id]
    for key in keys:
        command.extend(("--addon", key))
    try:
        result = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=445,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return 504, {"message": "Preparation timed out. Refresh to see any saved audits."}
    except OSError:
        return 502, {"message": "Could not start local preparation."}
    if result.returncode:
        return 409, {"message": "Preparation could not finish. Refresh the plan and check for a running preparation."}
    try:
        synced = json.loads(result.stdout).get("sqlite_synced") is True
    except (AttributeError, ValueError):
        synced = False
    return 200, {"synced": synced}


def instawow_interpreter():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates = list((Path(local) / "pyapp/data/instawow").glob("*/7.3.0/python/python.exe"))
        if len(candidates) == 1 and candidates[0].is_file():
            return candidates[0].resolve()
    return None


def library_workflow(root, progress=None):
    from project_store import binding
    if binding(root):
        from portable_steward.curseforge import BrowserPublisher
        library = ProjectLibrary(root)
        return Workflow(library, progress=progress, curseforge=BrowserPublisher(library.home, progress))
    return Workflow(ProjectLibrary(root), progress=progress, curseforge=FirefoxPublisher(root))


def undo_refused(library, error):
    """AW-12: a refused Undo review or apply, with a fresh read of the journal.

    `pending` (not the error kind) decides Recover versus a fresh review: WoW opening between folder
    writes is `game_open` but leaves an interrupted change. The same reply serves the direct route and
    the apply job's recorded result.
    """
    from portable_steward.issues import issue_for
    if isinstance(error, TimeoutError):
        reply = {"message": "Another action is running. Follow its progress before starting another."}
        code = 409
    else:
        reply = {"message": str(error) or "The undo was not completed. Check recovery before retrying."}
        code = 400
        if getattr(error, "issue_kind", None):
            reply["issue_kind"] = error.issue_kind
        issue = issue_for(error)
        if issue["kind"] != "unknown":
            reply["issue"] = issue
    reply["pending"] = library.journal_pending()
    return code, reply


def library_action(root, request, progress):
    action = request.get("action")
    if action in {"undo-history", "undo-preview", "undo-apply"}:
        from project_store import binding, native
        if not binding(root):
            if action == "undo-history":
                return 200, {"available": False, "entries": []}
            raise StewardError("Connect this dashboard to the shared Kitguide collection first.")
        library = native(root)
        try:
            if action == "undo-history":
                return 200, undo_history(library) | {"available": True}
            if action == "undo-preview":
                return 200, undo_preview(library, request.get("receipt"))
            result = Workflow(library, progress).undo(request.get("receipt"), request.get("expected"))
        except Exception as error:
            return undo_refused(library, error)
        return 200, result | {"synced": sync_records(root)}
    if action == "recovery-status":
        from project_store import binding, native
        if not binding(root):
            return 200, {"available": False, "pending": None, "last_recovered": None}
        return 200, recovery_status(native(root)) | {"available": True}
    workflow = library_workflow(root, progress)
    try:
        return _library_workflow_action(root, request, workflow, action)
    finally:
        workflow.close()  # AW-CF-S0: this request's publisher browser session ends with it.


def _library_workflow_action(root, request, workflow, action):
    if action == "discover-existing":
        from portable_steward.discovery import inspect_existing
        return 200, inspect_existing(workflow.library)
    if action == "adoption-preview":
        return 200, workflow.adoption_plan(request["selections"])
    if action == "switch-source":
        result = workflow.switch_source(request["key"], request["url"])
        return 200, result | {"synced": sync_records(root)}
    if action == "export-collection":
        return 200, workflow.export_collection(request.get("keys"), request.get("name", "My addon collection"))
    if action == "import-collection":
        return 200, workflow.import_collection(request["recipe"])
    if action == "prepare-collection":
        return 200, workflow.prepare_collection(request["recipe"], request["indices"], request.get("shared_versions") is True)
    if action == "apply-collection":
        result = workflow.apply_collection(request["plans"])
        return (409 if result.get("failed") else 200), result | {"synced": sync_records(root)}
    if action == "resolve":
        result = workflow.resolve(request["url"], request.get("beta") is True)
        result["id"] = identity(result)
        write_json_atomic(workflow.home / f"releases-{result['id']}.json", result)
        return 200, result
    if action == "prepare":
        catalogue_id, index = request["catalogue"], request["index"]
        if not re.fullmatch(r"[a-f0-9]{64}", catalogue_id) or type(index) is not int or index < 0:
            raise ValueError("Choose a release from the publisher list.")
        catalogue = read_json(workflow.home / f"releases-{catalogue_id}.json")
        if catalogue.pop("id") != identity(catalogue):
            raise ValueError("The publisher list changed. Look up the link again.")
        plan = workflow.prepare(catalogue["intent"]["source"], asset=catalogue["releases"][index], package_id=request.get("key"))
        return 200, public_plan(plan)
    if action == "remove-preview":
        return 200, public_plan(workflow.remove_plan(request["keys"]))
    if action == "apply":
        result = workflow.apply(request["plan"])
    elif action == "recover":
        result = workflow.recover(request.get("expected"))
    else:
        raise ValueError("Unknown library action.")
    return 200, result | {"synced": sync_records(root)}


def public_plan(plan):
    preview = plan.get("preview", {})
    return {"plan": plan["id"], "action": plan["action"], "name": preview.get("name"),
            "version": preview.get("version"), "previous": (plan.get("before") or {}).get("version"),
            "folders": plan.get("folders", preview.get("audit", {}).get("addon_folders", [])),
            "bytes": plan.get("bytes", preview.get("audit", {}).get("expanded_bytes")),
            "message": "Saved settings will be kept. WoW and addon updaters must be closed before applying."}


def sync_records(root):
    from project_store import project
    try:
        project(root)
        return subprocess.run([sys.executable, str(root / "tools/harness.py"), "sync"], cwd=root,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, ValueError, KeyError, StewardError, subprocess.TimeoutExpired):
        return False


UNFINISHED_ITEM_FIELDS = ("id", "name", "from_version", "to_version", "state", "message", "issue", "causes",
                          "next_action", "release_url")


def unfinished_update_result(app, error, aliases):
    """The dashboard result for a shared update that left releases unfinished.

    It keeps the engine's typed issue with its original message, the affected releases and what to
    resolve first. `installed` is what this batch committed, never the whole selection.
    """
    value = error.update_result
    try:
        view = app.job_status() or {}
    except (OSError, ValueError, KeyError, StewardError):
        view = {}
    items = view.get("items") if isinstance(view.get("items"), list) else value.get("items") or []
    result = {"message": value["message"], "installed": value.get("installed", 0),
              "outcome": view.get("outcome") or value.get("outcome"),
              "items": [{field: item[field] for field in UNFINISHED_ITEM_FIELDS if field in item}
                        | {"key": aliases.get(item["id"], item["id"])} for item in items],
              "prerequisites": view.get("prerequisites") or []}
    issue = value.get("issue")
    if isinstance(issue, dict) and issue.get("kind") not in (None, "unknown"):
        result["issue"] = issue
    if value.get("manual_required"):
        result["manual_required"] = True
    return result


def run_native_update(root, plan_id, keys, progress=None):
    """Use the shared native writer for the exact displayed update selection."""
    report = progress or (lambda *a, **kw: None)
    from project_store import project
    project(root)
    snapshot = build_snapshot(root)
    plan = snapshot["update_plan"]
    if plan["id"] != plan_id or not keys or len(set(keys)) != len(keys) or not set(keys) <= set(plan["proposed"]):
        raise ValueError("The update list changed. Refresh the selected versions.")
    workflow = library_workflow(root, report)
    from project_store import binding, project
    if binding(root):
        app = shared_desktop(root, report)
        packages = app.library.read()["packages"]
        selected = [workflow.library.key(key) for key in keys]
        displayed = {row["key"]: row for row in plan["rows"]}
        cache = app.cache()
        for alias, key in zip(keys, selected):
            candidate = cache.get("items", {}).get(key, {}).get("candidate") or {}
            if candidate.get("id") != displayed[alias]["candidate_file_id"] or candidate.get("version") != displayed[alias]["candidate_version"]:
                raise ValueError("A selected release changed. Refresh before updating.")
        from desktop_bridge import UpdateUnfinished
        try:
            result = app.request("update", {"keys": selected, "fingerprint": identity({"packages": packages, "updates": cache})})
        except UpdateUnfinished as unfinished:
            # AW-07: keep the engine's typed result. Only what this batch committed counts as installed.
            project(root)
            return 409, unfinished_update_result(app, unfinished, dict(zip(selected, keys))) | {"synced": sync_records(root)}
        project(root)
        return 200, result | {"installed": len(selected), "synced": sync_records(root)}
    workflow.library._closed()
    code, result = run_prepare(root, plan_id, keys, progress=report)
    if code != 200:
        return code, result
    receipt = read_json(root / "reports/prepared-updates" / f"{plan_id}.json")
    receipts = {row["key"]: row for row in receipt["rows"]}
    rows = {row["key"]: row for row in plan["rows"]}
    packages = workflow.library.read()["packages"]
    prepared = []
    for index, key in enumerate(keys):
        saved, selected, package = receipts.get(key, {}), rows[key], packages[key]
        if saved.get("file_id") != selected["candidate_file_id"] or saved.get("version") != selected["candidate_version"] or not saved.get("archive"):
            raise ValueError(f"{package['name']}: the selected publisher ZIP is not ready.")
        archive = (root / saved["archive"]).resolve()
        from addon_files import digest
        if not archive.is_relative_to((root / "staging-during-play").resolve()) or digest(archive) != saved.get("archive_sha256"):
            raise ValueError("The prepared publisher archive changed. Check and prepare again.")
        metadata = saved.get("identity", {})
        asset = {"id": saved["file_id"], "project_id": metadata.get("project_id"), "version": saved["version"],
                 "name": metadata.get("name", archive.name), "size": archive.stat().st_size,
                 "url": metadata.get("asset_url", selected["release_url"]), "sha256": saved["archive_sha256"],
                 "notes": "", "changelog_url": selected["release_url"], "beta": False}
        report("preparing", key, f"Preparing {package['name']}", completed=index, total=len(keys))
        prepared.append(workflow.prepare(package.get("update_source") or package["source"], path=archive,
                                        asset=asset, name=package["name"], package_id=key))
    for index, operation in enumerate(prepared):
        report("installing", operation["package_id"], f"Updating {operation['preview']['name']}", completed=index, total=len(keys))
        workflow.apply(operation["id"])
        report("installed", operation["package_id"], f"Updated {index+1} of {len(keys)} addons", completed=index+1, total=len(keys))
    return 200, {"installed": len(prepared), "synced": sync_records(root), "message": "Updates completed; saved settings kept."}


def run_live_update(root, plan_id, keys, confirmation, progress=None):
    from project_store import binding
    if binding(root):
        return 409, {"message": "This collection now uses Kitguide's shared installer. Use Update All or Update Selected."}
    if root != ROOT:
        return 403, {"message": "Installation is available only for the configured local Steward workspace."}
    try:
        snapshot = build_snapshot(root)
        plan = snapshot["update_plan"]
        if plan["id"] != plan_id or not set(keys) <= set(plan["proposed"]):
            raise ValueError("The update list changed. Refresh or check publishers and review the current versions.")
        if snapshot["apply_preview"]["storage_gate"] not in ("clear", "cleared_by_user"):
            raise ValueError("The storage gate must be clear before reviewing a live update.")
        if snapshot["session"]["live_writes_paused"] is not True:
            raise ValueError("Restore the standing live-write pause before a scoped update.")
        rows = {row["key"]: row for row in plan["rows"]}
        routes = ["instawow" if rows[key]["route"] == "instawow:forever-live" else "manual" for key in keys]
        if not keys or len(keys) != len(set(keys)) or not batch_allowed(routes, update_batch=True):
            raise ValueError("Choose unique addons from the exact update list.")
        interpreter = instawow_interpreter() if "instawow" in routes else None
        if "instawow" in routes and interpreter is None:
            raise ValueError("This batch needs the verified instawow 7.3.0 interpreter. Its local installation is missing or ambiguous.")
        if not confirmation:
            if progress:
                progress("preflight", message="Checking the client build and closed game before preparing updates")
            scoped_preflight(read_json(root / "reports/session-state.json"))
        prepared = snapshot["apply_preview"]["preparation_complete"] and all(
            snapshot["preparation"].get(key, {}).get("status") == "audited" for key in keys)
        if not confirmation and not prepared:
            status, result = run_prepare(root, plan_id, keys, **({"progress": progress} if progress else {}))
            if status != 200:
                return status, result
        if progress:
            progress("testing" if not confirmation else "preflight", message=
                     "Checking replacement and recovery for the selected versions" if not confirmation else "Rechecking the confirmed selection")
        replacement, selection = preview(plan_id, keys, update_batch=True,
                                         rehearse_missing=not confirmation, interpreter=interpreter,
                                         **({"progress": progress} if progress else {}))
        if confirmation:
            receipt = apply_confirmed(replacement, selection, keys, confirmation, interpreter,
                                      **({"progress": progress} if progress else {}))
            if progress:
                progress("syncing", message="Saving update results to the dashboard")
            synced = sync_records(root)
            return 200, {"installed": len(receipt["packages"]), "synced": synced}
        fields = ("key", "installed_version", "version", "omitted_folders")
        if progress:
            for key in keys:
                progress("ready", key, "Ready for installation confirmation")
        return 200, {"confirmation": selection["apply_id"],
                     "operations": [{field: row[field] for field in fields} for row in selection["operations"]]}
    except (OSError, ValueError, KeyError, RuntimeError, StewardError) as error:
        return 409, {"message": str(error) or "The selected batch could not be verified."}


def make_server(root=None, assets=ASSETS):
    if root is None:
        if ROOT is None:
            raise ValueError("Pass --workspace-root before starting the dashboard.")
        root = ROOT
    root = Path(root).resolve()
    token = secrets.token_urlsafe(32)
    update_lock = threading.Lock()
    jobs = Jobs(root)
    summaries = Jobs(root, "gui-summary-jobs")
    feature_jobs = Jobs(root, "gui-feature-jobs")
    routes = {"": ("index.html", "text/html; charset=utf-8"),
              "app.js": ("app.js", "text/javascript; charset=utf-8"),
              "update-selection.js": ("update-selection.js", "text/javascript; charset=utf-8"),
              "update-issues.js": ("update-issues.js", "text/javascript; charset=utf-8"),
              "style.css": ("style.css", "text/css; charset=utf-8"),
              "feature-editor.js": ("feature-editor.js", "text/javascript; charset=utf-8"),
              "adoption-editor.js": ("adoption-editor.js", "text/javascript; charset=utf-8"),
              "feature-editor.css": ("feature-editor.css", "text/css; charset=utf-8")}

    class Handler(BaseHTTPRequestHandler):
        server_version = "ForeverSteward"
        sys_version = ""

        def log_message(self, *_):
            pass  # Never log the access token or private content.

        def reply(self, code, body=b"", content_type="text/plain; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def authorized_route(self):
            authority = f"127.0.0.1:{self.server.server_port}"
            parts = urlsplit(self.path).path.split("/", 2)
            if self.headers.get("Host") != authority:
                self.reply(403, b"Local access only: use the exact printed loopback address.")
                return
            if self.headers.get("Origin") not in (None, f"http://{authority}"):
                self.reply(403, b"Local access only: request origin does not match.")
                return
            top_navigation = (self.command == "GET" and len(parts) == 3 and parts[2] == ""
                              and self.headers.get("Sec-Fetch-Mode") == "navigate"
                              and self.headers.get("Sec-Fetch-Dest") == "document")
            if self.headers.get("Sec-Fetch-Site") == "cross-site" and not top_navigation:
                self.reply(403, b"Local access only: cross-site requests are not accepted.")
                return
            if len(parts) != 3 or not secrets.compare_digest(parts[1], token):
                self.reply(404, b"Not found.")
                return
            return parts[2]

        def json_reply(self, code, payload):
            self.reply(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            route = self.authorized_route()
            if route is None:
                return
            if route == "api/feature-job":
                self.json_reply(200, {"job": feature_jobs.current()})
                return
            if route == "api/feature-plan":
                try:
                    self.json_reply(200, feature_action(root, {"action": "snapshot"}))
                except (ValueError, OSError) as error:
                    self.json_reply(400, {"message": str(error)})
                return
            if route == "api/summary-job":
                self.json_reply(200, {"job": summaries.current()})
                return
            log_match = re.fullmatch(r"api/changelogs/([a-f0-9]{64})", route)
            if log_match:
                try:
                    value = changelogs.load_bundle(root, log_match[1])
                    digest = changelogs.digest_path(root, log_match[1])
                    summary = json.loads(digest.read_text(encoding="utf-8")) if digest.is_file() else None
                    self.json_reply(200, {"bundle": value, "digest": summary})
                except (OSError, ValueError, KeyError):
                    self.json_reply(404, {"message": "Saved changelog compilation unavailable."})
                return
            if route == "api/job":
                self.json_reply(200, {"job": jobs.current()})
                return
            diagnostic = re.fullmatch(r"api/diagnostic/([a-z0-9-]{1,64})", route)
            if route == "api/snapshot" or diagnostic:
                try:
                    from project_store import project
                    project(root)
                    snapshot = build_snapshot(root)
                except Exception:
                    self.json_reply(500, {"error": "Evidence could not be read. Inspect the local JSON files and refresh."})
                else:
                    if diagnostic:
                        summary = diagnostic_summary(snapshot, diagnostic[1])
                        if summary is None:
                            self.json_reply(404, {"error": "No shareable publisher record for this addon."})
                        else:
                            self.json_reply(200, {"summary": summary})
                        return
                    self.json_reply(200, snapshot | {"dashboard_api": 2})
            elif route in routes:
                filename, mime = routes[route]
                try:
                    self.reply(200, (Path(assets) / filename).read_bytes(), mime)
                except OSError:
                    self.reply(503, b"Preview asset unavailable.")
            else:
                self.reply(404, b"Not found.")

        def do_POST(self):
            route = self.authorized_route()
            if route is None:
                return
            if route not in ("api/check-updates", "api/prepare-updates", "api/review-apply", "api/apply-updates", "api/update-addons", "api/publisher-source", "api/summarize-changes", "api/feature-preference", "api/feature-plan", "api/launch-wow", "api/library", "api/import-addon"):
                self.method_not_allowed()
                return
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if self.headers.get_all("Origin") != [origin] or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
                self.json_reply(403, {"message": "Start this action from the local preview."})
                return
            if route == "api/feature-plan":
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    if (len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= 16384
                            or "Transfer-Encoding" in self.headers or urlsplit(self.path).query
                            or self.headers.get("Content-Type") != "application/json"):
                        raise ValueError("Use the feature-plan editor's form.")
                    request = json.loads(self.rfile.read(int(lengths[0])))
                    if not isinstance(request, dict):
                        raise ValueError("Invalid feature request.")
                    if request.get("action") == "draft":
                        def draft_runner(progress):
                            result = feature_action(root, request, progress)
                            result["synced"] = sync_records(root) if root == ROOT else True
                            return 200, result
                        job = feature_jobs.start("feature-draft", request.get("revision"), [], draft_runner)
                        self.json_reply(202, {"job": job})
                    else:
                        result = feature_action(root, request)
                        result["synced"] = sync_records(root) if root == ROOT else True
                        self.json_reply(200, result)
                except (OSError, ValueError, KeyError, TimeoutError) as error:
                    self.json_reply(400, {"message": str(error)})
                return
            if route == "api/library":
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    if (len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= 300 * 1024
                            or "Transfer-Encoding" in self.headers or urlsplit(self.path).query
                            or self.headers.get("Content-Type") != "application/json"):
                        raise ValueError("Use the library form to choose an action.")
                    request = json.loads(self.rfile.read(int(lengths[0])))
                    if not isinstance(request, dict) or request.get("action") not in {"resolve", "prepare", "remove-preview", "apply", "recover", "recovery-status", "undo-history", "undo-preview", "undo-apply", "export-collection", "import-collection", "prepare-collection", "apply-collection", "discover-existing", "adoption-preview", "switch-source"}:
                        raise ValueError("Choose a supported library action.")
                    if request["action"] in {"recovery-status", "undo-history", "undo-preview"}:
                        code, result = library_action(root, request, None)
                        self.json_reply(code, result)
                        return
                    job = jobs.start("library-" + request["action"], request.get("plan"), request.get("keys", []),
                                     lambda progress: library_action(root, request, progress))
                    self.json_reply(202, {"job": job})
                except TimeoutError:
                    self.json_reply(409, {"message": "Another action is running. Follow its progress before starting another."})
                except (OSError, ValueError, KeyError, StewardError) as error:
                    reply = {"message": str(error)}
                    if getattr(error, "issue_kind", None):
                        # AW-12: a typed blocker (an interrupted change, a stale undo review) keeps its cause.
                        reply["issue_kind"] = error.issue_kind
                    self.json_reply(400, reply)
                return
            if route == "api/import-addon":
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    if (len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= size_policy.MAX_ARCHIVE_BYTES
                            or "Transfer-Encoding" in self.headers or urlsplit(self.path).query
                            or self.headers.get("Content-Type") != "application/zip"):
                        raise ValueError(f"Choose one publisher ZIP no larger than {size_policy.archive_limit()}.")
                    source = self.headers.get("X-Addonwell-Source", "")
                    source = link(source)["source"]
                    incoming = root / "staging-during-play/library-downloads"
                    incoming.mkdir(parents=True, exist_ok=True)
                    # AW-11: the declared size needs free space before the first byte is written.
                    require_space((incoming, int(lengths[0]), "the uploaded ZIP"))
                    path = incoming / f"upload-{secrets.token_hex(16)}.zip"
                    try:
                        # Streamed in policy chunks: exactly Content-Length bytes, a silent client times out
                        # after the stall window, and a short or failed upload removes the partial file.
                        self.connection.settimeout(size_policy.STALL_SECONDS)
                        receive_file(stream_reader(self.rfile), path, expected=int(lengths[0]), what="ZIP upload",
                                     probe_end=False, activity="the uploaded ZIP")
                        def import_runner(progress):
                            try:
                                plan = library_workflow(root, progress).prepare(source, path=path)
                                return 200, public_plan(plan)
                            finally:
                                path.unlink(missing_ok=True)
                        job = jobs.start("library-prepare", None, [], import_runner)
                    except BaseException:
                        path.unlink(missing_ok=True)
                        raise
                    self.json_reply(202, {"job": job})
                except (OSError, ValueError, TimeoutError, StewardError) as error:
                    reply = {"message": str(error)}
                    if getattr(error, "issue_kind", None):
                        reply["issue_kind"] = error.issue_kind  # AW-11: e.g. low_space, invalid_archive
                    self.json_reply(400, reply)
                return
            if route == "api/feature-preference":
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    if (len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= 8192
                            or "Transfer-Encoding" in self.headers or urlsplit(self.path).query
                            or self.headers.get("Content-Type") != "application/json"):
                        raise ValueError("The feature editor accepts a small JSON form only.")
                    request = json.loads(self.rfile.read(int(lengths[0])))
                    key = save_feature(root, request)
                    synced = sync_records(root) if root == ROOT else True
                    self.json_reply(200, {"feature": key, "synced": synced})
                except (OSError, ValueError, KeyError, TimeoutError) as error:
                    self.json_reply(400, {"message": str(error)})
                return
            if self.headers.get_all("Content-Length") not in (None, ["0"]) or "Transfer-Encoding" in self.headers or urlsplit(self.path).query:
                self.json_reply(400, {"message": "This action accepts no body or URL parameters."})
                return
            if route == "api/launch-wow":
                try:
                    with file_lock(jobs.lock_path, timeout_seconds=0):
                        self.json_reply(200, launch_wow(root))
                except (ValueError, RuntimeError, OSError, TimeoutError) as error:
                    self.json_reply(409, {"message": str(error)})
                return
            if route == "api/summarize-changes":
                try:
                    saved = self.headers.get_all("X-Steward-Changelog", [])
                    selected = self.headers.get_all("X-Steward-Addons", [])
                    if bool(saved) == bool(selected) or len(saved) > 1 or len(selected) > 1:
                        raise ValueError("Choose either selected addons or one saved compilation.")
                    value = (changelogs.load_bundle(root, saved[0]) if saved else
                             changelogs.bundle(build_snapshot(root), selected[0].split(",")))
                    changelogs.save_bundle(root, value)
                    job = summaries.start("summarize-changes", value["id"], [e["key"] for e in value["entries"]],
                                          lambda progress: changelogs.summarize(root, value, progress))
                    self.json_reply(202, {"job": job, "bundle": value})
                except TimeoutError:
                    self.json_reply(409, {"message": "A summary is already running. You can keep updating addons."})
                except (OSError, ValueError, KeyError) as error:
                    self.json_reply(400, {"message": str(error)})
                return
            if route == "api/publisher-source":
                keys = self.headers.get_all("X-Steward-Addon", [])
                sources = self.headers.get_all("X-Steward-Source", [])
                if len(keys) != 1 or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", keys[0]) or len(sources) != 1:
                    self.json_reply(400, {"message": "Choose an addon and one of its listed sources."})
                    return
                try:
                    with file_lock(jobs.lock_path, timeout_seconds=0):
                        from project_store import binding
                        changed = (library_workflow(root).switch_source(keys[0], sources[0]) if binding(root)
                                   else save_publisher(root, keys[0], sources[0]))
                        synced = sync_records(root) if changed and root == ROOT else True
                    self.json_reply(200, {"changed": changed, "synced": synced,
                                         "message": "Update source saved. Check for Updates to get releases from this source."})
                except TimeoutError:
                    self.json_reply(409, {"message": "Wait for the current update job before changing its source."})
                except ValueError as error:
                    self.json_reply(400, {"message": str(error)})
                return
            ids = self.headers.get_all("X-Steward-Plan", [])
            choices = self.headers.get_all("X-Steward-Addons", [])
            confirmations = self.headers.get_all("X-Steward-Apply", [])
            preparing = route == "api/prepare-updates"
            live = route in ("api/review-apply", "api/apply-updates", "api/update-addons")
            applying = route == "api/apply-updates"
            keys = choices[0].split(",") if len(choices) == 1 else []
            if (
                (preparing or live) != (len(ids) == 1) or any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in ids)
                or (not preparing and not live and ids)
                or live != (len(choices) == 1) or (not live and choices)
                or (live and (not keys or len(keys) != len(set(keys))
                              or any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", key) for key in keys)))
                or applying != (len(confirmations) == 1) or (not applying and confirmations)
                or any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in confirmations)
            ):
                self.json_reply(400, {"message": "Use the exact reviewed plan, selected addons, and confirmation for this action."})
                return
            launch = self.headers.get("X-Steward-Launch") == "1"
            brief = self.headers.get("X-Steward-Summary") == "1"
            if (self.headers.get_all("X-Steward-Launch") not in (None, ["1"])
                    or self.headers.get_all("X-Steward-Summary") not in (None, ["1"])
                    or ((launch or brief) and route != "api/update-addons")):
                self.json_reply(400, {"message": "Launch and summary options belong to an update request."})
                return
            asynchronous = self.headers.get("X-Steward-Async") == "1"
            if route == "api/update-addons" and not asynchronous:
                self.json_reply(400, {"message": "Updates need the dashboard progress connection."})
                return
            if asynchronous:
                try:
                    def run(progress):
                        if route == "api/update-addons":
                            notes = changelogs.bundle(build_snapshot(root), keys)
                            notes_id = changelogs.save_bundle(root, notes)
                            changelogs.record_result(root, notes_id, "requested")
                            workflow = library_workflow(root, progress)
                            code, result = workflow.update(lambda report: run_native_update(root, ids[0], keys, progress=report))
                            changelogs.record_result(root, notes_id, "installed" if code == 200 else "not_completed")
                            if code == 200:
                                if brief:
                                    try:
                                        summary_job = summaries.start("summarize-changes", notes_id, keys,
                                            lambda report: changelogs.summarize(root, notes, report))
                                        result["summary_job"] = summary_job["id"]
                                    except (OSError, ValueError, RuntimeError, TimeoutError):
                                        result["summary_message"] = "Another summary is running. Your changes are saved for later."
                                if launch:
                                    try:
                                        result["launch"] = launch_wow(root)
                                    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
                                        result["launch"] = {"message": str(error), "failed": True}
                            return code, result | {"changelog_id": notes_id}
                        if live:
                            return run_live_update(root, ids[0], keys, confirmations[0] if applying else None, progress=progress)
                        if preparing:
                            return run_prepare(root, ids[0], progress=progress)
                        progress("checking_publishers", message="Checking GitHub and CurseForge in the background")
                        return run_update_check(root, progress)
                    update_game = ProjectLibrary(root).game if live else None
                    job = jobs.start(route.split("/")[1], ids[0] if ids else None, keys, run,
                                     update_game=update_game)
                except UpdateJobBusy as error:
                    self.json_reply(409, {"message": str(error)})
                except TimeoutError:
                    self.json_reply(409, {"message": "An update job is already running. Its progress is shown below."})
                else:
                    self.json_reply(202, {"job": job})
                return
            if jobs.current() and jobs.current()["status"] == "running":
                self.json_reply(409, {"message": "An update job is already running."})
                return
            if not update_lock.acquire(blocking=False):
                self.json_reply(409, {"message": "A publisher check or update is already running."})
                return
            try:
                with file_lock(jobs.lock_path, timeout_seconds=0):
                    if live:
                        with update_job_guard(ProjectLibrary(root).game):
                            code, result = run_live_update(root, ids[0], keys, confirmations[0] if applying else None)
                    else:
                        code, result = run_prepare(root, ids[0]) if preparing else run_update_check(root)
            except UpdateJobBusy as error:
                code, result = 409, {"message": str(error)}
            except TimeoutError:
                code, result = 409, {"message": "An update job is already running."}
            finally:
                update_lock.release()
            self.json_reply(code, result)

        def method_not_allowed(self):
            self.reply(405, b"Method not allowed.")

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = method_not_allowed

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    return server, f"http://127.0.0.1:{server.server_port}/{token}/"


def main():
    global ROOT
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--workspace-root", required=True, type=workspace_root,
                        help="Steward workspace holding the live config and reports")
    parser.add_argument("--no-browser", action="store_true", help="Print the private local URL without opening it")
    parser.add_argument("--check", action="store_true", help="Read the evidence, print counts, and exit without starting a server")
    args = parser.parse_args()
    ROOT = args.workspace_root
    bound_roots = {
        "harness_state.ROOT": harness_state.ROOT,
        "harness_state.REPORTS": harness_state.REPORTS,
        "steward.ROOT": steward.ROOT,
        "launch_brief.ROOT": launch_brief.ROOT,
        "ui_evidence.ROOT": ui_evidence.ROOT,
    }
    expected = {name: ROOT / "reports" if name == "harness_state.REPORTS" else ROOT
                for name in bound_roots}
    mismatched = [name for name, path in bound_roots.items() if path != expected[name]]
    if mismatched:
        parser.error("Workspace routing mismatch in " + ", ".join(mismatched) + ". Restart with one --workspace-root.")
    if args.check:
        snapshot = build_snapshot(ROOT)
        print(json.dumps({"counts": snapshot["counts"], "updates": snapshot["updates"],
                          "test_counts": snapshot["test_counts"], "warnings": snapshot["warnings"]}, indent=2))
        return 1 if snapshot["warnings"] else 0
    server, url = make_server()
    print("Forever Steward - local evidence preview", flush=True)
    print("Check for Updates reads publisher metadata headlessly and saves local results.", flush=True)
    print(f"Open: {url}", flush=True)
    print("Keep this window open. Press Ctrl+C to stop the preview.", flush=True)
    if not args.no_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\nPreview stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
