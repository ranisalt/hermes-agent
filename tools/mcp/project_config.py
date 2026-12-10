"""Project-local MCP servers: ``<root>/.hermes/mcp.json`` and ``<root>/.agents/mcp.json``.

Mirrors project-local skills (``agent/skill_utils.py``): the root is the nearest ``.git`` ancestor of
the session cwd, and it loads only when listed in ``skills.trusted_project_dirs`` (``hermes skills
trust``) — a repo's mcp.json is repo content, and an untrusted clone must not spawn servers from it.
``mcp.project_discovery: false`` in config.yaml opts out entirely.

Entry shape matches config.yaml's ``mcp_servers`` (``url`` or ``command`` + ``args``). A stdio entry
without ``cwd`` runs in the project root, so project-relative commands (``bun run <bin> mcp``)
resolve the project's own tooling. On a name collision the project entry WINS over native config and
portable-plugin entries — the session's project is the more specific declaration, so a globally
disabled entry no longer shadows the project's.

Known limit: the root resolves from the cwd at the moment MCP discovery runs — the session cwd where
a host pins one, else the process cwd. A one-shot CLI started in the project sees it at boot; a
long-lived gateway resolves boot discovery against its own launch directory, and ``/reload mcp`` (or
Desktop's MCP repair) re-resolves it inside the session's workspace, where the project root is known.
The per-turn toolset gate knows the project names; the tools only materialize once such a reconcile
registers them.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Checked in this order; ``.hermes`` (the Hermes-native location) wins a same-name clash with
#: ``.agents`` (the cross-agent convention) because it is the more specific declaration.
PROJECT_MCP_FILENAMES: tuple[str, ...] = (".hermes/mcp.json", ".agents/mcp.json")


def _project_discovery_enabled() -> bool:
    """``mcp.project_discovery`` from config.yaml, default True."""
    try:
        from hermes_cli.config import (
            load_config,
        )  # health: allow PLC0415 -- lazy import avoids circular startup import

        mcp_cfg = (load_config() or {}).get("mcp")
        if isinstance(mcp_cfg, dict):
            return bool(mcp_cfg.get("project_discovery", True))
    except Exception:
        pass
    return True


def _entries_from_file(path: Path) -> dict[str, dict]:
    """One mcp.json -> validated ``{name: cfg}`` copies. ``mcpServers`` or ``mcp_servers``; an entry
    must be an object with a ``url`` or ``command``. Never raises; a bad file yields nothing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Project-local MCP file %s unreadable: %s; skipped", path, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning(
            "Project-local MCP file %s: top level is not an object; skipped", path
        )
        return {}
    raw = data.get("mcpServers")
    if raw is None:
        raw = data.get("mcp_servers")
    if not isinstance(raw, dict):
        logger.warning("Project-local MCP file %s: no mcpServers object; skipped", path)
        return {}
    entries: dict[str, dict] = {}
    for name, cfg in raw.items():
        if not isinstance(name, str) or not name:
            logger.warning(
                "Project-local MCP file %s: server entry without a name; skipped", path
            )
            continue
        if not isinstance(cfg, dict):
            logger.warning(
                "Project-local MCP file %s: server '%s' is not an object; skipped",
                path,
                name,
            )
            continue
        if not isinstance(cfg.get("url"), str) and not isinstance(
            cfg.get("command"), str
        ):
            logger.warning(
                "Project-local MCP file %s: server '%s' has neither url nor command; skipped",
                path,
                name,
            )
            continue
        entries[name] = dict(cfg)
    return entries


def load_project_mcp_servers(*, root: Optional[Path] = None) -> dict[str, dict]:
    """The project-local MCP servers of the cwd's project root, or ``{}``.

    *root* overrides discovery (tests). Loads only from a trusted root; never raises.
    """
    try:
        from agent.skill_utils import (
            find_project_root,
            is_project_root_trusted,
        )  # health: allow PLC0415 -- lazy import mirrors the MCP loader style

        if root is None:
            root = find_project_root()
        if root is None or not is_project_root_trusted(root):
            return {}
        if not _project_discovery_enabled():
            return {}
        merged: dict[str, dict] = {}
        for rel in PROJECT_MCP_FILENAMES:
            for name, cfg in _entries_from_file(root / rel).items():
                if isinstance(cfg.get("command"), str) and not cfg.get("cwd"):
                    cfg["cwd"] = str(
                        root
                    )  # project-relative commands resolve the project's own tooling
                merged.setdefault(
                    name, cfg
                )  # .hermes wins a same-name clash with .agents
        if merged:
            logger.debug(
                "Loaded project-local MCP servers %s from %s", sorted(merged), root
            )
        return merged
    except Exception:
        logger.debug("Failed to load project-local MCP servers", exc_info=True)
        return {}
