"""Use the existing normal Firefox publisher route for link-based additions."""
from pathlib import Path
import tempfile
from hashlib import sha256
from addon_files import StewardError


class FirefoxPublisher:
    def __init__(self, root):
        self.root = Path(root)

    def resolve(self, intent, beta=False):
        from check_updates import firefox_coverage
        slug = intent["source"].rsplit("/", 1)[-1]
        job = {"key": slug, "slug": slug, "project_id": None}
        if intent["file_id"]:
            job["file_id"] = intent["file_id"]
        row = firefox_coverage([job])[slug]
        if row.get("reason"):
            raise StewardError(row["reason"] + ". Use the publisher page and Import ZIP if it requires interaction.")
        rows = [row] + ([row["beta"]] if beta and row.get("beta") and not intent["file_id"] else [])
        return [{"id": r["file_id"], "project_id": r["project_id"], "version": r["file_name"].removesuffix(".zip"),
                 "name": r["file_name"], "url": r["url"], "changelog_url": r["url"],
                 "beta": r["release_type"] == "beta", "notes": r.get("notes", ""), "provider": "curseforge"}
                for r in rows]

    def download(self, intent, asset, destination, progress):
        from prepare_updates import _firefox_batch
        slug = intent["source"].rsplit("/", 1)[-1]
        expected = intent["source"] + f"/files/{int(asset['id'])}"
        if asset["url"] != expected or (intent["file_id"] and asset["id"] != intent["file_id"]):
            raise StewardError("The selected file differs from the publisher link.")
        folder = self.root / "staging-during-play/prepared-updates" / sha256(expected.encode()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="incoming-", dir=folder) as temporary:
            work = Path(temporary)
            job = {"key": slug, "slug": slug, "project_id": asset["project_id"], "file_id": asset["id"],
                   "name": asset["name"], "file_page": expected}
            row = _firefox_batch([job], work, progress).get(slug, {})
            if row.get("reason") or not (work / asset["name"]).is_file():
                raise StewardError(row.get("reason") or "Publisher download did not complete. Use Import ZIP.")
            (work / asset["name"]).replace(destination)
