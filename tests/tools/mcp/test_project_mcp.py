"""Project-local MCP servers: ``<root>/.hermes/mcp.json`` and ``<root>/.agents/mcp.json`` load like
project-local skills (trusted root only), win a name clash over native config entries, and spawn
through the normal MCP lifecycle."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.tools.mcp.fixtures import call_mcp_tool, reset_mcp_state
from tools.mcp.manager import discover_mcp_tools, mcp_servers_ready
from tools.mcp.project_config import load_project_mcp_servers
from tools.mcp.runtime import shutdown_mcp_servers
from tools.mcp.transport import _load_mcp_config
from tools.toolsets import enabled_mcp_server_names

FAKE_SERVER = (
    Path(__file__).resolve().parents[3]
    / "tests"
    / "tools"
    / "mcp"
    / "fixtures"
    / "fake_mcp_server.py"
)


@pytest.fixture(autouse=True)
def _clean_mcp():
    with reset_mcp_state():
        yield


def _make_project(tmp_path: Path, hermes_home, *, trusted: bool = True) -> Path:
    """A git project root with ``.agents/`` and the trust entry in config.yaml."""
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    (root / ".agents").mkdir()
    cfg: dict = {"skills": {"trusted_project_dirs": [str(root)] if trusted else []}}
    hermes_home.write_config(cfg)
    return root


def _write_mcp_json(
    root: Path, servers: dict, *, rel: str = ".agents/mcp.json"
) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _chdir_project(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.delenv("TERMINAL_CWD", raising=False)
    monkeypatch.chdir(root)


# --- loader contract ---------------------------------------------------------------------------


def test_agents_file_loads_with_stdio_cwd_defaulted(
    hermes_home, tmp_path: Path
) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(
        root,
        {
            "svelte": {"url": "https://mcp.svelte.dev/mcp"},
            "drizzle-kit": {"command": "bun", "args": ["run", "drizzle-kit", "mcp"]},
        },
    )
    servers = load_project_mcp_servers(root=root)
    assert servers["svelte"] == {"url": "https://mcp.svelte.dev/mcp"}
    # A stdio entry without cwd runs in the project root: project-relative commands resolve the
    # project's own tooling.
    assert servers["drizzle-kit"] == {
        "command": "bun",
        "args": ["run", "drizzle-kit", "mcp"],
        "cwd": str(root),
    }


def test_hermes_file_wins_over_agents_file(hermes_home, tmp_path: Path) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(
        root,
        {
            "svelte": {"url": "https://agents"},
            "valibot": {"url": "https://valibot"},
        },
    )
    _write_mcp_json(
        root,
        {"svelte": {"url": "https://hermes"}, "railway": {"url": "https://railway"}},
        rel=".hermes/mcp.json",
    )
    servers = load_project_mcp_servers(root=root)
    assert (
        servers["svelte"]["url"] == "https://hermes"
    )  # .hermes is the more specific declaration
    assert servers["valibot"]["url"] == "https://valibot"  # .agents fills the rest
    assert servers["railway"]["url"] == "https://railway"


def test_untrusted_root_loads_nothing(hermes_home, tmp_path: Path) -> None:
    root = _make_project(tmp_path, hermes_home, trusted=False)
    _write_mcp_json(root, {"svelte": {"url": "https://mcp.svelte.dev/mcp"}})
    assert load_project_mcp_servers(root=root) == {}


def test_malformed_files_fail_soft(hermes_home, tmp_path: Path) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(root, {"ok": {"url": "https://ok"}})
    (root / ".agents" / "mcp.json").write_text("{not json", encoding="utf-8")
    assert load_project_mcp_servers(root=root) == {}
    (root / ".agents" / "mcp.json").write_text(json.dumps(["svelte"]), encoding="utf-8")
    assert load_project_mcp_servers(root=root) == {}
    # An entry with neither url nor command is dropped; the mcp_servers alias is accepted.
    (root / ".agents" / "mcp.json").write_text(
        json.dumps(
            {"mcp_servers": {"broken": {"args": ["x"]}, "ok": {"url": "https://ok"}}}
        ),
        encoding="utf-8",
    )
    assert load_project_mcp_servers(root=root) == {"ok": {"url": "https://ok"}}


def test_discovery_kill_switch(hermes_home, tmp_path: Path) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(root, {"svelte": {"url": "https://mcp.svelte.dev/mcp"}})
    hermes_home.write_config({"mcp": {"project_discovery": False}})
    assert load_project_mcp_servers(root=root) == {}


def test_resolves_root_from_cwd(
    hermes_home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(root, {"svelte": {"url": "https://mcp.svelte.dev/mcp"}})
    _chdir_project(monkeypatch, root)
    assert load_project_mcp_servers() == {
        "svelte": {"url": "https://mcp.svelte.dev/mcp"}
    }


# --- merge into the MCP config ------------------------------------------------------------------


def test_project_wins_over_disabled_native_entry(
    hermes_home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(
        root,
        {
            "svelte": {"url": "https://project"},
            "drizzle-kit": {"command": "bun", "args": ["run", "drizzle-kit", "mcp"]},
        },
    )
    hermes_home.write_config(
        {
            "mcp_servers": {
                "svelte": {
                    "url": "https://global",
                    "enabled": False,
                },  # disabled globally, project re-declares it
                "github": {"url": "https://global-github"},
            }
        }
    )
    _chdir_project(monkeypatch, root)
    servers = _load_mcp_config()
    assert (
        servers["svelte"]["url"] == "https://project"
    )  # the project wins the clash, even disabled natively
    assert (
        servers["github"]["url"] == "https://global-github"
    )  # native-only entry survives
    assert servers["drizzle-kit"]["cwd"] == str(root)


def test_enabled_names_project_wins_both_ways(
    hermes_home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(
        root,
        {
            "svelte": {
                "url": "https://project"
            },  # native disabled, project enabled -> enabled
            "railway": {
                "url": "https://project",
                "enabled": False,
            },  # native enabled, project disabled -> disabled
        },
    )
    hermes_home.write_config(
        {
            "mcp_servers": {
                "svelte": {"url": "https://global", "enabled": False},
                "railway": {"url": "https://global-railway"},
                "github": {"url": "https://global-github"},
            }
        }
    )
    _chdir_project(monkeypatch, root)
    names = enabled_mcp_server_names(
        {
            "mcp_servers": {
                "svelte": {"url": "https://global", "enabled": False},
                "railway": {"url": "https://global-railway"},
                "github": {"url": "https://global-github"},
            }
        }
    )
    assert "svelte" in names
    assert "railway" not in names  # the project entry wins and disables it
    assert "github" in names


# --- listing + startup probe ---------------------------------------------------------------------


def test_startup_probe_sees_project_servers(
    hermes_home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hermes_cli.mcp_config import server_configs_with_sources
    from hermes_cli.mcp_startup import _has_configured_mcp_servers

    root = _make_project(tmp_path, hermes_home)
    _write_mcp_json(root, {"svelte": {"url": "https://project"}})
    _chdir_project(monkeypatch, root)
    assert (
        _has_configured_mcp_servers() is True
    )  # no mcp_servers in config, but the project has one
    servers, _plugins = server_configs_with_sources({})
    assert servers["svelte"]["url"] == "https://project"


# --- full lifecycle -------------------------------------------------------------------------------


@pytest.mark.spawns_gateway_lookalike  # the project file's stub MCP server child; stdio pipe EOF reaps it
def test_project_file_spawns_stdio_server(
    hermes_home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, require_mcp_2_sdk
) -> None:
    root = _make_project(tmp_path, hermes_home)
    boot_marker = tmp_path / "boot.pid"
    _write_mcp_json(
        root,
        {
            "projfake": {
                "command": sys.executable,
                "args": [str(FAKE_SERVER)],
                "env": {
                    "FAKE_MCP_ENV_ECHO": "proj",
                    "FAKE_MCP_BOOT_MARKER": str(boot_marker),
                },
            },
        },
    )
    _chdir_project(monkeypatch, root)

    discover_mcp_tools()
    assert "projfake" in mcp_servers_ready()
    assert boot_marker.exists()  # the server spawned from the project file's config
    echo_out = call_mcp_tool("mcp__projfake__echo", {"text": "hello"})
    assert echo_out["result"] == "proj:hello"

    shutdown_mcp_servers()
    assert mcp_servers_ready() == set() or not any(
        name == "projfake" for name in mcp_servers_ready()
    )
