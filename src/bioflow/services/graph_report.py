"""Public graph projection of the workbench's existing read-only observation."""

from secrets import token_urlsafe

from ..core.errors import StorageError

_FIELDS = (
    "run_id",
    "node",
    "module",
    "module_id",
    "version",
    "execution_status",
    "validation_status",
    "validity",
    "review_status",
)


class GraphReport:
    """Share one graph across tabs. Reuse flags are valid only for this observation."""

    def __init__(self, session, data, previous):
        self.revision = data["project"]["revision"]
        runs = data["runs"]
        if previous and previous.revision == self.revision:
            self.structure = previous.structure
            self.key = previous.key
        else:
            # Do not materialize parameters, commands or file bindings for every run.
            methods = session.repo.graph_methods()
            index = {row["run_id"]: i for i, row in enumerate(runs)}
            if any(p not in index or c not in index for p, c in data["edges"]):
                raise StorageError("依赖边引用了缺失的运行")
            self.structure = {
                "nodes": [
                    {**{k: r[k] for k in _FIELDS}, "method": methods.get(r["run_id"])} for r in runs
                ],
                "edges": [(index[p], index[c]) for p, c in data["edges"]],
                "branches": [
                    {k: b[k] for k in ("id", "name", "tips", "status")} for b in data["branches"]
                ],
            }
            # Unrelated project events need not cause a new layout or transfer.
            self.key = (
                previous.key
                if previous and self.structure == previous.structure
                else token_urlsafe(18)
            )
        reusable = {r["run_id"] for r in runs if r["eligibility"]["reusable"] is True}
        self.reuse = "".join(
            "1" if n["run_id"] in reusable else "0" for n in self.structure["nodes"]
        )

    def response(self, batch, since):
        payload = dict(key=self.key, revision=self.revision, file_batch=batch, reuse=self.reuse)
        if since != self.key:
            payload.update(self.structure)
        return payload
