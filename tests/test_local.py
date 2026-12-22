# SPDX-License-Identifier: GPL-3.0-or-later
"""Local additions: custom start command, open sessions from ~/.claude/sessions, search in chats."""

from __future__ import annotations

import base64
import json
import os

from conftest import ID1, ID2, ID3
from test_app import make_app, run

from claude_launcher import terminal


def test_custom_command_loads_the_profile(monkeypatch):
    calls = []
    monkeypatch.setattr(terminal.shutil, "which", lambda name: "wt.exe")
    monkeypatch.setattr(terminal.subprocess, "Popen", lambda args, **kw: calls.append(args))
    terminal.open_tab("C:/work", "t", ["--resume", "id"], "", None, "Start-Claude -Account x")
    terminal.open_tab("C:/work", "t", ["--resume", "id"], "")
    custom, plain = calls
    assert "-NoProfile" not in custom and "-NoProfile" in plain
    script = base64.b64decode(custom[-1]).decode("utf-16-le")
    assert script.endswith("Start-Claude -Account x '--resume' 'id'")


def test_registered_sessions_ignores_leftovers(tmp_path, monkeypatch):
    class Process:
        def __init__(self, pid):
            if pid == 2:
                raise terminal.psutil.NoSuchProcess(pid)
            self.pid = pid

        def name(self):
            return "claude.exe" if self.pid == 1 else "notepad.exe"

    monkeypatch.setattr(terminal.psutil, "Process", Process)
    for pid, sid in ((1, ID1), (2, ID2), (3, ID3)):
        (tmp_path / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid}), encoding="utf-8")
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    assert terminal.registered_sessions(tmp_path) == {ID1: 1}


def test_search_inside_chats(ws):
    f = ws.session(ws.path("alpha"), ID1, title="One", prompts=("a", "la conexión falló", "z"))
    ws.session(ws.path("alpha"), ID2, title="Two", prompts=("x",))
    ix = ws.index()
    assert ix.search_chats("CONEXION") == {ID1}
    assert ix.search_chats("sessionId") == set()  # not the transcript's own fields
    f.write_text(f.read_text(encoding="utf-8").replace("conexi", "otra"), encoding="utf-8")
    os.utime(f, (1, 1))
    ix.refresh()
    assert ix.search_chats("conexion") == set()


def test_recent_lists_every_folder_newest_first(ws):
    ws.session(ws.path("alpha"), ID1, title="Old", mtime=1000)
    ws.session(ws.path("group", "beta"), ID2, title="New", mtime=2000)
    app, _ = make_app(ws)
    app.model.state.expanded.clear()  # every folder closed
    app.model.state.expanded.add("g:recent")

    async def script(app, pilot):
        recent = app.nodes["g:recent"]
        assert recent.is_expanded
        assert [n.data.session.title for n in recent.children] == ["New", "Old"]
        assert "beta" in str(recent.children[0].label)
        assert app.stree.cursor_node is recent.children[0]  # details of the latest one, not of the group
        assert ID2 in str(app.query_one("#details").render())
        await pilot.press("up")
        await pilot.pause(0.1)
        assert "Recent" not in str(app.query_one("#details").render())

    run(app, script)


def test_search_box_finds_chat_text(ws):
    ws.session(ws.path("alpha"), ID1, title="One", prompts=("a", "needle here", "z"))
    ws.session(ws.path("alpha"), ID2, title="Two", prompts=("x",))
    app, _ = make_app(ws)

    async def script(app, pilot):
        await pilot.press("slash", *"needle")
        await pilot.pause(1)
        assert [n.data.session.title for n in app.nodes.values() if n.data.kind == "session"] == ["One"]

    run(app, script)
