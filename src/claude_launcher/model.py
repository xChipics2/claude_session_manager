# SPDX-License-Identifier: GPL-3.0-or-later
"""Folders and sessions arranged as a tree, with search, favourites and hidden items."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import datetime

from claude_launcher.config import Config, State
from claude_launcher.sessions import Session, SessionIndex, norm, under


@dataclass
class Folder:
    path: str
    name: str
    exists: bool = True
    is_repo: bool = False
    hidden: bool = False
    sessions: list[Session] = field(default_factory=list)
    children: dict[str, Folder] = field(default_factory=dict)

    def total(self) -> int:
        return len(self.sessions) + sum(c.total() for c in self.children.values())

    def sorted_children(self) -> list[Folder]:
        return sorted(self.children.values(), key=lambda f: f.name.lower())


@dataclass
class View:
    fav_folders: list[Folder]
    fav_sessions: list[Session]
    roots: list[Folder]
    other: list[Folder]
    missing: list[Folder]
    recent: list[Session] = field(default_factory=list)  # every session shown, newest first


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def age(ts: float, now: datetime | None = None) -> str:
    d, now = datetime.fromtimestamp(ts), now or datetime.now()
    if d.date() == now.date():
        return d.strftime("%H:%M")
    if (now - d).days < 6:
        return d.strftime("%a %H:%M")
    if d.year == now.year:
        return d.strftime("%d %b")
    return d.strftime("%Y-%m-%d")


class Model:
    def __init__(self, cfg: Config, state: State, index: SessionIndex):
        self.cfg, self.state, self.index = cfg, state, index
        self.repos: set[str] = set()
        self.pending: dict[str, Session] = {}  # started from here, no transcript yet
        self.chat_hits: tuple[str, set[str]] = ("", set())  # query, sessions with it in the conversation
        self._listing: dict[str, tuple[float, list[tuple[str, str, bool]]]] = {}
        self.rediscover()

    # Discovery ---------------------------------------------------------------
    def rediscover(self) -> None:
        skip = {s.lower() for s in self.cfg.skip}
        repos: set[str] = set()

        def walk(d: str, level: int) -> None:
            try:
                entries = list(os.scandir(d))
            except OSError:
                return
            for e in entries:
                if not e.is_dir(follow_symlinks=False) or e.name.startswith(".") or e.name.lower() in skip:
                    continue
                if os.path.exists(os.path.join(e.path, ".git")):
                    repos.add(e.path)
                if level + 1 < self.cfg.scan_depth:
                    walk(e.path, level + 1)

        for r in self.cfg.roots:
            if os.path.exists(os.path.join(r, ".git")):
                repos.add(r)
            walk(r, 0)
        self.repos = repos
        self._listing.clear()

    def forget_listing(self, path: str) -> None:
        """Read path's subfolders again next time (after creating one)."""
        self._listing.pop(norm(path), None)

    def subfolders(self, path: str, show_hidden: bool = False) -> list[Folder]:
        """Every subfolder of path (for starting a session anywhere), skipping the configured names,
        dot folders and, unless show_hidden, hidden folders. Listings are reused for a few seconds."""
        n = norm(path)
        cached = self._listing.get(n)
        if cached is None or time.monotonic() - cached[0] > 10:
            skip = {s.lower() for s in self.cfg.skip}
            found = []
            try:
                for e in os.scandir(path):
                    if e.name.startswith(".") or e.name.lower() in skip or not e.is_dir(follow_symlinks=False):
                        continue
                    found.append((e.path, e.name, os.path.exists(os.path.join(e.path, ".git"))))
            except OSError:
                pass
            cached = self._listing[n] = (time.monotonic(), found)
        hidden_n = {norm(h) for h in self.state.hidden_folders}
        out = []
        for p, name, is_repo in cached[1]:
            hidden = any(under(norm(p), h) for h in hidden_n)
            if show_hidden or not hidden:
                out.append(Folder(p, name, is_repo=is_repo, hidden=hidden))
        return sorted(out, key=lambda f: f.name.lower())

    def suggest_folder(self, s: Session) -> str:
        """Where a session probably belongs now: a repo with the same name if its folder is gone."""
        if os.path.isdir(s.folder):
            return s.folder
        name = os.path.basename(s.folder.rstrip("\\/")).lower()
        same = sorted(r for r in self.repos if os.path.basename(r).lower() == name)
        return same[0] if same else s.folder

    def find_session(self, query: str) -> Session | None:
        """By ID, unique ID prefix, or exact name (newest wins)."""
        q = query.strip().lower()
        sessions = self.index.sessions
        if q in sessions:
            return sessions[q]
        by_prefix = [s for sid, s in sessions.items() if sid.startswith(q)]
        if len(by_prefix) == 1:
            return by_prefix[0]
        named = [s for s in sessions.values() if q in ((s.custom_title or "").lower(), (s.ai_title or "").lower())]
        return max(named, key=lambda s: s.mtime) if named else None

    # Commands ----------------------------------------------------------------
    def rc_args(self, title: str, account: str) -> list[str]:
        acc = self.cfg.accounts.get(account)
        enabled = self.cfg.remote_control if acc is None or acc.remote_control is None else acc.remote_control
        if not enabled:
            return []
        return ["--remote-control", f"{self.cfg.name_prefix} - {clip(title, 40)}"]

    def resume_args(self, s: Session) -> tuple[str, list[str]]:
        workdir = s.worktree if s.worktree and os.path.isdir(s.worktree) else s.folder
        args = ["--resume", s.id, *self.rc_args(s.title, s.account)]
        return workdir, args + self.cfg.claude_args + self.cfg.folder_args(s.folder)

    def new_args(self, folder: str, name: str, sid: str, account: str = "") -> list[str]:
        args = ["--session-id", sid] + (["-n", name] if name else [])
        args += self.rc_args(name or os.path.basename(folder), account)
        return args + self.cfg.claude_args + self.cfg.folder_args(folder)

    # Tree --------------------------------------------------------------------
    def _skipped(self, path: str) -> bool:
        skip = {s.lower() for s in self.cfg.skip}
        return any(part.lower() in skip for part in path.split(os.sep))

    def build(self, query: str = "", show_hidden: bool = False) -> View:
        q = query.lower().strip()
        st = self.state
        hidden_n = {norm(h) for h in st.hidden_folders}

        def folder_hidden(n: str) -> bool:
            return any(under(n, h) for h in hidden_n)

        def session_visible(s: Session) -> bool:
            if s.extra.get("pending"):
                return True
            return show_hidden or (s.id not in st.hidden_sessions and s.has_prompt)

        def session_matches(s: Session) -> bool:
            hay = " ".join(filter(None, (s.title, s.first_prompt, s.last_prompt, s.branch, s.id, s.folder, s.account)))
            return q in hay.lower() or (self.chat_hits[0] == q and s.id in self.chat_hits[1])

        # Folders: git repos + folders with sessions (+ sessions just started from here)
        by_folder = self.index.by_folder()
        for sid, s in list(self.pending.items()):
            if sid in self.index.sessions:
                del self.pending[sid]
            else:
                by_folder.setdefault(norm(s.folder), []).insert(0, s)
        paths: dict[str, str] = {norm(r): r for r in self.repos}
        for n, lst in by_folder.items():
            paths.setdefault(n, lst[0].folder)

        roots = [Folder(r, os.path.basename(r.rstrip("\\/")) or r, is_repo=r in self.repos) for r in self.cfg.roots]
        root_ns = [norm(r) for r in self.cfg.roots]
        other: list[Folder] = []
        missing: list[Folder] = []
        index_by_n: dict[str, Folder] = {}

        for n, path in paths.items():
            sessions = [s for s in by_folder.get(n, []) if session_visible(s)]
            is_hidden = folder_hidden(n)
            if (is_hidden and not show_hidden) or self._skipped(path):
                continue
            if q and q not in path.lower():
                sessions = [s for s in sessions if session_matches(s)]
                if not sessions:
                    continue
            is_repo = path in self.repos
            if not sessions and not is_repo:
                continue
            ri = next((i for i, rn in enumerate(root_ns) if under(n, rn)), None)
            if not os.path.isdir(path):
                f = Folder(path, path, exists=False, sessions=sessions, hidden=is_hidden)
                missing.append(f)
            elif ri is None:
                f = Folder(path, path, is_repo=is_repo, sessions=sessions, hidden=is_hidden)
                other.append(f)
            else:
                f = roots[ri]
                rel = os.path.relpath(path, self.cfg.roots[ri])
                if rel != ".":
                    cur = self.cfg.roots[ri]
                    for part in rel.split(os.sep):
                        cur = os.path.join(cur, part)
                        f = f.children.setdefault(part.lower(), Folder(cur, part))
                f.is_repo, f.hidden, f.sessions = is_repo, is_hidden, sessions
            index_by_n[n] = f

        all_by_n: dict[str, Folder] = {}

        def visit(f: Folder) -> None:
            f.hidden = f.hidden or folder_hidden(norm(f.path))
            all_by_n[norm(f.path)] = f
            for c in f.children.values():
                visit(c)

        for r in roots:
            visit(r)
        all_by_n.update(index_by_n)

        fav_folders = []
        for n in sorted(st.fav_folders):
            f = all_by_n.get(n)
            if f is None and not q and os.path.isdir(n) and not folder_hidden(n):
                f = Folder(n, os.path.basename(n))
            if f is not None:
                fav_folders.append(f)
        fav_folders.sort(key=lambda f: f.name.lower())

        fav_sessions = [
            s
            for sid in st.fav_sessions
            if (s := self.index.sessions.get(sid))
            and session_visible(s)
            and (show_hidden or not folder_hidden(norm(s.folder)))
            and (not q or session_matches(s))
        ]
        fav_sessions.sort(key=lambda s: s.mtime, reverse=True)

        other.sort(key=lambda f: f.path.lower())
        missing.sort(key=lambda f: f.path.lower())
        recent = sorted((s for f in index_by_n.values() for s in f.sessions), key=lambda s: s.mtime, reverse=True)
        return View(fav_folders, fav_sessions, roots, other, missing, recent)

    def favourite_targets(self, running: dict[str, int]) -> list[Session]:
        """Favourite sessions, plus the latest session of each favourite folder, not already open."""
        view = self.build()
        targets = list(view.fav_sessions)
        for f in view.fav_folders:
            if f.sessions and f.sessions[0] not in targets:
                targets.append(f.sessions[0])
        return [s for s in targets if s.id not in running and not s.extra.get("pending")]


def format_view(view: View, running: dict[str, int], default_account: str = "") -> str:
    """Plain-text tree (for --list)."""
    lines: list[str] = []

    def ses(s: Session, indent: str, show_folder: bool = False) -> None:
        mark = "●" if s.id in running else " "
        where = f"  [{os.path.basename(s.folder)}]" if show_folder else ""
        rc = "  rc" if s.remote else ""
        acc = f"  {s.account}" if s.account != default_account else ""
        lines.append(f"{indent}{mark} {clip(s.title, 60)}{where}  {age(s.mtime)}{rc}{acc}")

    def fol(f: Folder, indent: str) -> None:
        total = f.total()
        lines.append(f"{indent}{f.name}/" + (f"  ({total})" if total else ""))
        for s in f.sessions:
            ses(s, indent + "    ")
        for c in f.sorted_children():
            fol(c, indent + "  ")

    if view.fav_folders or view.fav_sessions:
        lines.append("* Favourites")
        for f in view.fav_folders:
            lines.append(f"    {f.name}/  ({len(f.sessions)})")
        for s in view.fav_sessions:
            ses(s, "    ", show_folder=True)
    for r in view.roots:
        fol(r, "")
    for title, group in (("Other locations", view.other), ("Folders that no longer exist", view.missing)):
        if group:
            lines.append(title)
            for f in group:
                fol(f, "  ")
    return "\n".join(lines)
