"""The desk as MCP tools, for agents that cannot wrap their work in one command."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from . import __version__
from .cli import as_dict, ask_by_hand, label
from .desk import Desk
from .needs import Problem, find_pools, parse_needs

LONGEST_WAIT = 50  # seconds, because many clients end a tool call after 60

GUIDE = """Other agents work on this machine at the same time. Before you use something only one can use at a time (a port, a test
database, a simulator, a GPU, a rate-limited API), take a ticket for it here.
- If your work is one shell command, do not use these tools. Run it as: beonhopyo run --need testdb --need port:3000-3010 -- npm test
- Otherwise call take_ticket once with everything you need. If the state is "waiting", call wait_ticket until it is "yours".
- Do not start before the ticket is yours. Use the values in "variables", such as the port you were given.
- Call give_ticket as soon as you are done. Call keep_ticket if you need longer than you said."""


def build(start="."):
    try:
        from mcp.server import MCPServer
    except ImportError as e:
        raise Problem('MCP support is not installed. Run: pip install "beonhopyo[mcp] @ git+https://github.com/hyeonjoong/beonhopyo"') from e
    app = MCPServer("beonhopyo", instructions=GUIDE, version=__version__, log_level="WARNING")

    async def at_desk(work) -> dict[str, Any]:
        """In a thread of its own, so that one agent's waiting does not keep another from giving back."""

        def call():
            try:
                with Desk() as desk:
                    return work(desk)
            except (Problem, sqlite3.Error) as e:
                return {"refused": str(e)}

        return await asyncio.to_thread(call)

    @app.tool()
    async def take_ticket(needs: list[str], agent: str, minutes: float = 15, wait_seconds: float = 45) -> dict[str, Any]:
        """Ask for everything you need in one go. needs: "testdb", "simulator=2", "memory=4GB", "port:3000-3010".
        agent is your own name, different from other agents. minutes is how long you may hold it."""

        def work(desk: Desk):
            if not agent.strip():
                raise Problem("Say who you are in agent.")
            if not 0 < minutes <= 24 * 60:
                raise Problem("minutes must be more than 0 and at most 1440.")
            wanted = parse_needs(needs, {**desk.known_pools(), **find_pools(Path(start).resolve(), desk.folder)})
            t = ask_by_hand(desk, wanted, label(agent), minutes * 60)
            return as_dict(t if t.mine else desk.wait(t.id, max(0, min(wait_seconds, LONGEST_WAIT))))

        return await at_desk(work)

    @app.tool()
    async def wait_ticket(ticket: int, wait_seconds: float = 45) -> dict[str, Any]:
        """Go on waiting. Your place is lost if you do not ask for 5 minutes."""

        def work(desk: Desk):
            desk.by_hand(ticket)
            return as_dict(desk.wait(ticket, max(0, min(wait_seconds, LONGEST_WAIT))))

        return await at_desk(work)

    @app.tool()
    async def give_ticket(ticket: int, agent: str) -> dict[str, Any]:
        """Give your ticket back, or leave the queue."""

        def work(desk: Desk):
            desk.give(ticket, label(agent))
            return {"ticket": ticket, "state": "given back"}

        return await at_desk(work)

    @app.tool()
    async def keep_ticket(ticket: int, minutes: float = 15) -> dict[str, Any]:
        """Hold your ticket for this many minutes from now."""

        def work(desk: Desk):
            if not 0 < minutes <= 24 * 60:
                raise Problem("minutes must be more than 0 and at most 1440.")
            return as_dict(desk.keep(ticket, minutes * 60))

        return await at_desk(work)

    @app.tool()
    async def desk_status() -> dict[str, Any]:
        """Who holds what, and who waits for what."""
        return await at_desk(Desk.status)

    return app
