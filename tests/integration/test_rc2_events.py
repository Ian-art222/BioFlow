from bioflow.services.workbench import ReadOnlyProject


def test_stream_independent(session, monkeypatch):
    project = ReadOnlyProject(session.root)
    try:
        monkeypatch.setattr(project, "_summary", lambda *_: 1 / 0)
        start = project.stream(None)
        for i in range(80):
            with session.write() as tx:
                session.event(tx, f"test_{i}")
        end = project.stream(start["cursor"])
        assert [x["action"] for x in end["events"]] == [f"test_{i}" for i in range(80)]
        assert end["events"][-1]["revision"] == end["revision"] == session.revision
        assert not project.stream(end["cursor"])["events"]
    finally:
        project.close()


def test_lost_event_anchor_replays_ordered_pages(session):
    with session.write() as tx:
        for index in range(300):
            session.event(tx, f"burst_{index}")
    project = ReadOnlyProject(session.root)
    try:
        page = project.stream("999999_expired")
        assert page["resync"]
        events = list(page["events"])
        while page["more"]:
            page = project.stream(page["cursor"])
            events.extend(page["events"])
        assert [e["action"] for e in events if e["action"].startswith("burst_")] == [
            f"burst_{i}" for i in range(300)
        ]
        assert not project.stream(page["cursor"])["events"]
    finally:
        project.close()
