"""FR-21: environment collection uses fixed probes and never runs analysis code."""

from __future__ import annotations

import shutil

import pytest

from bioflow.core.errors import NotFoundError, UsageError
from bioflow.runtime import Session
from bioflow.services import environment as environment_service
from tests.conftest import make_node, make_run


def test_collect_platform_and_python(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, outputs=[])
    before = session.repo.run(run)

    result = environment_service.collect_environment(
        session, run_id=run, probes=["platform", "python"]
    )
    assert [o["probe"] for o in result["observations"]] == ["platform", "python"]
    assert all(o["status"] == "observed" for o in result["observations"])
    python_observation = next(o for o in result["observations"] if o["probe"] == "python")
    assert python_observation["parsed"]["version"]

    stored = environment_service.list_observations(session, run_id=run)
    assert len(stored["observations"]) == 2
    assert all(o["confirmed"] is False for o in stored["observations"])
    assert session.repo.run(run)["env"] == before["env"]

    events = session.repo.events(target_id=run)
    assert any(e["action"] == "environment_observed" for e in events)


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="Rscript not installed")
def test_collect_r_session_info(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, outputs=[])
    result = environment_service.collect_environment(session, run_id=run, probes=["r"])
    observation = result["observations"][0]
    assert observation["status"] == "observed"
    assert observation["parsed"]["version"].startswith("4.")
    assert "R version" in observation["output"]


def test_requires_scope(session: Session) -> None:
    with pytest.raises(UsageError):
        environment_service.collect_environment(session)


def test_unknown_probe_rejected(session: Session) -> None:
    node = make_node(session, "1.数据质控", "QC")
    run = make_run(session, node, outputs=[])
    with pytest.raises(UsageError):
        environment_service.collect_environment(session, run_id=run, probes=["shell"])


def test_unknown_run_rejected(session: Session) -> None:
    with pytest.raises(NotFoundError):
        environment_service.collect_environment(
            session, run_id="does-not-exist", probes=["platform"]
        )
