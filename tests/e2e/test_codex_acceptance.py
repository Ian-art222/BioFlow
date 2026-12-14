"""Check host acceptance invariants with synthetic responses and no real client."""

import pytest


def test_host_handoff_checks_content_and_repeat_snapshot():
    from scripts.codex_acceptance import verify_resume

    def call(tool, **params):
        assert tool == "resume_session"
        if params["detail"] == "usage":
            return {"total_tokens": 42}
        if params["since"] == "start":
            return {"context": {"checkpoint_id": "saved", "next_steps": ["verify"]}, "token": "t"}
        assert params["since"] == "t"
        return {"kind": "unchanged"}

    verify_resume(call, "saved", 42)
    with pytest.raises(ValueError):
        verify_resume(call, "wrong", 42)
    with pytest.raises(ValueError):
        verify_resume(call, "saved", 41)


def test_native_hook_trust_is_limited_to_generated_commands(tmp_path):
    import shlex

    from scripts.codex_hooks_acceptance import trust_config

    path = tmp_path / "hooks.json"
    cmd = shlex.join(
        [
            "/path/to/cli",
            "--project",
            "/tmp/our project",
            "codex-hook",
            "--session-key",
            "acceptance",
        ]
    )
    entries = [
        dict(
            sourcePath=str(path),
            command=cmd,
            eventName=e,
            currentHash="sha256:1",
            key=f"key-{i}",
            enabled=True,
            trustStatus="untrusted",
            handlerType="command",
        )
        for i, e in enumerate(("sessionStart", "postModelRequest"))
    ]
    assert trust_config(entries, path, cmd).count("trusted_hash") == 2
    for changes in (
        {"command": cmd + " extra"},
        {"sourcePath": "/different"},
        {"enabled": False},
        {"handlerType": "agent"},
        {"eventName": "stop"},
    ):
        with pytest.raises(ValueError):
            trust_config([entries[0], {**entries[1], **changes}], path, cmd)
