"""JustERP MCP server (stdio): structured ERP tools for AI agents.

Read tools are safe to call freely. Nothing here writes business data:
writes always go through the FastAPI engine (single write path) once the
generic API lands; until then this server exposes metadata + status.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

from erp_mcp import db
from erp_mcp import metadata as md

mcp = FastMCP("justerp")


def _repo_root() -> Path:
    override = os.environ.get("ERP_REPO_ROOT")
    if override:
        return Path(override)
    return md.discover_repo_root(Path(__file__))


@mcp.tool()
def ping() -> str:
    """Check the server is alive."""
    return "pong"


@mcp.tool()
def list_modules() -> list[str]:
    """List installed ERP module names."""
    return md.list_modules(_repo_root())


@mcp.tool()
def get_module_manifest(module: str) -> dict[str, Any]:
    """Return a module's manifest (module.yaml)."""
    return md.get_module_manifest(_repo_root(), module)


@mcp.tool()
def list_entities(module: str) -> list[str]:
    """List entity names defined by a module."""
    return md.list_entities(_repo_root(), module)


@mcp.tool()
def get_entity_metadata(module: str, entity: str) -> dict[str, Any]:
    """Return an entity's metadata YAML (fields, naming, submittable)."""
    return md.get_entity_metadata(_repo_root(), module, entity)


@mcp.tool()
async def get_install_status(module: str) -> list[str]:
    """Return applied migration filenames for a module (DATABASE_URL env)."""
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        raise ValueError("DATABASE_URL is not set")
    return await db.get_install_status(database_url, module)


@mcp.tool()
async def api_health() -> dict[str, Any]:
    """Probe the FastAPI engine health endpoint (ERP_API_URL env)."""
    base = os.environ.get("ERP_API_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{base}/health")
            return {"reachable": True, "http_status": response.status_code, "body": response.text}
    except httpx.HTTPError as exc:
        return {"reachable": False, "error": str(exc)}


def main() -> None:
    """Run the server over stdio (used by the erp-mcp console script)."""
    mcp.run()


if __name__ == "__main__":
    main()
