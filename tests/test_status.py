# SPDX-License-Identifier: GPL-3.0-or-later
"""What open sessions are doing, filters, undo and the conversation preview."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest
from conftest import ID1, ID2
from test_app import go_to, make_app, run

from claude_launcher import terminal
from claude_launcher.app import elapsed, sparkline
from claude_launcher.sessions import delete_session, last_messages, restore_session

session_states = terminal.session_states  # conftest replaces it


def test_states_are_read_and_unknown_ones_are_just_open(tmp_path, monkeypatch):
    monkeypatch.setattr(terminal, "is_claude", lambda pid: pid < 10)
    stale = {"pid": 99, "sessionId": ID1, "status": "idle", "statusUpdatedAt": 9000}
    (tmp_path / "99.json").write_text(json.dumps(stale), encoding="utf-8")
    for i, (sid, status) in enumerate(((ID1, "busy"), (ID2, "something new"))):
        data = {"pid": i, "sessionId": sid, "status": status, "statusUpdatedAt": 5000, "name": "N"}
        (tmp_path / f"{i}.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "list.json").write_text("[]", encoding="utf-8")
    found = session_states(tmp_path)
    assert found == {ID1: terminal.Live("busy", 5, "N"), ID2: terminal.Live("open", 5, "N")}


def test_a_background_command_counts_as_finished():
    assert terminal.KINDS["shell"] == "idle"


def test_groups_filters_and_jump(ws):
    ws.session(ws.path("alpha"), ID1, title="Alpha work")
    ws.session(ws.path("alpha"), ID2, title="Beta work")
    app, notes = make_app(ws)

    async def script(app, pilot):
        app.running = {ID1: 1, ID2: 2}
        app.live = {ID1: terminal.Live("busy", time.time() - 130), ID2: terminal.Live("waiting", time.time())}
        app.populate()
        await pilot.pause(0.1)
        assert app.numbers == {ID2: 1, ID1: 2}  # the one that waits goes first
        assert "te espera" in str(app.nodes[f"a:s:{ID2}"].label)
        assert "trabajando · 2 min" in str(app.nodes[f"a:s:{ID1}"].label)
        assert "1 te espera" in app.sub_title
        await pilot.press("2")
        await pilot.pause(0.1)
        assert "Alpha work" in notes[-1] and app.current().session.id == ID1

        for query, wanted in ((":espera", {ID2}), (":alpha", {ID1, ID2}), (":alpha beta", {ID2}), (":lista", set())):
            app.query_text = query
            app.populate()
            await pilot.pause(0.05)
            assert {n.data.session.id for n in app.nodes.values() if n.data.session} == wanted, query

    run(app, script)


def test_undo_restores_a_deleted_session(ws, tmp_path):
    ws.session(ws.path("alpha"), ID1, title="Precious")
    app, notes = make_app(ws, trash_dir=tmp_path / "trash")

    async def script(app, pilot):
        await go_to(app, pilot, "session", "Precious")
        file = Path(app.current().session.file)
        before = file.read_bytes()
        app.model.state.fav_sessions.add(ID1)
        await pilot.press("h")
        assert ID1 in app.model.state.hidden_sessions
        await pilot.press("z")
        assert ID1 not in app.model.state.hidden_sessions
        await pilot.pause(0.1)
        await go_to(app, pilot, "session", "Precious")
        await pilot.press("delete")
        await pilot.pause(0.1)
        await pilot.press("y")
        await pilot.pause(0.1)
        assert not file.exists()
        await pilot.press("z")
        await pilot.pause(0.1)
        assert file.read_bytes() == before and ID1 in app.model.state.fav_sessions
        await pilot.press("z")
        assert "nada que deshacer" in notes[-1]

    run(app, script)


def test_delete_and_restore_move_everything_or_nothing(ws, tmp_path, monkeypatch):
    ws.session(ws.path("alpha"), ID1, title="Precious")
    s = ws.model().index.sessions[ID1]
    file = Path(s.file)
    side = file.with_suffix("")
    side.mkdir()
    (side / "sub.jsonl").write_text("x", encoding="utf-8")
    move = shutil.move

    def locked(src, dst):
        if Path(src).is_dir():
            raise PermissionError("in use")
        return move(src, dst)

    monkeypatch.setattr(shutil, "move", locked)
    with pytest.raises(PermissionError):
        delete_session(s, tmp_path / "trash")
    assert file.exists() and side.is_dir()
    monkeypatch.setattr(shutil, "move", move)
    trashed = delete_session(s, tmp_path / "trash")
    assert not file.exists() and not side.exists()
    monkeypatch.setattr(shutil, "move", locked)
    with pytest.raises(PermissionError):
        restore_session(trashed, file)
    assert trashed.exists() and not file.exists()
    monkeypatch.setattr(shutil, "move", move)
    restore_session(trashed, file)
    assert file.exists() and (side / "sub.jsonl").exists()


def test_last_messages(tmp_path):
    entries = [
        {"type": "user", "message": {"content": "one"}},
        {"type": "user", "isMeta": True, "message": {"content": "meta"}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "two"}]}},
        {"type": "user", "message": {"content": "<command>"}},
    ]
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(json.dumps(e, separators=(",", ":")) for e in entries), encoding="utf-8")
    assert last_messages(str(f)) == [("user", "one"), ("assistant", "two")]
    assert last_messages(str(f), count=1) == [("assistant", "two")]


def test_small_helpers():
    assert [elapsed(time.time() - s) for s in (5, 300, 7300, 200000)] == ["ahora", "5 min", "2 h", "2 d"]
    assert elapsed(0) == ""
    assert sparkline([0, 1, 2]) == "▁▅█" and sparkline([0, 0]) == "▁▁"
