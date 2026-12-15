import json

import pytest

from bioflow.core.models import ClaimSpec, FinishSpec, RunSpec
from bioflow.services import claims, nodes, numbers
from tests.conftest import make_node, write_file


def table(session, rows, extension="tsv", protected=False, script=None):
    node = make_node(session, "1.数据质控", "numeric")
    path = f"1.数据质控/index.{extension}"
    spec = RunSpec(method="test", input_complete=True, script={"path": script} if script else None)
    rid = nodes.register_run(session, node, spec)["run"]["id"]
    body = "id,group,panel,value,unit,private\n" + rows
    write_file(session.root, path, body.replace(",", "\t") if extension == "tsv" else body)
    nodes.finish_run(
        session, rid, FinishSpec(outputs=[{"relpath": path, "protected": protected}], exit_code=0)
    )
    aid = next(a["id"] for a in session.repo.refs_of_run(rid) if a["ref_role"] == "output")
    locator = dict(
        section="indices",
        panel="A",
        number=dict(
            key_column="id",
            key="k",
            group_column="group",
            group="test",
            column="value",
            unit_column="unit",
            unit="mg",
            expected="1.23",
            places=2,
            rounding="half_up",
        ),
    )
    row = claims.register(
        session,
        ClaimSpec(
            text="test reading",
            links=[dict(run_id=rid, artifact_id=aid, relation="supports", locator=locator)],
        ),
    )
    return row, session.root / path


@pytest.mark.parametrize("ext", ["csv", "tsv"])
def test_panel_lookup_by_key_and_group(session, ext, cli_env):
    claim, path = table(
        session, "k,other,A,9,mg,secret\nk,test,B,6,mg,secret\nk,test,A,1.225,mg,secret\n", ext
    )
    rev = session.revision
    data = json.loads(cli_env("--json", "claim", "check", claim["id"]).stdout)["data"]
    result = data["checks"][0]
    assert result["status"] == "match" and result["value"] == "1.225"
    assert result["rounded"] == "1.23" and result["key"] == "k" and result["panel"] == "A"
    assert "secret" not in str(data) and session.revision == rev
    path.write_text("replacement")
    assert numbers.check(session, claim["id"])["checks"][0]["status"] == "fingerprint_changed"
    path.unlink()
    assert numbers.check(session, claim["id"])["checks"][0]["status"] == "missing_on_disk"


@pytest.mark.parametrize(
    "rows,status",
    [
        ("k,test,A,1.23,mg,x\nk,test,A,1.23,mg,y", "duplicate_key"),
        ("k,test,A,-1.23,mg,x", "opposite_direction"),
        ("k,test,A,100,g,x", "unit_mismatch"),
        ("k,test,A,100,mg,x", "value_mismatch"),
        ("other,test,A,1.23,mg,x", "key_not_found"),
        ("k,test,A,NaN,mg,x", "invalid_number"),
        ("k,test,A,1.23", "invalid_table"),
    ],
)
def test_diagnostics(session, rows, status):
    claim, _ = table(session, rows)
    assert numbers.check(session, claim["id"])["checks"][0]["status"] == status


@pytest.mark.parametrize("ext,protected", [("bam", False), ("csv", True)])
def test_binary_and_protected_never_opened(session, ext, protected, monkeypatch):
    claim, _ = table(session, "k,test,A,1.23,mg,x", ext, protected)
    monkeypatch.setattr(numbers, "_read", lambda *a: pytest.fail("unexpected read"))
    assert numbers.check(session, claim["id"])["checks"][0]["status"] == "unsupported_source"
