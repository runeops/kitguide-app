"""Local-dashboard adapter for the shared organizational feature plan."""
from feature_plan import FeaturePlan
from harness_state import read_json

RELATIVE = "config/feature-preferences.json"


def store(root, for_projection=False):
    from project_store import binding, native
    if binding(root):
        library = native(root)
        # KG-01e: read first; the read may refresh library.file to the canonical key, and the plan lives beside it.
        addons = [{"id": key, "name": row["name"], "version": row["version"]}
                  for key, row in library.read()["packages"].items()]
        # KG-01f: every save re-binds the plan's path under the sibling lock (FeaturePlan.saving).
        return FeaturePlan(library.file.with_suffix(".features.json"), addons=addons, library=library)
    base_path = root / "config/feature-owners.json"
    base = read_json(base_path)["features"] if base_path.is_file() else []
    lock_path = root / "reports/addon-lock.json"
    try:
        packages = read_json(lock_path)["packages"] if lock_path.is_file() else []
    except (OSError, ValueError, KeyError):
        if not for_projection:
            raise
        packages = []  # The dashboard reports invalid inventory separately; do not break the whole page.
    manifest_path = root / "config/addon-plan.json"
    try:
        manifest = read_json(manifest_path) if manifest_path.is_file() else {}
    except (OSError, ValueError):
        if not for_projection:
            raise
        manifest = {}
    names = {p["key"]: p.get("name", p["key"]) for p in manifest.get("addons", []) if "key" in p}
    addons = [{"id": p["key"], "name": names.get(p["key"], p.get("name", p["key"])),
               "version": p.get("version", ""), "installed": p.get("package_status", p.get("outcome", "installed")) == "installed"}
              for p in packages]
    return FeaturePlan(root / RELATIVE, base, addons)


def load(root):
    plan = store(root)
    value = plan.load()
    return value, plan.revision(value)


def save(root, request):
    return store(root).change(request)


def action(root, request, progress=lambda *a, **k: None):
    plan = store(root)
    operation = request.get("action")
    if operation == "draft":
        return plan.draft(request, root / "staging-during-play/summary-scratch", progress)
    if operation == "accept":
        return plan.accept(request)
    if operation == "undo":
        return plan.undo(request)
    if operation in {"save", "remove", "reset"}:
        plan.change(request)
    elif operation != "snapshot":
        raise ValueError("Unknown feature-plan action.")
    return plan.snapshot()


def project(root, observations):
    snapshot = store(root, for_projection=True).snapshot()
    from project_store import binding, native
    aliases = {key: row.get("project_key", "added-" + key) for key, row in native(root).read()["packages"].items()} if binding(root) else {}
    observed = {f["feature"]: f for f in observations}
    rows = []
    for setting in snapshot["features"]:
        key = setting["feature"]
        row = dict(observed.get(key, {"feature": key, "owner": "", "target_owner": "", "scope": "",
                    "status": "not_recorded", "settings": [], "evidence": [], "reason": ""}))
        row.update(name=setting["name"], hidden=setting["hidden"], preferred_owner=aliases.get(setting["owner"], setting["owner"]),
                   preferred_scope=setting["scope"], supports=[support | {"addon": aliases.get(support["addon"], support["addon"])} for support in setting["supports"]],
                   protected=setting["protected"], customized=setting["origin"] != "existing plan")
        rows.append(row)
    return rows, snapshot["revision"]
