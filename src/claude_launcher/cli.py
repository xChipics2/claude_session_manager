# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import time

from claude_launcher import __version__, terminal, update
from claude_launcher.config import State, data_dir, ensure_config, load_config
from claude_launcher.model import Model, clip, format_view
from claude_launcher.sessions import SessionIndex, move_session


def build_model(home=None) -> tuple[Model, bool]:
    home = home or data_dir()
    created = ensure_config(home / "config.toml", os.getcwd())
    cfg = load_config(home / "config.toml")
    index = SessionIndex(home / "cache" / "index.json", cfg.projects_dirs())
    index.refresh()
    return Model(cfg, State(home / "state.json"), index), created


def selftest(model: Model) -> None:
    """Start the interface headless, press a few keys and quit (used to check builds)."""
    from claude_launcher.app import Launcher

    model.state.save = lambda: None  # leave the real state alone

    async def run() -> int:
        app = Launcher(model, dry_run=True)
        async with app.run_test(size=(120, 40)) as pilot:
            for key in ("down", "down", "right", "down", "slash", "a", "escape"):
                await pilot.press(key)
            await pilot.pause(0.2)
            return len(app.nodes)

    print(f"selftest ok: {asyncio.run(run())} tree nodes")


def main(argv: list[str] | None = None) -> None:
    """Entry point. In the .exe, a crash is written to error.log and the window waits for Enter,
    so the message isn't lost when the terminal tab closes."""
    if not getattr(sys, "frozen", False):
        run(argv)
        return
    try:
        run(argv)
    except (SystemExit, KeyboardInterrupt):
        raise
    except BaseException:
        import traceback

        log = data_dir() / "error.log"
        text = traceback.format_exc()
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(f"claude-launcher {__version__}\n{text}", encoding="utf-8")
        except OSError:
            log = None
        print(text, file=sys.stderr)
        print(f"claude-launcher stopped with an error{f' (saved to {log})' if log else ''}.", file=sys.stderr)
        with contextlib.suppress(EOFError, OSError):
            input("Press Enter to close.")
        sys.exit(1)


def run(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(
        prog="claude-launcher",
        description="Browse Claude Code sessions by folder and open them in Windows Terminal tabs.",
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument("--list", action="store_true", help="print the tree and exit")
    ap.add_argument("--favourites", "--all", action="store_true", help="open every favourite, no interface")
    ap.add_argument("--move", nargs=2, metavar=("SESSION", "FOLDER"),
                    help="make SESSION (ID, ID prefix or name) resume from FOLDER")  # fmt: skip
    ap.add_argument("--force", action="store_true", help="with --move: move even if the session is running")
    ap.add_argument("--dry-run", action="store_true", help="show commands instead of opening tabs")
    ap.add_argument("--install", action="store_true", help="add a Windows Terminal profile and desktop shortcut")
    ap.add_argument("--uninstall", action="store_true", help="remove the profile and shortcut")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.uninstall:
        from claude_launcher.install import uninstall

        uninstall()
        return

    model, created = build_model()
    note = (
        f"Created {data_dir() / 'config.toml'}: press s in the launcher to choose the folders shown."
        if created
        else None
    )

    if args.install:
        from claude_launcher.install import install

        install(model.cfg.roots[0])
        return

    if args.list:
        if note:
            print(note)
        print(format_view(model.build(), terminal.running_sessions(), model.cfg.default_account))
        return

    if args.move:
        query, dest = args.move
        s = model.find_session(query)
        if s is None:
            sys.exit(f"No session matches '{query}'.")
        if s.id in terminal.running_sessions() and not args.force:
            sys.exit(f"'{s.title}' is running: close it first (or use --force).")
        target = model.cfg.resolve(dest)
        if not os.path.isdir(target):
            sys.exit(f"Not a folder: {target}")
        if args.dry_run:
            print(f"[dry run] would move '{s.title}' ({s.id})\n  from {s.folder}\n  to   {target}")
            return
        try:
            new, renamed = move_session(s, target)
        except (OSError, ValueError) as e:
            sys.exit(f"Couldn't move: {e}")
        print(f"Moved '{s.title}' to {target}\n  transcript: {new}")
        print("  original kept as .moved backup" if renamed else "  original left in place (it was in use)")
        return

    if args.selftest:
        selftest(model)
        return

    if args.favourites:
        for s in model.favourite_targets(terminal.running_sessions()):
            workdir, cargs = model.resume_args(s)
            config_dir = model.cfg.config_dir(s.account)
            if args.dry_run:
                command = terminal.claude_command(cargs, config_dir, model.cfg.claude_command)
                print(f"[dry run] {s.title}\n    cd {workdir}; {command}")
            elif os.path.isdir(workdir):
                terminal.open_tab(
                    workdir, clip(s.title, 30), cargs, model.cfg.window, config_dir, model.cfg.claude_command
                )
                print(f"opened {s.title}")
                time.sleep(0.8)
        return

    if getattr(sys, "frozen", False):
        from claude_launcher.install import relaunch_in_windows_terminal

        if relaunch_in_windows_terminal():
            return
        update.remove_leftovers()

    from claude_launcher.app import Launcher

    if Launcher(model, args.dry_run, note).run() == "restart":
        sys.exit(update.restart())


if __name__ == "__main__":
    main()
