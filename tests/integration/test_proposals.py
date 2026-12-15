import json

import pytest

from bioflow.core.errors import ConflictError
from bioflow.core.models import ClaimSpec
from bioflow.services import branches, claims, proposals
from tests.conftest import make_node, make_run, write_file
from tests.integration.test_claim_impact import link


@pytest.fixture
def change(session):
    script = write_file(session.root, "1.数据质控/calc.py", "first")
    node = make_node(session, "1.数据质控", "score")
    before, after = [
        make_run(
            session,
            node,
            params={"limit": i},
            script="1.数据质控/calc.py",
            outputs=[f"1.数据质控/{i}.tsv"],
        )
        for i in (1, 2)
    ]
    figure = make_run(
        session,
        make_node(session, "1.数据质控", "figure"),
        inputs=[before],
        outputs=["1.数据质控/plot.svg"],
    )
    branches.create_branch(session, name="published", tips=[figure])
    claim = claims.register(
        session, ClaimSpec(text="trial conclusion", links=[link(session, figure, panel="a")])
    )
    return before, after, script, claim


def test_preview_stable_read_only_and_rechecks_disk(session, change, cli_env):
    left, right, script, claim = change
    rev = session.revision
    events = session.repo.events()
    preview = proposals.preview(session, left, right)
    cli = cli_env("--json", "proposal", "preview", left, right)
    assert json.loads(cli.stdout)["data"] == preview
    assert preview["base_revision"] == rev and preview["project_id"] == session.project_id
    assert preview["parameters"] == {"limit": {"before": 1, "after": 2}}
    assert preview["before"]["version"] == 1 and preview["after"]["version"] == 2
    assert preview["branches"][0]["name"] == "published"
    assert any(f["path"].endswith("plot.svg") for f in preview["outputs"])
    assert preview["claims"][0]["version_id"] == claim["id"]
    assert preview["claims"][0]["text"] == "trial conclusion"
    assert preview["inputs"][0]["path"] == "1.数据质控/calc.py"
    assert not preview["risks"] and preview["inputs"][0]["registered"]["size"] == 5
    script.write_text("second")
    changed = proposals.preview(session, left, right)
    assert changed["digest"] != preview["digest"] and changed["risks"]
    assert changed["inputs"][0]["observed"]["size"] == 6
    assert session.revision == rev and session.repo.events() == events and not session.repo.plans()


def test_unknown_inputs_and_invalid_pair(session, change):
    left, right, _, _ = change
    node = session.repo.run(left)["node_id"]
    incomplete = make_run(session, node, input_complete=False)
    view = proposals.preview(session, left, incomplete)
    assert incomplete in view["unknown_inputs"]
    with pytest.raises(ConflictError):
        proposals.preview(session, left, left)
    other = make_run(session, make_node(session, "1.数据质控", "other"))
    with pytest.raises(ConflictError):
        proposals.preview(session, left, other)
