# SPDX-License-Identifier: GPL-3.0-or-later
"""The Textual interface."""

from __future__ import annotations

import os
import re
import subprocess
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, Label, Static, Tree
from textual.widgets.tree import TreeNode
from textual.worker import get_current_worker

from claude_launcher import __version__, terminal, update
from claude_launcher.config import Config, data_dir
from claude_launcher.dialogs import ConfirmScreen, InputScreen, UpdateScreen
from claude_launcher.model import Folder, Model, View, age, clip
from claude_launcher.sessions import (
    Session,
    SessionIndex,
    delete_session,
    last_messages,
    move_session,
    norm,
    rename_session,
    restore_session,
)
from claude_launcher.settings import SettingsScreen

# kind of terminal.Live: symbol, colour, text, name of its group
STATES = {
    "waiting": ("◆", "bold #f9e2af", "te espera", "TE ESPERAN"),
    "busy": ("●", "#89b4fa", "trabajando", "TRABAJANDO"),
    "idle": ("✓", "#a6e3a1", "terminó", "TERMINADAS"),
    "open": ("○", "dim", "abierta", "ABIERTAS"),
}
FILTERS = {  # typed in the search box as :word
    "espera": "waiting",
    "trabajando": "busy",
    "lista": "idle",
    "terminada": "idle",
}


def elapsed(since: float) -> str:
    minutes = int(max(0, time.time() - since) // 60)
    if not since:
        return ""
    if minutes < 1:
        return "ahora"
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h" if minutes < 1440 else f"{minutes // 1440} d"


def sparkline(counts: list[int]) -> str:
    top = max(counts, default=0) or 1
    return "".join("▁▂▃▄▅▆▇█"[round(7 * c / top)] for c in counts)


def git_changes(folder: str) -> list[str] | None:
    """Changed files as git status prints them; None if it isn't a repository."""
    try:
        out = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", folder, "status", "--porcelain"],
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},  # never get in the way of a git command in a tab
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.splitlines() if out.returncode == 0 else None


@dataclass
class NodeData:
    kind: str  # group | folder | new | session
    key: str
    folder: Folder | None = None
    session: Session | None = None


class SessionTree(Tree[NodeData]):
    BINDINGS = [
        Binding("enter", "app.activate", "Open", show=True),
        Binding("right", "expand_or_down", "Expand", show=False),
        Binding("left", "collapse_or_parent", "Collapse", show=False),
    ]

    def action_expand_or_down(self) -> None:
        node = self.cursor_node
        if node and node.children and not node.is_expanded:
            node.expand()
        else:
            self.action_cursor_down()

    def action_collapse_or_parent(self) -> None:
        node = self.cursor_node
        if node and node.children and node.is_expanded:
            node.collapse()
        else:
            self.action_cursor_parent()


class NewSessionScreen(InputScreen):
    """Asks for a name; Tab switches between accounts (read .account afterwards)."""

    BINDINGS = [Binding("tab", "next_account", "Account", priority=True)]

    def __init__(self, message: Text | str, accounts: list[str], account: str) -> None:
        super().__init__(message, "Session name (optional)", hint="Enter: start   Tab: switch account   Esc: cancel")
        self.accounts, self.account = accounts, account

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.message)
            yield Label(self.account_text(), id="account")
            yield Input(placeholder=self.placeholder)
            yield Label(self.hint, classes="hint")

    def account_text(self) -> Text:
        t = Text("account: ", "dim")
        for a in self.accounts:
            t.append(f" {a} ", "bold reverse" if a == self.account else "dim")
        return t

    def action_next_account(self) -> None:
        self.account = self.accounts[(self.accounts.index(self.account) + 1) % len(self.accounts)]
        self.query_one("#account", Label).update(self.account_text())


class Launcher(App[str]):
    TITLE = "Claude launcher"
    CSS = """
    #search { margin: 0 1; }
    #main { height: 1fr; }
    SessionTree { width: 3fr; border: round $primary; }
    #side { width: 2fr; }
    #details-box { height: 1fr; border: round $secondary; padding: 0 1; }
    SessionTree:focus { border: round $accent; }
    #activity { height: 1; padding: 0 2; color: $text-muted; }
    #main.zoom SessionTree { width: 1fr; }
    #main.zoom #side { width: 3fr; }
    ModalScreen { align: center middle; }
    .dialog { width: 80; height: auto; border: thick $primary; background: $surface; padding: 1 2; }
    .dialog Input { margin: 1 0; }
    .hint { color: $text-muted; }
    """
    BINDINGS = [
        Binding("n", "new_session", "Nueva"),
        Binding("slash", "search", "Buscar"),
        Binding("plus", "zoom", "Ampliar"),
        Binding("z", "undo", "Deshacer"),
        Binding("question_mark", "help", "Ayuda"),
        Binding("s", "settings", "Settings", show=False),
        Binding("f", "favourite", "Favourite", show=False),
        Binding("h", "hide", "Hide", show=False),
        Binding("m", "move", "Move", show=False),
        Binding("e", "rename", "Rename", show=False),
        Binding("F2", "rename", "Rename", show=False),
        Binding("delete", "delete", "Delete", show=False),
        Binding("a", "add_folder", "New folder", show=False),
        Binding("full_stop", "toggle_hidden", "Show hidden", show=False),
        Binding("o", "open_favourites", "Open favourites", show=False),
        Binding("r", "rescan", "Rescan", show=False),
        Binding("q", "quit", "Quit", show=False),
        *(Binding(str(i), f"jump({i})", f"Ir a la sesión {i}", show=False) for i in range(1, 10)),
    ]

    def __init__(
        self,
        model: Model,
        dry_run: bool = False,
        startup_msg: str | None = None,
        trash_dir: Path | None = None,
        config_file: Path | None = None,
    ) -> None:
        super().__init__()
        self.model = model
        self.config_file = config_file or data_dir() / "config.toml"
        self._new_cfg: Config | None = None  # saved in the settings panel, being applied
        self.trash_dir = trash_dir or data_dir() / "trash"
        self.dry_run = dry_run
        self.startup_msg = startup_msg
        self.running: dict[str, int] = {}
        self.live: dict[str, terminal.Live] = {}  # what each open session is doing
        self.numbers: dict[str, int] = {}  # open session -> key that jumps to its tab
        self.previews: dict[str, tuple[tuple, Text]] = {}  # session -> (transcript version, conversation and changes)
        self.undo: list[tuple[str, Callable[[], None]]] = []
        model.state.expanded.add("g:recent")  # open at every start: nothing stays out of sight in a folder
        model.state.expanded.update(f"g:{kind}" for kind in STATES)
        self.query_text = ""
        self.show_hidden = False
        self.nodes: dict[str, TreeNode[NodeData]] = {}
        self._listed: set[str] = set()
        self._last_click: tuple[object, float] | None = None
        self._populating = False
        self._updating = False

    # Layout ------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Header()
        hint = "/  buscar nombres, chats, ramas, carpetas   :espera  :trabajando  :lista  :hoy  :carpeta"
        yield Input(placeholder=hint, id="search")
        with Horizontal(id="main"):
            tree = SessionTree("sessions", id="tree")
            tree.show_root = False
            tree.guide_depth = 3
            yield tree
            with Vertical(id="side"):
                with VerticalScroll(id="details-box"):
                    yield Static(id="details")
                yield Static(id="activity")
        yield Footer()

    def on_mount(self) -> None:
        self.theme = "catppuccin-mocha"
        self.stree = self.query_one(SessionTree)
        recent = self.model.build().recent
        self.populate(f"n:s:{recent[0].id}" if recent else None)  # start on the latest session
        self.stree.focus()
        self.refresh_running()
        self.set_interval(4, self.refresh_running)
        self.set_interval(20, self.refresh_index)
        if self.startup_msg:
            self.notify(self.startup_msg, markup=False, timeout=10)
        if not terminal.in_windows_terminal():
            self.notify(
                "Not running inside Windows Terminal: tabs open in a window named 'claude'.",
                severity="warning",
                markup=False,
            )

        if (
            update.can_install()
            and self.model.cfg.check_updates
            and not self.dry_run
            and abs(time.time() - self.model.state.update_checked) > update.CHECK_EVERY
        ):
            self.check_updates()

    def update_subtitle(self) -> None:
        n = sum(1 for s in self.model.index.sessions.values() if s.has_prompt)
        known = set(self.model.index.sessions) | set(self.model.pending)
        kinds = [self.kind(sid) for sid in set(self.running) & known]
        bits = [f"{STATES[k][0]} {kinds.count(k)} {STATES[k][2]}" for k in STATES if k in kinds]
        bits.append(f"{n} sesiones")
        if self.show_hidden:
            bits.append("showing hidden")
        if self.dry_run:
            bits.append("DRY RUN")
        self.sub_title = " · ".join(bits)

    # Tree --------------------------------------------------------------------
    def kind(self, sid: str) -> str:
        return self.live[sid].kind if sid in self.live else "open"

    def live_label(self, s: Session) -> Text:
        """An open session in the groups at the top: key, state, how long, folder."""
        symbol, style, words, _ = STATES[self.kind(s.id)]
        number = self.numbers.get(s.id)
        t = Text()
        t.append(f"{number} " if number else "  ", "bold")
        t.append(f"{symbol} ", style)
        t.append(clip(s.title, 45))
        since = elapsed(self.live[s.id].since) if s.id in self.live else ""
        t.append(f"  {words}" + (f" · {since}" if since else ""), style)
        t.append(f"  {os.path.basename(s.folder)}", "dim")
        return t

    def live_sessions(self) -> dict[str, list[Session]]:
        """Open sessions by kind, the one longest in its state first."""
        groups: dict[str, list[Session]] = {kind: [] for kind in STATES}
        for sid in self.running:
            s = self.model.index.sessions.get(sid) or self.model.pending.get(sid)
            if s:
                groups[self.kind(sid)].append(s)
        for lst in groups.values():
            lst.sort(key=lambda s: (self.live[s.id].since if s.id in self.live else 0, s.id))
        return groups

    def split_query(self) -> tuple[str, list[Callable[[Session], bool]]]:
        """The text to search, and a check for each :filter."""
        words, checks = [], []
        for w in self.query_text.split():
            if not w.startswith(":"):
                words.append(w)
            elif w[1:].lower() in FILTERS:
                wanted = FILTERS[w[1:].lower()]
                checks.append(lambda s, wanted=wanted: s.id in self.running and self.kind(s.id) == wanted)
            elif w.lower() == ":hoy":
                checks.append(lambda s: s.when.date() == datetime.now().date())
            elif w[1:]:
                name = w[1:].lower()
                checks.append(lambda s, name=name: name in os.path.basename(s.folder).lower())
        return " ".join(words), checks

    def session_label(self, s: Session, show_folder: bool = False) -> Text:
        t = Text()
        pending = bool(s.extra.get("pending"))
        if pending:
            t.append("◌ ", "yellow")
        elif s.id in self.running:
            symbol, color, *_ = STATES[self.kind(s.id)]
            t.append(f"{symbol} ", color)
        else:
            t.append("  ")
        if s.id in self.model.state.fav_sessions:
            t.append("★ ", "yellow")
        hidden = not pending and (s.id in self.model.state.hidden_sessions or not s.has_prompt)
        t.append(clip(s.title, 55), "dim italic" if hidden else "")
        if show_folder:
            t.append(f"  {os.path.basename(s.folder)}", "#94e2d5")
        t.append(f"  {age(s.mtime)}", "dim")
        if s.remote:
            t.append("  rc", "cyan")
        if s.worktree:
            t.append("  wt", "magenta")
        if s.account != self.model.cfg.default_account:
            t.append(f"  {s.account}", "blue")
        if hidden:
            t.append("  hidden" if s.has_prompt else "  empty", "dim")
        return t

    def folder_label(self, f: Folder) -> Text:
        t = Text()
        if norm(f.path) in self.model.state.fav_folders:
            t.append("★ ", "yellow")
        total = f.total()
        style = "bold" if f.is_repo else ""
        if f.hidden or not f.exists:
            style += " dim italic"
        elif not total and not f.is_repo:
            style += " dim"  # a plain folder without sessions
        t.append(f.name, style.strip())
        if total:
            t.append(f"  {total}", "dim")
        if f.hidden:
            t.append("  hidden", "dim")
        if any(s.id in self.running for s in f.sessions):
            t.append("  ●", "green")
        return t

    def populate(self, select: str | None = None) -> None:
        tree = self.stree
        keep = select or (tree.cursor_node.data.key if tree.cursor_node and tree.cursor_node.data else None)
        keep_line = tree.cursor_line
        text, checks = self.split_query()
        view = self.model.build(text, self.show_hidden)
        filtering = bool(self.query_text.strip())
        live = self.live_sessions()
        ordered = [s.id for lst in live.values() for s in lst]
        self.numbers = {sid: i for i, sid in enumerate(ordered[:9], 1)}
        expanded = self.model.state.expanded
        self.nodes = {}
        self._listed = set()  # folder keys whose subfolders are shown
        self._populating = True
        tree.clear()

        def exp(key: str) -> bool:
            return filtering or key in expanded

        def add_session(parent: TreeNode, s: Session, prefix: str, show_folder: bool = False) -> None:
            key = f"{prefix}s:{s.id}"
            data = NodeData("session", key, session=s)
            self.nodes[key] = parent.add_leaf(self.session_label(s, show_folder), data)

        def add_folder(parent: TreeNode, f: Folder, prefix: str) -> None:
            key = prefix + norm(f.path)
            node = parent.add(self.folder_label(f), NodeData("folder", key, folder=f), expand=exp(key))
            self.nodes[key] = node
            if f.exists:
                nkey = key + "|new"
                self.nodes[nkey] = node.add_leaf(Text("+ New session", "green"), NodeData("new", nkey, folder=f))
            for s in f.sessions:
                add_session(node, s, prefix)
            children = f.sorted_children()
            if f.exists and not filtering and key in expanded:
                # Every subfolder, not only those with sessions or a repo: new sessions can start anywhere
                self._listed.add(key)
                known = {norm(c.path) for c in children}
                children += [c for c in self.model.subfolders(f.path, self.show_hidden) if norm(c.path) not in known]
                children.sort(key=lambda c: c.name.lower())
            for c in children:
                add_folder(node, c, prefix)

        def add_group(label: str, key: str) -> TreeNode:
            node = tree.root.add(Text(label, "bold"), NodeData("group", key), expand=exp(key))
            self.nodes[key] = node
            return node

        if not filtering:
            for kind, lst in live.items():
                if lst:
                    g = add_group(STATES[kind][3], f"g:{kind}")
                    for s in lst:
                        key = f"a:s:{s.id}"
                        self.nodes[key] = g.add_leaf(self.live_label(s), NodeData("session", key, session=s))
        if checks:  # a plain list: with filters, the folders only get in the way
            hits = [s for s in view.recent if all(check(s) for check in checks)]
            g = add_group(f"RESULTADOS  {len(hits)}", "g:results")
            for s in hits:
                add_session(g, s, "n:", show_folder=True)
            view = View([], [], [], [], [])
        if view.recent and not filtering:  # a search already opens every folder
            g = add_group("RECIENTES", "g:recent")
            for s in view.recent:
                add_session(g, s, "n:", show_folder=True)
        if view.fav_folders or view.fav_sessions:
            g = add_group("★ Favourites", "g:fav")
            for s in view.fav_sessions:
                add_session(g, s, "f:", show_folder=True)
            for f in view.fav_folders:
                add_folder(g, f, "f:")
        for r in view.roots:
            add_folder(tree.root, r, "r:")
        for label, key, prefix, group in (
            ("Other locations", "g:other", "o:", view.other),
            ("Folders that no longer exist", "g:missing", "m:", view.missing),
        ):
            if group:
                g = add_group(label, key)
                for f in group:
                    add_folder(g, f, prefix)
        self._populating = False

        target = self.nodes.get(keep) if keep else None
        if target is None and keep and keep[1:2] == ":":
            # The item left its group (e.g. un-favourited or moved): follow it
            for p in ("r:", "o:", "m:", "f:", "n:"):
                target = self.nodes.get(p + keep[2:])
                if target is not None:
                    break
        if target is not None:
            parent = target.parent
            while parent is not None and not parent.is_root:
                if not parent.is_expanded:
                    parent.expand()
                parent = parent.parent

        def restore() -> None:
            if target is not None:
                tree.move_cursor(target)
            else:
                tree.cursor_line = min(max(keep_line, 0), max(tree.last_line, 0))
            self.show_details(tree.cursor_node)

        self.call_after_refresh(restore)
        self.update_subtitle()
        today = datetime.now().date()
        days = Counter((today - s.when.date()).days for s in self.model.index.sessions.values() if s.has_prompt)
        counts = [days[d] for d in range(13, -1, -1)]
        first = (today - timedelta(days=13)).strftime("%d/%m")
        self.query_one("#activity", Static).update(f"Último uso  {first} {sparkline(counts)} hoy  ({counts[-1]})")

    @on(Tree.NodeExpanded)
    def node_expanded(self, event: Tree.NodeExpanded) -> None:
        data = event.node.data
        if not self._populating and not self.query_text.strip() and data:
            self.model.state.expanded.add(data.key)
            self.model.state.save()
            if data.kind == "folder" and data.folder and data.folder.exists and data.key not in self._listed:
                self.call_after_refresh(self.populate)  # list its subfolders

    @on(Tree.NodeCollapsed)
    def node_collapsed(self, event: Tree.NodeCollapsed) -> None:
        if not self._populating and not self.query_text.strip() and event.node.data:
            self.model.state.expanded.discard(event.node.data.key)
            self.model.state.save()

    @on(Tree.NodeHighlighted)
    def node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        self.show_details(event.node)

    @on(Tree.NodeSelected)
    def node_clicked(self, event: Tree.NodeSelected) -> None:
        # Only clicks get here (Enter is bound to activate): a double click opens
        now = time.monotonic()
        last, self._last_click = self._last_click, (event.node, now)
        data = event.node.data
        if last and last[0] is event.node and now - last[1] < 0.5 and data and data.kind in ("session", "new"):
            self._last_click = None
            self.activate(event.node)

    # Details -----------------------------------------------------------------
    def show_details(self, node: TreeNode[NodeData] | None) -> None:
        box = self.query_one("#details", Static)
        data = node.data if node else None
        if not data:
            box.update("")
            return
        t = Text()

        def row(k: str, v: str, style: str = "") -> None:
            t.append(f"{k:<14}", "dim")
            t.append(f"{v}\n", style)

        if data.kind == "session" and data.session:
            s = data.session
            t.append(s.title + "\n\n", "bold")
            if s.extra.get("pending"):
                row("Status", "starting (no transcript yet)", "yellow")
            elif s.id in self.running:
                symbol, style, words, _ = STATES[self.kind(s.id)]
                since = elapsed(self.live[s.id].since) if s.id in self.live else ""
                row("Status", f"{symbol} {words}" + (f" · {since}" if since else ""), style)
            else:
                row("Status", "not running")
            if s.account:
                row("Account", s.account)
            row("Last activity", s.when.strftime("%Y-%m-%d %H:%M"))
            row("Folder", s.folder, "" if os.path.isdir(s.folder) else "red")
            if s.worktree:
                row("Worktree", s.worktree, "" if os.path.isdir(s.worktree) else "red")
            if s.branch:
                row("Branch", s.branch)
            row("Remote ctrl", "used" if s.remote else "no")
            if s.size:
                row("Size", f"{s.size / 1e6:.1f} MB")
            row("Session ID", s.id)
            if s.custom_title and s.ai_title and s.ai_title != s.custom_title:
                row("Auto title", s.ai_title)
            if s.id in self.model.state.fav_sessions:
                row("Favourite", "yes", "yellow")
            if s.file:
                version = (s.mtime, s.size, s.folder, int(time.time() // 30))  # git changes on its own
                cached = self.previews.get(s.id)
                if cached:
                    t.append_text(cached[1])
                if not cached or cached[0] != version:
                    self.load_preview(s, version)
            if s.first_prompt:
                t.append("\nFirst prompt\n", "bold")
                t.append(s.first_prompt + "\n")
            if s.last_prompt and s.last_prompt != s.first_prompt:
                t.append("\nLast prompt\n", "bold")
                t.append(s.last_prompt + "\n")
            if not s.extra.get("pending"):
                if os.path.isdir(s.folder):
                    workdir, args = self.model.resume_args(s)
                    t.append("\nEnter runs\n", "bold")
                    t.append(
                        f"cd {workdir}\n"
                        + terminal.claude_command(
                            args, self.model.cfg.config_dir(s.account), self.model.cfg.claude_command
                        )
                        + "\n",
                        "dim",
                    )
                else:
                    t.append("\nThe folder is gone: press m to move the session to its new place.\n", "yellow")
        elif data.kind in ("folder", "new") and data.folder:
            f = data.folder
            t.append(f.name + "\n\n", "bold")
            row("Path", f.path, "" if f.exists else "red")
            row("Git repo", "yes" if f.is_repo else "no")
            row("Sessions", f"{len(f.sessions)} here, {f.total()} including subfolders")
            if f.sessions:
                row("Last activity", age(f.sessions[0].mtime))
            if self.model.cfg.accounts:
                row("New sessions", f"account {self.model.cfg.folder_account(f.path)}")
            extra = self.model.cfg.folder_args(f.path)
            if extra:
                row("Extra args", " ".join(extra))
            if norm(f.path) in self.model.state.fav_folders:
                row("Favourite", "yes", "yellow")
            if f.exists:
                t.append("\nn starts a new session here, a creates a subfolder", "dim")
        else:
            t.append("Select a session to see its details.", "dim")  # a group: its name is already in the tree
        box.update(t)

    @work(thread=True, exclusive=True, group="preview")
    def load_preview(self, s: Session, version: tuple) -> None:
        """The end of the conversation and the changed files, read out of the way of the keyboard."""
        worker = get_current_worker()
        time.sleep(0.15)  # moving through the list: only the session it stops at
        if worker.is_cancelled:
            return
        t = Text()
        try:
            messages = last_messages(s.file)
        except OSError:
            messages = []
        if messages:
            t.append("\nConversación\n", "bold")
        for role, text in messages:
            t.append("Tú  " if role == "user" else "Claude  ", "bold #89b4fa" if role == "user" else "bold #cba6f7")
            t.append(text + "\n\n")
        changes = git_changes(s.worktree or s.folder)
        if changes is not None:
            t.append(f"Cambios en git: {len(changes) or 'ninguno'}\n", "bold")
            for line in changes[:10]:
                t.append(f"  {line}\n", "#f9e2af")
            if len(changes) > 10:
                t.append(f"  … y {len(changes) - 10} más\n", "dim")

        def apply() -> None:
            self.previews[s.id] = (version, t)
            data = self.current()
            if data and data.session and data.session.id == s.id:
                self.show_details(self.stree.cursor_node)

        if not worker.is_cancelled:
            self.call_from_thread(apply)

    # Actions -----------------------------------------------------------------
    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        for title, help_, action in (
            ("Nueva sesión", "En la carpeta seleccionada (n)", self.action_new_session),
            ("Renombrar sesión", "Cambia su nombre (e)", self.action_rename),
            ("Mover sesión", "A otra carpeta (m)", self.action_move),
            ("Borrar sesión", "Va a la papelera (Supr)", self.action_delete),
            ("Favorito", "Añade o quita de favoritos (f)", self.action_favourite),
            ("Ocultar", "Oculta o muestra lo seleccionado (h)", self.action_hide),
            ("Mostrar ocultas", "También las sesiones ocultas (.)", self.action_toggle_hidden),
            ("Deshacer", "El último borrado u ocultado (z)", self.action_undo),
            ("Nueva carpeta", "Dentro de la seleccionada (a)", self.action_add_folder),
            ("Abrir favoritos", "Cada uno en una pestaña (o)", self.action_open_favourites),
            ("Ampliar detalles", "Más espacio para la conversación (+)", self.action_zoom),
            ("Volver a buscar carpetas", "Carpetas y sesiones nuevas (r)", self.action_rescan),
            ("Ajustes", "Carpetas, cuentas y opciones (s)", self.action_settings),
        ):
            yield SystemCommand(title, help_, action)

    def action_zoom(self) -> None:
        self.query_one("#main").toggle_class("zoom")

    def action_help(self) -> None:
        if self.screen.query("HelpPanel"):
            self.action_hide_help_panel()
        else:
            self.action_show_help_panel()

    def action_undo(self) -> None:
        if not self.undo:
            self.notify("No hay nada que deshacer.")
            return
        what, back = self.undo[-1]
        try:
            back()
        except OSError as e:
            self.notify(f"No se pudo deshacer: {e}", severity="error", markup=False)
            return
        self.undo.pop()
        self.model.state.save()
        self.model.index.refresh()
        self.populate()
        self.notify(f"Deshecho: {what}", markup=False)

    def action_jump(self, number: int) -> None:
        for sid, n in self.numbers.items():
            s = self.model.index.sessions.get(sid) or self.model.pending.get(sid)
            if n == number and s:
                node = self.nodes.get(f"a:s:{sid}")
                if node:
                    self.stree.move_cursor(node)
                self.go_to_tab(s)

    def go_to_tab(self, s: Session) -> None:
        if self.dry_run:
            self.notify(f"'{s.title}' is already open in a tab.", severity="warning", markup=False)
        else:
            self.focus_worker(s)

    @work(thread=True, exclusive=True, group="focus")
    def focus_worker(self, s: Session) -> None:
        live = self.live.get(s.id)  # once: the other thread may replace it
        name = live.name if live else ""
        if not terminal.focus_tab([name, s.title, clip(s.title, 30)]):
            message = f"'{s.title}' ya está abierta, pero no encontré una única pestaña con ese nombre."
            self.call_from_thread(self.notify, message, severity="warning", markup=False)

    def current(self) -> NodeData | None:
        node = self.stree.cursor_node
        return node.data if node else None

    def action_activate(self) -> None:
        if self.stree.cursor_node:
            self.activate(self.stree.cursor_node)

    def activate(self, node: TreeNode[NodeData]) -> None:
        data = node.data
        if not data:
            return
        if data.kind == "session" and data.session:
            self.open_session(data.session)
        elif data.kind == "new" and data.folder:
            self.new_session(data.folder)
        else:
            node.toggle()

    def launch(self, workdir: str, title: str, args: list[str], account: str) -> bool:
        """Open a tab. Returns True if it was really opened."""
        if self.model.cfg.accounts and account not in self.model.cfg.accounts:
            self.notify("The accounts have changed: try again.", severity="warning")
            return False
        config_dir = self.model.cfg.config_dir(account)
        if self.dry_run:
            self.notify(
                f"[dry run] cd {workdir}\n{terminal.claude_command(args, config_dir, self.model.cfg.claude_command)}",
                markup=False,
                timeout=15,
            )
            return False
        terminal.open_tab(workdir, title, args, self.model.cfg.window, config_dir, self.model.cfg.claude_command)
        self.notify(f"Opened {title}", markup=False)
        self.set_timer(3, self.refresh_running)
        return True

    def is_open(self, s: Session) -> bool:
        return bool(s.extra.get("pending")) or s.id in self.running

    def open_session(self, s: Session) -> bool:
        if self.is_open(s):
            self.go_to_tab(s)
            return False
        workdir, args = self.model.resume_args(s)
        if not os.path.isdir(workdir):
            self.notify(
                f"The folder no longer exists:\n{workdir}\nPress m to move the session.",
                severity="error",
                markup=False,
            )
            return False
        self.launch(workdir, clip(s.title, 30), args, s.account)
        return True

    def new_session(self, folder: Folder) -> None:
        if not folder.exists:
            self.notify("That folder no longer exists.", severity="error")
            return
        accounts = list(self.model.cfg.accounts)
        account = self.model.cfg.folder_account(folder.path)
        message = Text.assemble(("New session in\n", "bold"), folder.path)
        if len(accounts) > 1:
            screen = NewSessionScreen(message, accounts, account)
        else:
            screen = InputScreen(message, "Session name (optional)", hint="Enter: start   Esc: cancel")

        def start(name: str | None) -> None:
            if name is None:
                return
            chosen = screen.account if isinstance(screen, NewSessionScreen) else account
            sid = str(uuid.uuid4())
            args = self.model.new_args(folder.path, name, sid, chosen)
            if self.launch(folder.path, clip(name or folder.name, 30), args, chosen):
                self.model.pending[sid] = Session(
                    id=sid,
                    file="",
                    size=0,
                    mtime=time.time(),
                    cwd=folder.path,
                    custom_title=name or None,
                    folder=folder.path,
                    account=chosen,
                    extra={"pending": True},
                )
                self.populate()

        self.push_screen(screen, start)

    def action_new_session(self) -> None:
        data = self.current()
        if not data:
            return
        if data.kind == "session" and data.session:
            path = data.session.folder
            self.new_session(Folder(path, os.path.basename(path), exists=os.path.isdir(path)))
        elif data.folder:
            self.new_session(data.folder)

    def _toggle(self, sessions: set[str], folders: set[str]) -> tuple[bool, str] | None:
        data = self.current()
        if not data or data.kind == "group":
            return None
        if data.kind == "session" and data.session:
            on_ = self.model.state.toggle(sessions, data.session.id)
            what = data.session.title
        elif data.folder:
            on_ = self.model.state.toggle(folders, norm(data.folder.path))
            what = data.folder.name
        else:
            return None
        self.model.state.save()
        return on_, what

    def action_favourite(self) -> None:
        st = self.model.state
        res = self._toggle(st.fav_sessions, st.fav_folders)
        if res:
            on_, what = res
            self.notify(f"{'Added' if on_ else 'Removed'} {what} {'to' if on_ else 'from'} favourites.", markup=False)
            self.populate()

    def action_hide(self) -> None:
        st = self.model.state
        before = set(st.hidden_sessions), set(st.hidden_folders)
        res = self._toggle(st.hidden_sessions, st.hidden_folders)
        if res:
            on_, what = res
            changed = [(a, a ^ b) for a, b in zip((st.hidden_sessions, st.hidden_folders), before, strict=True)]

            def back() -> None:
                for items, keys in changed:
                    items.symmetric_difference_update(keys)

            self.undo.append((f"{'ocultar' if on_ else 'mostrar'} {what}", back))
            hint = "" if self.show_hidden else "  Press . to show hidden items."
            self.notify(f"Hid {what}.{hint}" if on_ else f"{what} is visible again.", markup=False)
            self.populate()

    def action_move(self) -> None:
        data = self.current()
        if not data or data.kind != "session" or not data.session:
            self.notify("Select a session to move.")
            return
        s = data.session
        if self.is_open(s):
            self.notify(f"Close '{s.title}' first: it is open in a tab.", severity="warning", markup=False)
            return

        def move(dest: str | None) -> None:
            if not dest:
                return
            target = self.model.cfg.resolve(dest)
            if not os.path.isdir(target):
                self.notify(f"Not a folder: {target}", severity="error", markup=False)
                return
            try:
                _, renamed = move_session(s, target)
            except (OSError, ValueError) as e:
                self.notify(f"Couldn't move: {e}", severity="error", markup=False)
                return
            self.model.index.refresh()
            self.populate()
            kept = "the original is kept as a .moved backup" if renamed else "the original was left in place"
            self.notify(f"Moved '{s.title}' to {target} ({kept}).", markup=False, timeout=10)

        message = Text.assemble(
            ("Move session so it resumes from another folder\n", "bold"),
            (f"{s.title}\n", ""),
            ("now: ", "dim"),
            s.folder,
        )
        hint = "Enter: move   Esc: cancel   (relative paths start at the first root)"
        self.push_screen(InputScreen(message, "Folder", self.model.suggest_folder(s), hint), move)

    def action_rename(self) -> None:
        data = self.current()
        if not data or data.kind != "session" or not data.session:
            self.notify("Select a session to rename.")
            return
        s = data.session
        if self.is_open(s):
            self.notify(f"Close '{s.title}' first: it is open in a tab (or use /rename there).", markup=False)
            return

        def rename(name: str | None) -> None:
            if not name or name == s.title:
                return
            try:
                rename_session(s, name)
            except (OSError, ValueError) as e:
                self.notify(f"Couldn't rename: {e}", severity="error", markup=False)
                return
            self.model.index.refresh()
            self.populate()
            self.notify(f"Renamed to '{name}'.", markup=False)

        message = Text.assemble(("Rename session\n", "bold"), (s.folder, "dim"))
        self.push_screen(InputScreen(message, "New name", s.custom_title or s.title), rename)

    def action_delete(self) -> None:
        data = self.current()
        if not data or data.kind != "session" or not data.session:
            self.notify("Select a session to delete.")
            return
        s = data.session
        if self.is_open(s):
            self.notify(f"Close '{s.title}' first: it is open in a tab.", severity="warning", markup=False)
            return
        # Other accounts get their own trash folder, so it is clear where to restore from
        trash_dir = self.trash_dir / s.account if self.model.cfg.config_dir(s.account) else self.trash_dir

        def delete(yes: bool | None) -> None:
            if not yes:
                return
            try:
                dst = delete_session(s, trash_dir)
            except OSError as e:
                self.notify(f"Couldn't delete: {e}", severity="error", markup=False)
                return
            st = self.model.state
            lists = [ids for ids in (st.fav_sessions, st.hidden_sessions) if s.id in ids]

            def back() -> None:
                restore_session(dst, Path(s.file))
                for ids in lists:
                    ids.add(s.id)

            self.undo.append((f"borrar {s.title}", back))
            st.fav_sessions.discard(s.id)
            st.hidden_sessions.discard(s.id)
            st.save()
            self.model.index.refresh()
            self.populate()
            message = f"Deleted '{s.title}'. Press z to undo, or restore it from\n{dst.parent}"
            self.notify(message, markup=False, timeout=10)

        self.push_screen(
            ConfirmScreen(
                f"Delete the session '{clip(s.title, 60)}'?\n"
                f"The transcript is moved to {trash_dir}, from where it can be restored."
            ),
            delete,
        )

    def action_add_folder(self) -> None:
        data = self.current()
        if not data:
            return
        if data.kind == "session" and data.session:
            parent_path, key = data.session.folder, None
        elif data.folder:
            parent_path, key = data.folder.path, data.key.removesuffix("|new")
        else:
            self.notify("Select the folder to create the new one in.")
            return
        if not os.path.isdir(parent_path):
            self.notify("That folder no longer exists.", severity="error")
            return

        def create(name: str | None) -> None:
            if not name:
                return
            parts = re.split(r"[\\/]+", name.strip().strip("\\/"))
            if any(p in ("", ".", "..") or re.search(r'[<>:"|?*]', p) or p != p.rstrip(". ") for p in parts):
                self.notify(f"Not a valid folder name: {name}", severity="error", markup=False)
                return
            path = os.path.join(parent_path, *parts)
            if os.path.exists(path):
                self.notify(f"Already exists: {path}", severity="warning", markup=False)
                return
            try:
                os.makedirs(path)
            except OSError as e:
                self.notify(f"Couldn't create the folder: {e}", severity="error", markup=False)
                return
            self.model.forget_listing(parent_path)
            prefix = key[:2] if key and key[1:2] == ":" else "r:"
            # Open the parent and every new level, so the new folder and its "+ New session" are visible
            cur, keys = parent_path, [prefix + norm(parent_path)]
            for p in parts:
                cur = os.path.join(cur, p)
                keys.append(prefix + norm(cur))
            self.model.state.expanded.update(keys)
            self.model.state.save()
            self.populate(select=keys[-1])
            self.notify(f"Created {path}\nPress n to start a session in it.", markup=False)

        message = Text.assemble(("New folder in\n", "bold"), parent_path)
        hint = "Enter: create   Esc: cancel   (a\\b creates nested folders)"
        self.push_screen(InputScreen(message, "Folder name", hint=hint), create)

    def action_toggle_hidden(self) -> None:
        self.show_hidden = not self.show_hidden
        self.populate()

    def action_search(self) -> None:
        self.query_one("#search", Input).focus()

    @on(Input.Changed, "#search")
    def search_changed(self, event: Input.Changed) -> None:
        self.query_text = event.value
        self.populate()
        text, _ = self.split_query()
        if len(text) >= 3:
            self.search_chats(event.value, text)

    @work(thread=True, exclusive=True, group="chats")
    def search_chats(self, query: str, text: str) -> None:
        """Also look inside the conversations. Names match at once; these are added when found."""
        time.sleep(0.25)  # wait for a pause in the typing
        if query != self.query_text:
            return
        model = self.model
        hits = model.index.search_chats(text)

        def apply() -> None:
            if query == self.query_text and model is self.model:
                model.chat_hits = (text.lower().strip(), hits)
                self.populate()

        self.call_from_thread(apply)

    @on(Input.Submitted, "#search")
    def search_submitted(self) -> None:
        self.stree.focus()
        for node in self.nodes.values():
            if node.data and node.data.kind == "session":
                self.call_after_refresh(self.stree.move_cursor, node)
                break

    def on_key(self, event) -> None:
        search = self.query_one("#search", Input)
        if event.key == "escape" and self.focused is search:
            search.value = ""
            self.stree.focus()
            event.stop()

    def action_open_favourites(self) -> None:
        targets = self.model.favourite_targets(self.running)
        if not targets:
            self.notify("No favourites to open (or they are all open already).")
            return

        def go(yes: bool | None) -> None:
            if yes:
                self.open_many(targets)

        self.push_screen(
            ConfirmScreen(
                f"Open {len(targets)} favourite session(s) in new tabs?\n(favourite folders open their latest session)"
            ),
            go,
        )

    @work(thread=True, exclusive=True, group="open")
    def open_many(self, targets: list[Session]) -> None:
        for s in targets:
            self.call_from_thread(self.open_session, s)
            if not self.dry_run:
                time.sleep(0.8)  # don't race Windows Terminal

    def action_settings(self) -> None:
        cfg = self._new_cfg or self.model.cfg  # the latest, even if it is still being applied
        self.push_screen(SettingsScreen(cfg, self.config_file, self.apply_config, self.dry_run))

    def apply_config(self, cfg: Config) -> None:
        self._new_cfg = cfg
        self.reload_worker(cfg)

    @work(thread=True, group="reload")
    def reload_worker(self, cfg: Config) -> None:
        # A new model, swapped in when it is complete: the old one stays usable while folders are scanned
        index = SessionIndex(self.model.index.cache_file, cfg.projects_dirs())
        index.refresh()
        model = Model(cfg, self.model.state, index)

        def apply() -> None:
            if self._new_cfg is not cfg:  # changed again in the meantime
                return
            model.pending = self.model.pending
            self.model = model
            self.populate()

        self.call_from_thread(apply)

    # Updates -----------------------------------------------------------------
    def action_check_updates(self) -> None:
        self.check_updates(asked=True)

    @work(thread=True, exclusive=True, group="update")
    def check_updates(self, asked: bool = False) -> None:
        try:
            release = update.latest_release()
        except (OSError, ValueError) as e:
            if asked:
                message = f"Couldn't check for updates: {e}"
                self.call_from_thread(self.notify, message, severity="error", markup=False)
            return
        self.call_from_thread(self.offer_update, release, asked)

    def offer_update(self, release: update.Release, asked: bool) -> None:
        state = self.model.state
        state.update_checked = time.time()
        state.save()
        if not update.is_newer(release.version):
            if asked:
                self.notify(f"This is the latest version ({__version__}).", markup=False)
            return
        if not asked and release.version == state.skipped_version:
            return
        if not asked and len(self.screen_stack) > 1:  # don't interrupt another dialog
            self.notify(f"Version {release.version} is available: press s, then Check for updates.", markup=False)
            return

        def answer(value: str | None) -> None:
            if value == "update":
                self.install_update(release)
            elif value == "skip":
                state.skipped_version = release.version
                state.save()

        self.push_screen(UpdateScreen(release, update.can_install(), asked), answer)

    def install_update(self, release: update.Release) -> None:
        if self.dry_run:
            self.notify(f"[dry run] would install {release.version}", markup=False)
        elif not self._updating:
            self._updating = True
            self.notify(f"Downloading version {release.version}…", markup=False, timeout=10)
            self.install_worker(release)

    @work(thread=True, group="install")
    def install_worker(self, release: update.Release) -> None:
        try:
            update.install_release(release)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            message = f"Not updated: {e}\nYou can download it from {release.page}"
            self.call_from_thread(self.notify, message, severity="error", markup=False, timeout=30)
            self._updating = False  # can be tried again
            return
        self.call_from_thread(self.offer_restart, release)

    def offer_restart(self, release: update.Release) -> None:
        def answer(yes: bool | None) -> None:
            if yes:
                self.exit("restart")

        message = (
            f"Version {release.version} is installed. Restart the launcher now?\nSessions open in tabs keep running."
        )
        self.push_screen(ConfirmScreen(message), answer)

    def action_rescan(self) -> None:
        self.notify("Rescanning…")
        self.rescan_worker()

    @work(thread=True, exclusive=True, group="scan")
    def rescan_worker(self) -> None:
        self.model.rediscover()
        self.model.index.refresh()
        self.call_from_thread(self.populate)
        self.call_from_thread(self.notify, "Rescanned folders and sessions.")

    @work(thread=True, exclusive=True, group="index")
    def refresh_index(self) -> None:
        if self.model.index.refresh():
            self.call_from_thread(self.populate)

    @work(thread=True, exclusive=True, group="running")
    def refresh_running(self) -> None:
        found = terminal.running_sessions()
        live = terminal.session_states()
        kinds = {sid: v.kind for sid, v in live.items()}
        if found == self.running and kinds == {sid: v.kind for sid, v in self.live.items()}:

            def tick() -> None:  # only the minutes changed: leave the tree alone
                self.live = live
                for key, node in self.nodes.items():
                    if key.startswith("a:") and node.data and node.data.session:
                        node.set_label(self.live_label(node.data.session))

            self.call_from_thread(tick)
        else:

            def apply() -> None:
                self.running, self.live = found, live
                # Sessions closed before their first prompt never get a transcript
                for sid, s in list(self.model.pending.items()):
                    if sid not in found and time.time() - s.mtime > 30:
                        del self.model.pending[sid]
                self.populate()

            self.call_from_thread(apply)
