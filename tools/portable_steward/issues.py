"""AW-07: one shared taxonomy for exceptional update states.

Every issue is a typed record: `kind` names the cause, `action` names the one next action, and
`message` keeps the original evidence (the engine's own error text, never a generic failure).
The native desktop and the connected dashboard both read these records; they only label them.
"""
from zipfile import BadZipFile

# The seven named AW-07 categories, and the kind that records each one.
NAMED_CATEGORIES = {
    "publisher_interaction": "publisher_interaction",
    "incompatible_artifact": "incompatible_artifact",
    "ambiguous_identity": "ambiguous_identity",
    "changed_local_files": "changed_files",
    "required_dependency": "dependency",
    "interrupted_transaction": "recovery_required",
    "explicit_user_hold": "user_hold",
}

ISSUE_ACTIONS = {
    # The seven named categories.
    "publisher_interaction": "open_publisher",
    "incompatible_artifact": "find_compatible_release",
    "ambiguous_identity": "choose_release",
    "changed_files": "review_changed_files",
    "dependency": "review_dependencies",
    "recovery_required": "recover",
    "user_hold": "review_hold",
    # Exceptional states from earlier slices; each still names its own cause.
    "stale_selection": "refresh_updates",
    "game_open": "close_game",
    "ownership": "review_ownership",
    "invalid_archive": "review_archive",
    "low_space": "free_space",
    "storage_unavailable": "check_storage",
    "unknown": "review_details",
}

# The order in which simultaneous causes must be resolved. An interrupted transaction blocks every
# write, so it always comes first. A user's own hold comes next: Kitguide asks nothing else about a
# release the user held. A changed release makes the rest of its evidence out of date. Local files,
# the environment and the artifact follow, and a dependency waits for its provider's own cause.
PRECEDENCE = (
    "recovery_required", "user_hold", "stale_selection", "changed_files", "ownership", "game_open",
    "low_space", "storage_unavailable", "ambiguous_identity", "incompatible_artifact", "invalid_archive",
    "publisher_interaction", "dependency", "unknown",
)

# A release with one of these recorded causes is never part of a results retry. Retrying the same
# exact release cannot clear them: each needs its own review or the user's decision first.
RESOLVE_FIRST = frozenset({"user_hold", "changed_files", "ownership", "ambiguous_identity",
                           "incompatible_artifact"})


def issue_for(error, *, kind=None):
    """The typed issue for a technical error or engine message.

    A technical blocker never becomes an explicit user hold: `user_hold` is only ever a recorded
    user decision, so an error or caller that claims it is recorded as `unknown` with its evidence.
    """
    kind = kind or getattr(error, "issue_kind", None)
    if not kind:
        if getattr(error, "manual_download", False):
            kind = "publisher_interaction"
        elif isinstance(error, BadZipFile):
            kind = "invalid_archive"
    if kind not in ISSUE_ACTIONS or kind == "user_hold":
        kind = "unknown"
    issue = {"kind": kind, "action": ISSUE_ACTIONS[kind], "message": str(error)}
    if kind == "game_open" and getattr(error, "defer_available", False):
        # WoW itself is open, so this selection may be prepared now and committed after WoW closes.
        issue["defer_available"] = True
    return issue


def rank(issue):
    kind = issue.get("kind") if isinstance(issue, dict) else None
    return PRECEDENCE.index(kind) if kind in PRECEDENCE else len(PRECEDENCE)


def ordered(causes):
    """Distinct causes, first prerequisite first. The first record of each kind keeps its evidence."""
    seen, kept = set(), []
    for cause in causes:
        if isinstance(cause, dict) and cause.get("kind") not in seen:
            seen.add(cause.get("kind"))
            kept.append(cause)
    return sorted(kept, key=rank)
