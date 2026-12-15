"""Resolve the most recent relevant event per projection without writing on reads."""

import os
from threading import Lock

# Unknown actions are barriers for every projection. Only explicitly audited
# operations whose effects are known can preserve older entries.
_PROJECTIONS = {"graph", "focus", "issues", "summary", "inventory", "candidates", "status", "trace"}
_AFFECTS = {
    "usage_received": (),
    "checkpoint_saved": (),
    "external_job_observed": (),
    "parameter_event_recorded": (),
    "environment_observed": (),
    "search_index_rebuilt": (),
    "plan_approved": (),
    "plan_token_consumed": (),
    "plan_applied:dependency_revision": ("issues", "status"),
    "plan_prepared": ("status", "issues"),
    "plan_expired": ("status", "issues"),
    "run_validation_recorded": ("graph",),
    "artifact_registered": ("focus", "inventory", "trace", "status", "issues"),
    "artifact_status_refreshed": ("inventory", "trace", "status"),
    "artifact_protection_changed": (),
    "branch_created": ("status", "trace"),
    "node_created": ("status",),
    "module_registered": ("status", "inventory", "trace"),
}
HISTORY_LIMIT = 1024


def enabled():
    return os.getenv("BIOFLOW_QUERY_CACHE") != "0"


def affected(action, target):
    if action == "query_cache_entry_updated" and target in _PROJECTIONS:
        return (target,)
    return _AFFECTS.get(action, _PROJECTIONS)


def generation(session, name):
    """Return project, revision and event at the last invalidation of this projection."""
    stamp = session.db.context_stamp()
    if stamp is None:
        return None
    cached = getattr(session, "_review_generations", None)
    if cached and cached[0] == stamp:
        return cached[1].get(name)
    project = session.project_id
    missing = _PROJECTIONS.copy()
    found = {}
    # Read all intervening events, including earlier actions in the same transaction.
    for event, revision, action, target in session.db.connection.execute(
        "SELECT id,revision,action,target_id FROM events ORDER BY rowid DESC LIMIT ?",
        (HISTORY_LIMIT,),
    ):
        for key in missing.intersection(affected(action, target)):
            found[key] = (project, revision, event)
            missing.remove(key)
        if not missing:
            break
    if session.db.context_stamp() != stamp:
        return None
    session._review_generations = (stamp, found)
    return found.get(name)


def cache_key(session, name, revision, stamp):
    # When the history window has no anchor, retain only exact-generation hits.
    anchor = generation(session, name)
    return (session.root, stamp[0][:2], anchor) if anchor else (session.root, revision, stamp)


class Latest:
    """Keep at most one generation. Callers must not expose mutable cached objects."""

    def __init__(self, name):
        self.name = name
        self._key = None
        self._value = None
        self._lock = Lock()

    def read(self, session, revision, load, *, scope=None, allowed=lambda _: True):
        stamp = session.db.context_stamp()
        if stamp is None or not enabled():
            return load()
        key = (cache_key(session, self.name, revision, stamp), scope)
        with self._lock:
            if key == self._key:
                return self._value
        value = load()
        if allowed(value) and session.db.context_stamp() == stamp:
            with self._lock:
                self._key, self._value = key, value
        return value
