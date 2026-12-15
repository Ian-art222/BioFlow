"""Isolated synthetic regressions for both directions of the file journal."""

import pytest

from bioflow.core.errors import SafetyError, UsageError
from bioflow.core.models import ArtifactSpec
from bioflow.services import artifacts, branches, cleanup, plans
from tests.conftest import make_node, make_run


def output(s, name="a", parents=None):
    module = "2.细胞聚类" if parents else "1.数据质控"
    return make_run(s, make_node(s, module, name), inputs=parents, outputs=[f"{module}/{name}.tsv"])


def apply(s, p):
    return plans.apply_plan(s, p["id"], digest=p["digest"])


@pytest.mark.parametrize("same,multiple", [(False, False), (True, False), (False, True)])
def test_kept_closure(session, same, multiple):
    s = session
    a, c = output(s), output(s, "c")
    b = output(s, "b", [a])
    branches.create_branch(s, name="keep", tips=[a] + ([c] if multiple else []))
    branches.create_branch(s, name="drop", tips=[a if same else b, c])
    p = cleanup.prepare_archive(s, branch_names=["drop"])
    apply(s, p["plan"])
    assert (s.root / "1.数据质控/a.tsv").exists()
    assert (s.root / "1.数据质控/c.tsv").exists() == multiple
    assert (s.root / "2.细胞聚类/b.tsv").exists() == same


def test_scope(session):
    a = output(session)
    branches.create_branch(session, name="keep", tips=[a])
    before = session.revision
    with pytest.raises(UsageError):
        cleanup.prepare_archive(session, branch_names=["keep"], run_ids=[a])
    assert session.revision == before
    assert not cleanup.collect_archive_candidates(session, run_ids=[a, a])["candidates"]


def test_protection(session):
    path = "1.数据质控/a.tsv"
    (session.root / path).write_text("AAA")
    for protected in (False, True):
        try:
            row = artifacts.register_artifact(session, ArtifactSpec(relpath=path, kind="output", protected=protected))
        except SafetyError:
            assert protected
            return
        assert row.get("artifact", row)["protected"] == protected


def test_never_downgrade_protected(session):
    path = "1.数据质控/keep.txt"
    (session.root / path).write_text("keep")
    first = artifacts.register_artifact(session, ArtifactSpec(relpath=path, protected=True))
    second = artifacts.register_artifact(session, ArtifactSpec(relpath=path, protected=False))
    assert second["protected"] and first["id"] == second["id"]
