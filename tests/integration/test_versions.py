import base64
import json
import os
import time

import pytest

from bioflow.core.errors import BioFlowError
from bioflow.core.models import FinishSpec, OutputSpec, RunSpec
from bioflow.services import branches, cleanup, nodes, plans, recovery, versions
from tests.conftest import make_node, make_run
from tests.e2e.test_web import fetch, local_server  # noqa: F401

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def figure(s, n, *, register=True):
    node = make_node(s, "1.数据质控", "火山图")
    rid = nodes.register_run(s, node, RunSpec(method="plot", input_complete=True))["run"]["id"]
    outputs = []
    for ext, data in [("png", PNG), ("pdf", b"%PDF" + bytes(70000)), ("csv", b"a,b")]:
        rel = f"1.数据质控/图 {n}.{ext}"
        (s.root / rel).write_bytes(data)
        outputs.append(OutputSpec(relpath=rel, kind="table" if ext == "csv" else "figure"))
    nodes.finish_run(s, rid, FinishSpec(execution_status="succeeded", outputs=outputs, exit_code=0))
    if register:
        versions.add(s, rid, reason=f"调整 {n}")
    return rid


def apply(s, prepared):
    p = prepared["plan"]
    return plans.apply_plan(s, p["id"], digest=p["digest"])


def test_roundtrip(session, cli_env, local_server):  # noqa: F811
    s = session
    old = figure(s, 1)
    new = figure(s, 2, register=False)
    result = cli_env("--json", "version", "add", new, "--reason", "换色")
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["data"]["preview"]["archive"]) == 3
    rev = s.revision
    assert len(versions.switch(s, new)["archive"]) == 3 and rev == s.revision
    original = s.repo.run(old)
    prepared = versions.switch(s, new, prepare=True)
    path = s.root / "1.数据质控/图 1.png"
    assert path.exists()
    assert apply(s, prepared)["status"] == "applied"
    assert not path.exists() and s.repo.run(old) == original
    with pytest.raises(BioFlowError):
        apply(s, prepared)
    data = json.loads(fetch(local_server, "/api/versions")[1])
    row = next(v for v in data["versions"] if v["run_id"] == old)
    assert row["archived"] == 3 and not row["current"]
    assert row["archive_reason"] == "切换至 V2 · 换色"
    listing = cli_env("version", "list")
    assert listing.exit_code == 0 and "当前" in listing.output and "回收" in listing.output
    assert fetch(local_server, "/api/preview/" + row["png_id"]) == (200, PNG)
    assert fetch(local_server, "/api/preview/" + old)[0] == 404
    path.write_bytes(b"occupied")
    assert versions.switch(s, old)["conflicts"]
    with pytest.raises(BioFlowError):
        versions.switch(s, old, prepare=True)
    assert path.read_bytes() == b"occupied"
    path.unlink()
    assert apply(s, versions.switch(s, old, prepare=True))["status"] == "applied"
    assert path.read_bytes() == PNG
    assert not (s.root / "1.数据质控/图 2.pdf").exists()
    assert apply(s, versions.restore(s, new, prepare=True))["status"] == "applied"
    assert [r["run_id"] for r in versions.history(s)["versions"] if r["current"]] == [old]
    assert not recovery.scan(s)["items"]


def test_retention_and_shared(session):
    s = session
    a, b, c = (figure(s, i) for i in range(3))
    assert apply(s, versions.switch(s, b, keep=0, prepare=True))["status"] == "applied"
    assert len(versions.switch(s, c, keep=2)["archive"]) == 3
    branches.create_branch(s, name="retain", tips=[a])
    make_run(s, make_node(s, "1.数据质控", "引用"), inputs=[b])
    preview = versions.switch(s, c)
    assert not preview["archive"] and len(preview["blocked"]) == 6
    assert apply(s, versions.switch(s, c, prepare=True))["status"] == "applied"
    assert len(list(s.root.rglob("*.png"))) == 3


def test_stale_target_and_failure(session):
    s = session
    a, b = figure(s, 1), figure(s, 2)
    p = versions.switch(s, b, prepare=True)
    target = s.root / "1.数据质控/图 2.png"
    target.write_bytes(b"changed")
    with pytest.raises(BioFlowError):
        apply(s, p)
    assert (s.root / "1.数据质控/图 1.png").exists()
    assert [r["run_id"] for r in versions.history(s)["versions"] if r["current"]] == [a]
    with pytest.raises(BioFlowError):
        versions.switch(s, b, prepare=True)


def test_partial_switch(session, monkeypatch):
    s = session
    a, b = figure(s, 1), figure(s, 2)
    original = cleanup.move_no_replace

    def fail_second(src, dst):
        if sum(1 for p in (s.root / ".bioflow/trash").rglob("图 *") if p.is_file()) >= 1:
            raise OSError("模拟中断")
        original(src, dst)

    monkeypatch.setattr(cleanup, "move_no_replace", fail_second)
    result = apply(s, versions.switch(s, b, prepare=True))
    assert result["status"] == "partial"
    assert [r["run_id"] for r in versions.history(s)["versions"] if r["current"]] == [a]
    assert any(row["action"] == "retry_move" for row in recovery.scan(s)["items"])


def test_web_archive_list_and_preview_protection(session, local_server, cli_env):  # noqa: F811
    s = session
    a, b = figure(s, 1), figure(s, 2)
    result = cli_env("--json", "version", "recycle", b, "--prepare")
    assert result.exit_code == 0, result.output
    assert apply(s, json.loads(result.stdout)["data"])["status"] == "applied"
    with pytest.raises(BioFlowError):
        versions.recycle(s, a, prepare=True)
    data = json.loads(fetch(local_server, "/api/versions")[1])
    assert data["versions"][0]["archived_bytes"] > 70000
    assert "回收站" in fetch(local_server, "/")[1].decode()
    row = data["versions"][0]
    assert row["archived_at"]
    aid = row["png_id"]
    op = cleanup._archive_operation(s.repo, aid)
    (s.root / op["archive_relpath"]).write_bytes(b"not a png")
    assert fetch(local_server, "/api/preview/" + aid)[0] == 404
    assert fetch(local_server, "/api/preview/" + row["files"][1]["id"])[0] == 404
    assert fetch(local_server, "/api/versions", method="POST")[0] == 405
    assert fetch(local_server, "/api/preview/../bioflow.yaml")[0] == 404


def test_subset_and_late_conflict(session):
    s = session
    old = figure(s, 1, register=False)
    versions.add(s, old, reason="初版", files=["1.数据质控/图 1.png"])
    new = figure(s, 2)
    assert len(versions.switch(s, new)["archive"]) == 1
    apply(s, versions.switch(s, new, prepare=True))
    plan = versions.switch(s, old, prepare=True)
    (s.root / "1.数据质控/图 1.png").write_bytes(b"occupied")
    with pytest.raises(BioFlowError):
        apply(s, plan)
    assert (s.root / "1.数据质控/图 1.pdf").exists()
    assert (s.root / "1.数据质控/图 2.png").exists()


def test_no_bypass_and_weak_or_failed_targets(session):
    s = session
    a = figure(s, 1)
    assert not cleanup.collect_archive_candidates(s, run_ids=[a])["candidates"]
    for status in ("failed", "succeeded"):
        rid = make_run(
            s, s.repo.run(a)["node_id"], status=status, outputs=[f"1.数据质控/{status}.rds"]
        )
        with pytest.raises(BioFlowError):
            versions.add(s, rid, reason="不合格")
    b = figure(s, 2)
    plan = versions.switch(s, b, prepare=True)["plan"]
    with pytest.raises(BioFlowError):
        plans.approve_plan(s, plan["id"])
    with pytest.raises(BioFlowError):
        plans.apply_plan(s, plan["id"], digest="bad")
    assert not versions.history(s)["versions"][0]["current"]


def test_recover_interrupted_switch(session, monkeypatch):
    s = session
    a, b = figure(s, 1), figure(s, 2)
    apply(s, versions.switch(s, b, prepare=True))
    plan = versions.switch(s, a, prepare=True)
    original = cleanup.move_no_replace
    moves = []

    def interrupt_last(src, dst):
        original(src, dst)
        moves.append(dst)
        if len(moves) == 6:
            raise KeyboardInterrupt

    monkeypatch.setattr(cleanup, "move_no_replace", interrupt_last)
    with pytest.raises(KeyboardInterrupt):
        apply(s, plan)
    assert all(row["safe_to_apply"] for row in recovery.scan(s)["items"])
    recovery.apply(s)
    assert not recovery.scan(s)["items"]
    assert [row["run_id"] for row in versions.history(s)["versions"] if row["current"]] == [a]


@pytest.mark.skipif(not os.getenv("BIOFLOW_TEST_GECKODRIVER"), reason="isolated browser required")
def test_gallery_browser(session, local_server):  # noqa: F811
    from tests.e2e.web_tabs import check_tabs

    figure(session, 1)
    b = figure(session, 2)
    apply(session, versions.switch(session, b, prepare=True))

    def inspect(request, url):
        def js(code):
            return request("/execute/sync", {"script": "return " + code, "args": []})

        def wait(code):
            for _ in range(60):
                if js(code):
                    return
                time.sleep(0.1)
            pytest.fail(js("document.body.innerText.slice(-500)"))

        request("/url", {"url": url})
        wait("document.querySelectorAll('.edition').length===2")
        js("document.querySelectorAll('.edition input').forEach(i=>i.click())")
        js("document.querySelector('#compare').click()")
        wait(
            "document.querySelectorAll('dialog img').length===2 && "
            "[...document.querySelectorAll('dialog img')].every(i=>i.naturalWidth===1)"
        )
        js("document.querySelector('#closeVersion').click()")
        js(
            "[...document.querySelectorAll('.edition button')].find(b=>b.innerText==='设为当前').click()"
        )
        wait("document.querySelector('dialog').innerText.includes('--prepare')")
        assert "移入回收站" in js("document.querySelector('dialog').innerText")
        js("document.querySelector('#closeVersion').click()")
        for width in [390, 1280]:
            request("/window/rect", {"width": width, "height": 800})
            wait("document.documentElement.scrollWidth<=innerWidth")

    check_tabs(local_server.origin, exercise_tabs=inspect)


def test_shared_data_only_and_finish_hint(session):
    s = session
    old = figure(s, 1)
    a = next(f for f in s.repo.refs_of_run(old) if f["kind"] == "table")
    rid = nodes.register_run(
        s,
        s.repo.run(old)["node_id"],
        RunSpec(method="replot", inputs=[{"artifact_id": a["id"]}], input_complete=True),
    )["run"]["id"]
    path = s.root / "1.数据质控/new.png"
    path.write_bytes(PNG)
    result = nodes.finish_run(
        s,
        rid,
        FinishSpec(
            execution_status="succeeded",
            exit_code=0,
            outputs=[OutputSpec(relpath="1.数据质控/new.png", kind="figure")],
        ),
    )
    assert result["version_hint"]["current_run_id"] == old
    preview = versions.add(s, rid, reason="仅改配色")["preview"]
    assert [f["artifact_id"] for f in preview["blocked"]] == [a["id"]]
    assert len(preview["archive"]) == 2
    apply(s, versions.switch(s, rid, prepare=True))
    assert (s.root / a["relpath"]).exists()
    assert not (s.root / "1.数据质控/图 1.png").exists()


def test_figure_cap_and_protected(session, monkeypatch):
    from bioflow.core import fingerprints
    from bioflow.services import artifacts

    s = session
    node = make_node(s, "1.数据质控", "test")
    rel = "1.数据质控/big.tiff"
    with (s.root / rel).open("wb") as f:
        f.truncate(artifacts.FIGURE_LIMIT + 1)
    protected = "1.数据质控/private.png"
    (s.root / protected).write_bytes(PNG)
    monkeypatch.setattr(
        fingerprints, "sha256_file", lambda *a, **kw: pytest.fail("unexpected read")
    )
    rid = nodes.register_run(s, node, RunSpec(method="plot"))["run"]["id"]
    result = nodes.finish_run(
        s,
        rid,
        FinishSpec(
            outputs=[
                OutputSpec(relpath=rel, kind="figure"),
                OutputSpec(relpath=protected, kind="figure", protected=True),
            ]
        ),
    )
    assert all("sha256" not in a["fingerprint"] for a in result["outputs"])
    with pytest.raises(BioFlowError):
        versions.add(s, rid, reason="受保护")
