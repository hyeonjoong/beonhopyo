import asyncio
import json
import time

import pytest

pytest.importorskip("mcp")

from beonhopyo.mcp_server import build  # noqa: E402


def test_two_agents_over_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv("BEONHOPYO_HOME", str(tmp_path / "state"))
    (tmp_path / "beonhopyo.toml").write_text('[pool.sim]\nnames = ["A", "B"]', encoding="utf-8")
    app = build(tmp_path)

    async def call(tool, **args):
        r = await app.call_tool(tool, args)
        return getattr(r, "structured_content", None) or json.loads(r.content[0].text)

    async def story():
        assert {t.name for t in await app.list_tools()} == {"take_ticket", "wait_ticket", "give_ticket", "keep_ticket", "desk_status"}
        a = await call("take_ticket", needs=["sim=2"], agent="a")
        assert (a["ticket"], a["state"]) == (1, "yours") and 840 <= a["seconds_left"] <= 900
        assert a["variables"] == {"BEONHOPYO_TICKET": "1", "BEONHOPYO_SIM": "A,B", "BEONHOPYO_SIM_1": "A", "BEONHOPYO_SIM_2": "B"}
        b = await call("take_ticket", needs=["sim"], agent="b", wait_seconds=0)
        assert b == {"ticket": 2, "state": "waiting", "waiting_for": ["sim is held by #1 (0 of 2 free)"]}
        assert "belongs to a, not to b" in (await call("give_ticket", ticket=1, agent="b"))["refused"]
        start = time.monotonic()
        waiting = asyncio.create_task(call("wait_ticket", ticket=2, wait_seconds=50))
        await asyncio.sleep(0.3)
        assert await call("give_ticket", ticket=1, agent="a") == {"ticket": 1, "state": "given back"}  # not held up by the one waiting
        assert (await waiting)["variables"]["BEONHOPYO_SIM"] == "A"
        assert time.monotonic() - start < 30
        assert (await call("keep_ticket", ticket=2, minutes=30))["seconds_left"] in range(1740, 1801)
        assert "more than 0" in (await call("take_ticket", needs=["sim"], agent="c", minutes=0))["refused"]
        monkeypatch.setenv("BEONHOPYO_TICKET", "2")  # as if this server ran under "beonhopyo run"
        assert "already runs under ticket 2" in (await call("take_ticket", needs=["sim"], agent="d"))["refused"]
        s = await call("desk_status")
        assert [(t["ticket"], t["who"], t["got"]) for t in s["tickets"]] == [(2, "b", {"BEONHOPYO_SIM": "A"})]

    asyncio.run(story())
