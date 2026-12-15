import pytest

from bioflow.mcp import tools


@pytest.mark.parametrize("enabled", [False, True])
def test_write_denied(session, monkeypatch, enabled):
    monkeypatch.setattr(tools, "WRITES_ENABLED", enabled)
    rev = session.revision
    for result in (tools.save_checkpoint(session.root, {"task": "test"}),
                   tools.register_analysis(session.root, "unknown", {}),
                   tools.prepare_approval(session.root, {})):
        assert result["error"]["code"] == ("approval_required" if enabled else "writes_disabled")
    assert session.revision == rev
