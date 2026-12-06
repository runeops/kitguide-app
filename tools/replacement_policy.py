"""Exact release policy shared by replacement planning and read-only preview."""

import hashlib

from harness_state import canonical_json


# The source review in reports/installation-report.md binds this optional root
# to one publisher artifact. An updated file must receive a new review.
ENGLISH_GEARQUEST = {
    "key": "gearquest-forever",
    "project_id": 1698950,
    "file_id": 9539733,
    "source_url": "https://www.curseforge.com/wow/addons/gearquest-forever",
    "archive_sha256": "871e9dc0df989c796203ccef14ff9bb5c045908c4ed040f03abe34e0323e3534",
    "folder": "GearQuestForever_Languages",
}

# The retained installed 1.1.1 archive also contains this optional folder,
# which was intentionally omitted from the owner's English-only installation.
ENGLISH_GEARQUEST_BASELINE = {
    "version": "1.1.1",
    "archive_sha256": "b486d4e23f890ef2cf05652c1404fb19fc92aa7e6cfe32a1c1f945cdcdd2aa36",
    "folder": "GearQuestForever_Languages",
}

# These exact releases bundle an optional contribution SavedVariables module.
# The manual installation receipt records the existing folder scope.
SPOKEN_EXISTING_SCOPE = {
    "key": "spoken",
    "file_id": 731809716,
    "source_url": "https://github.com/rusty-key/spoken-wow",
    "archive_sha256": "82d442b488f8b25434014e896950d3cfa14058e194271b8afe007b99e07b64a2",
    "folder": "SpokenContributions",
}
SPOKEN_383_SHA256 = "b3c820365bd3f4f3324085120b4bc4dc3d30a77f3017ef6c69c454f82e101dc7"

# Audited additions from the exact official bundles. These are owned components,
# not separate packages. Original folder absence is part of rollback evidence.
BUNDLED_ADDITIONS = {
    ("spoken", 745737036, "f3903b305781b44099990393d81ed77f6db8091b44049943aa0179c1a4c83f41"): ["SpokenContributions"],
    ("questie", 745727013, "9c612534713b75c06489cc2d9b38424b4bff33501191011dd33aa00eeb3fb6c7"): ["QuestieTrace"],
}
ENGLISH_GEARQUEST_RELEASES = (ENGLISH_GEARQUEST, ENGLISH_GEARQUEST | {
    "file_id": 9624186,
    "archive_sha256": "bcc0b10ea5c7698ac79fbbf2827e7ac2415615da05d6ce2cae3ccf31c87980df",
})


def bundled_additions(audit, record, job):
    additions = BUNDLED_ADDITIONS.get((job["key"], job.get("file_id"), audit["archive_sha256"]), [])
    return [folder for folder in additions if folder not in record["folders"]]


def gearquest_omission(row, record, job):
    rule = next((rule for rule in ENGLISH_GEARQUEST_RELEASES
                 if job.get("file_id") == rule["file_id"] and row["archive_sha256"] == rule["archive_sha256"]), None)
    if rule is None:
        return []
    folder = rule["folder"]
    expected_hold = f"The archive folder set differs from the installed owner. Added: {folder}. Removed: none."
    if (row["key"] == rule["key"] and job.get("project_id") == rule["project_id"]
            and job["file_id"] == rule["file_id"] and row["archive_sha256"] == rule["archive_sha256"]
            and row["status"] == "audited_with_holds" and row["holds"] == [expected_hold]
            and sorted(row["archive_folders"]) == sorted([*record["folders"], folder])
            and folder.casefold() not in row["required_toc_dependencies"]):
        return [folder]
    return []


def spoken_omission(audit, record, job):
    # The owner explicitly requested the complete Spoken bundle on 15 November.
    # Keep historical omission constants only to reconstruct old baselines.
    return []


def verify_omission(operation):
    omitted = operation["omitted_folders"]
    if omitted and (operation["route"] != "manual" or not any(
        omitted == [rule["folder"]]
        and all(operation[field] == rule[field] for field in ("key", "source_url", "file_id", "archive_sha256"))
        for rule in (*ENGLISH_GEARQUEST_RELEASES, SPOKEN_EXISTING_SCOPE)
    )):
        raise ValueError("The folder omission differs from the exact reviewed publisher artifact.")


def plan_digest(plan):
    return hashlib.sha256(canonical_json({key: value for key, value in plan.items() if key != "replacement_id"})).hexdigest()
