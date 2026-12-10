"""``reload.mcp`` pins the caller's session cwd for the reconcile: the control dispatch carries no
session cwd, and the reconcile resolves the project root from it — without the pin, a session
launched in a project reconciles against the gateway process's directory and never sees the
project's servers."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.runtime_cwd import resolve_agent_cwd
import gateway.session_ancillary as ancillary
from gateway import session_authorities
from gateway import session_policy
from gateway import session_persistence
from tools.mcp import manager as mcp_manager


@pytest.mark.asyncio
async def test_reload_mcp_pins_the_session_cwd_for_the_reconcile(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    captured: dict[str, Path] = {}

    def fake_reconcile():
        captured["cwd"] = resolve_agent_cwd()
        return {"removed": [], "added": [], "pending": []}

    monkeypatch.setattr(
        mcp_manager, "reconcile_mcp_servers_with_config", fake_reconcile
    )
    monkeypatch.setattr(mcp_manager, "retry_mcp_connections_now", lambda: None)
    monkeypatch.setattr(mcp_manager, "mcp_servers_not_connected", list)
    monkeypatch.setattr(mcp_manager, "mcp_servers_ready", list)
    monkeypatch.setattr("tools.mcp.runtime.wake_disconnected_mcp_servers", lambda: None)
    monkeypatch.setattr(
        session_policy,
        "restore_policy",
        lambda _blob: SimpleNamespace(cwd=str(project)),
    )
    monkeypatch.setattr(
        session_persistence,
        "authority_persistence",
        lambda _authority: SimpleNamespace(
            bindings=SimpleNamespace(
                receipt=lambda _sid: SimpleNamespace(policy="blob")
            )
        ),
    )
    monkeypatch.setattr(
        session_authorities, "served_profile_name", lambda _profile: "default"
    )

    runner = SimpleNamespace(
        config=SimpleNamespace(multiplex_profiles=False),
        _mcp_reload_refresh_cached_agents=lambda *_args: None,
    )
    connection = SimpleNamespace(
        actor=SimpleNamespace(capabilities={"session:control"}),
        authority=SimpleNamespace(
            runner=runner,
            profile_id="default",
            sessions={"sid-1": SimpleNamespace(source=None)},
        ),
    )

    result = await ancillary.reload_mcp(
        connection, SimpleNamespace(session_id="sid-1"), {"confirm": True}
    )

    assert result["status"] == "reloaded"
    # Without the pin the reconcile sees the process's TERMINAL_CWD/cwd, not the session's project.
    assert captured["cwd"] == project
