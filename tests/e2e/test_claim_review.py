import asyncio
import json
import os
import time
from urllib.parse import urlencode

import pytest

from bioflow.core.models import ClaimSpec
from bioflow.mcp.server import build_server
from bioflow.services import claims
from tests.conftest import write_file
from tests.e2e.test_web import fetch, local_server  # noqa: F401
from tests.e2e.web_tabs import check_tabs
from tests.integration.test_claim_numbers import table
from tests.integration.test_claims import evidence


@pytest.fixture
def draft(session):
    script = "1.数据质控/calc.py"
    write_file(session.root, script, "# never transmitted")
    original, _ = table(session, "k,test,A,1.225,mg,private-cell", script=script)
    link = original["links"][0]
    partial = {k: link[k] for k in ("run_id", "artifact_id", "locator", "relation")}
    partial.update(scope=["A"], excerpt="only group A")
    counter = evidence(session, "counter", "opposes")
    row = claims.register(
        session,
        ClaimSpec(
            text="A B C <label>",
            scope=["A", "B", "C"],
            supersedes_id=original["id"],
            links=[partial, counter],
        ),
    )
    return row, script


def test_three_readers_and_reverse_lookup(session, local_server, draft, cli_env):  # noqa: F811
    row, script = draft
    rev = session.revision
    for field, value in [
        ("version_id", row["id"]),
        ("path", script),
        ("path", "1.数据质控/index.tsv"),
    ]:
        code, raw = fetch(local_server, "/api/claims?" + urlencode({field: value}))
        assert code == 200
        web = json.loads(raw)
        cli = cli_env("--json", "claim", "show", "--" + field.replace("_", "-"), value)
        assert json.loads(cli.stdout)["data"] == web
        result = asyncio.run(
            build_server(session.root).call_tool(
                "get_file_impact", {"section": "claims", field: value}
            )
        )
        assert result.structured_content["data"] == web
        assert "private-cell" not in str(web) and "never transmitted" not in str(web)
        (item,) = web["items"]
        assert item["id"] == row["id"] and item["scope_gaps"] == ["B", "C"]
        if field == "version_id":
            support, oppose = item["links"]
            assert support["check"]["value"] == "1.225" and support["scripts"][0]["path"] == script
            assert support["excerpt"] == "only group A" and oppose["relation"] == "opposes"
            assert item["previous"]["text"] == "test reading" and item["previous"]["version"] == 1
    assert session.revision == rev
    assert fetch(local_server, "/api/claims?path=../outside")[0] == 400
    assert fetch(local_server, "/api/claims", "POST")[0] == 405


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_GECKODRIVER"), reason="local browser required")
def test_browser_claim_review(local_server, draft):  # noqa: F811
    def exercise(request, url):
        request("/url", {"url": url})

        def evaluate(js):
            return request("/execute/sync", {"script": "return " + js, "args": []})

        def wait(js):
            for _ in range(100):
                if evaluate(js):
                    return
                time.sleep(0.1)
            raise AssertionError(js)

        wait("document.querySelector('#claimRows button')!==null")
        evaluate("document.querySelector('#claimRows button').click()")
        wait("document.querySelector('#claimRows').innerText.includes('1.225')")
        text = evaluate("document.querySelector('#claimRows').innerText")
        assert all(
            v in text
            for v in ("反对", "only group A", "calc.py", "<label>", "test reading", "B、C")
        )
        assert "private-cell" not in text
        evaluate("document.querySelector('#claimRows .runSource').click()")
        wait("document.querySelector('#detail').innerText.includes('calc.py')")

    check_tabs(local_server.origin, exercise_tabs=exercise)


def test_sibling_output_does_not_claim_direct_attribution(session):
    from bioflow.services import claim_review
    from tests.conftest import make_node, make_run
    from tests.integration.test_claim_impact import link

    node = make_node(session, "1.数据质控", "two-files")
    rid = make_run(session, node, outputs=["1.数据质控/a.tsv", "1.数据质控/b.tsv"])
    source = link(session, rid)
    chosen = session.repo.artifact(source["artifact_id"])["relpath"]
    other = ({"1.数据质控/a.tsv", "1.数据质控/b.tsv"} - {chosen}).pop()
    claims.register(session, ClaimSpec(text="one file", links=[source]))
    assert not claim_review.page(session, path=other)["items"]
    assert len(claim_review.page(session, path=chosen)["items"]) == 1


def test_experimental_validation_scope_is_not_inferred_from_discovery(session):
    from bioflow.services import claim_review

    manuscript = write_file(session.root, "draft.txt", "三类均获得实验验证")
    discovery = evidence(session, "RNA-seq", "unverified")
    discovery["scope"] = ["气孔相关子集", "其余气孔相关", "第二类", "第三类"]
    validation = evidence(session, "qRT-PCR")
    validation["scope"] = ["气孔相关子集"]
    row = claims.register(
        session,
        ClaimSpec(
            text=manuscript.read_text(), scope=discovery["scope"], links=[discovery, validation]
        ),
    )
    (item,) = claim_review.page(session, version_id=row["id"])["items"]
    assert set(item["scope_gaps"]) == {"其余气孔相关", "第二类", "第三类"}
    assert manuscript.read_text() == "三类均获得实验验证"
    assert item["review_status"] == "exploratory"
