# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive the interface headless with Textual's pilot (dry run: nothing is launched)."""

from __future__ import annotations

import asyncio
import os

from conftest import ID1, ID2

from claude_launcher.app import InputScreen, Launcher
from claude_launcher.sessions import norm


def run(app: Launcher, script):
    async def go():
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(0.2)
            await script(app, pilot)

    asyncio.run(go())


def make_app(ws, **kw):
    model = ws.model()
    model.state.expanded |= {"r:" + norm(str(ws.root)), "r:" + norm(ws.path("alpha")), "r:" + norm(ws.path("group"))}
    app = Launcher(model, dry_run=True, **kw)
    notes: list[str] = []
    original = app.notify
    app.notify = lambda message, **k: (notes.append(str(message)), original(message, **k))
    return app, notes


async def go_to(app, pilot, kind, contains=""):
    """Walk down from the top of the tree to the first matching node."""
    app.stree.cursor_line = 0
    await pilot.pause(0.05)
    for _ in range(50):
        node = app.stree.cursor_node
        if node and node.data and node.data.kind == kind and contains in str(node.label):
            return
        await pilot.press("down")
    raise AssertionError(f"no {kind} node containing {contains!r}")


def test_open_session_and_details(ws):
    ws.session(ws.path("alpha"), ID1, title="Alpha work", prompts=("first prompt",))
    app, notes = make_app(ws)

    async def script(app, pilot):
        await go_to(app, pilot, "session", "Alpha work")
        details = str(app.query_one("#details").render())
        assert "first prompt" in details and ID1 in details
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert notes[-1].startswith("[dry run]") and f"'--resume' '{ID1}'" in notes[-1]

    run(app, script)


def test_running_session_is_not_opened_twice(ws):
    ws.session(ws.path("alpha"), ID1, title="Busy")
    app, notes = make_app(ws)

    async def script(app, pilot):
        app.running = {ID1: 123}
        app.populate()
        await pilot.pause(0.1)
        await go_to(app, pilot, "session", "Busy")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert "already open" in notes[-1]

    run(app, script)


def test_new_session_with_a_name(ws):
    ws.session(ws.path("alpha"), ID1, title="Existing")
    app, notes = make_app(ws)

    async def script(app, pilot):
        await go_to(app, pilot, "new")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert isinstance(app.screen, InputScreen)
        await pilot.press("x", "y", "enter")
        await pilot.pause(0.1)
        assert "'--session-id'" in notes[-1] and "'-n' 'xy'" in notes[-1]

    run(app, script)


def test_favourite_and_hide(ws):
    ws.session(ws.path("alpha"), ID1, title="Star me")
    ws.session(ws.path("alpha"), ID2, title="Hide me")
    app, _ = make_app(ws)

    async def script(app, pilot):
        await go_to(app, pilot, "session", "Star me")
        await pilot.press("f")
        await pilot.pause(0.1)
        assert ID1 in app.model.state.fav_sessions
        assert any(n.data.kind == "session" for k, n in app.nodes.items() if k.startswith("f:"))
        await pilot.press("f")  # the cursor follows the session back to the main tree
        await pilot.pause(0.1)
        assert ID1 not in app.model.state.fav_sessions
        await go_to(app, pilot, "session", "Hide me")
        await pilot.press("h")
        await pilot.pause(0.1)
        assert not any(k.endswith(ID2) for k in app.nodes)

    run(app, script)


def test_search_filters_the_tree(ws):
    ws.session(ws.path("alpha"), ID1, title="Waveguide")
    ws.session(ws.path("alpha"), ID2, title="Unrelated")
    app, _ = make_app(ws)

    async def script(app, pilot):
        await pilot.press("slash", "w", "a", "v", "e")
        await pilot.pause(0.2)
        titles = [n.data.session.title for n in app.nodes.values() if n.data.kind == "session"]
        assert titles == ["Waveguide"]
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert len({n.data.session.id for n in app.nodes.values() if n.data.kind == "session"}) == 2

    run(app, script)


def test_move_a_session_from_a_missing_folder(ws):
    ws.session(ws.path("beta"), ID1, title="Orphan")  # repos/beta is gone; repos/group/beta exists
    app, notes = make_app(ws)
    app.model.state.expanded |= {"g:missing", "m:" + norm(ws.path("beta"))}

    async def script(app, pilot):
        await go_to(app, pilot, "session", "Orphan")
        await pilot.press("m")
        await pilot.pause(0.1)
        dialog = app.screen
        assert isinstance(dialog, InputScreen)
        assert dialog.value == ws.path("group", "beta")  # suggested by name
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert "Moved 'Orphan'" in notes[-1]
        assert app.model.index.sessions[ID1].folder == ws.path("group", "beta")

    run(app, script)


def test_expanding_a_folder_shows_every_subfolder(ws):
    (ws.root / "group" / "gamma" / "deep").mkdir()
    app, notes = make_app(ws)

    async def script(app, pilot):
        gamma = "r:" + norm(ws.path("group", "gamma"))
        assert gamma in app.nodes  # a plain folder, listed because "group" is expanded
        assert "r:" + norm(ws.path("group", "gamma", "deep")) not in app.nodes  # gamma is collapsed
        await go_to(app, pilot, "folder", "gamma")
        await pilot.press("right")
        await pilot.pause(0.2)
        deep = "r:" + norm(ws.path("group", "gamma", "deep"))
        assert deep in app.nodes
        assert app.stree.cursor_node.data.key == gamma  # the cursor stays put
        app.stree.move_cursor(app.nodes[gamma + "|new"])  # a plain folder offers a new session too
        await pilot.pause(0.1)
        await pilot.press("enter", "enter")
        await pilot.pause(0.1)
        assert notes[-1].startswith("[dry run] cd " + ws.path("group", "gamma") + "\n")

    run(app, script)


def test_rename_and_delete_a_session(ws):
    ws.session(ws.path("alpha"), ID1, title="Before")
    ws.session(ws.path("alpha"), ID2, title="Doomed")
    app, _ = make_app(ws, trash_dir=ws.tmp / "trash")

    async def script(app, pilot):
        await go_to(app, pilot, "session", "Before")
        await pilot.press("e")
        await pilot.pause(0.1)
        assert isinstance(app.screen, InputScreen) and app.screen.value == "Before"
        app.screen.query_one("Input").value = "After"
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.model.index.sessions[ID1].title == "After"
        await go_to(app, pilot, "session", "Doomed")
        await pilot.press("delete", "enter")
        await pilot.pause(0.2)
        assert ID2 not in app.model.index.sessions
        assert not any(k.endswith(ID2) for k in app.nodes)
        assert any((ws.tmp / "trash").rglob(f"{ID2}.jsonl"))

    run(app, script)


def test_create_a_folder(ws):
    app, notes = make_app(ws)

    async def script(app, pilot):
        await go_to(app, pilot, "folder", "group")
        await pilot.press("a")
        await pilot.pause(0.1)
        await pilot.press(*"new", "backslash", *"sub", "enter")
        await pilot.pause(0.3)
        path = ws.path("group", "new", "sub")
        assert os.path.isdir(path)
        assert app.stree.cursor_node.data.key == "r:" + norm(path)  # selected, ready for n
        assert "r:" + norm(path) + "|new" in app.nodes
        await pilot.press("a")
        await pilot.pause(0.1)
        await pilot.press("full_stop", "full_stop", "enter")
        await pilot.pause(0.1)
        assert "Not a valid folder name" in notes[-1]

    run(app, script)
