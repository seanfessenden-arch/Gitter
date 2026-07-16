#!/usr/bin/env python3
"""
git-tui: A terminal UI for common git operations, built with Textual.

Features:
- Initialize a git repository in the current (or a chosen) directory
- View status: modified, added (staged new), deleted, and untracked files
- Stage all changes
- Commit with a message
- Push to the configured remote (origin by default)

Usage:
    python git_tui.py [path]

If no path is given, the current working directory is used.

Requires:
    pip install textual subprocess shlex
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import subprocess
import shlex

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Static,
)


# --------------------------------------------------------------------------
# Git helper layer
# --------------------------------------------------------------------------

# Maps a single-character status code (mirroring `git status --porcelain`
# columns) to a human label + style class.
STATUS_MAP = {
    "M": ("Modified", "status-modified"),
    "A": ("Added", "status-added"),
    "D": ("Deleted", "status-deleted"),
    "R": ("Renamed", "status-renamed"),
    "C": ("Copied", "status-added"),
    "T": ("Type changed", "status-other"),
    "U": ("Conflict", "status-conflict"),
    "?": ("Untracked", "status-untracked"),
    "!": ("Ignored", "status-untracked"),
}


@dataclass
class FileStatus:
    index_code: str   # staged status column
    worktree_code: str  # unstaged status column
    path: str

    def describe(self) -> tuple[str, str]:
        """Return (label, css_class) prioritizing the more 'interesting' side."""
        if self.index_code == "?" and self.worktree_code == "?":
            return STATUS_MAP["?"]
        # If it's staged, describe the staged change; otherwise the worktree change.
        code = self.index_code if self.index_code != " " else self.worktree_code
        return STATUS_MAP.get(code, (code, "status-other"))

    @property
    def staged(self) -> bool:
        return self.index_code not in (" ", "?")


class GitError(Exception):
    pass


class LG2Git:

    def __init__(self, cwd: Path):
        self.cwd = cwd

    def _run(self, *args) -> str:

        cmd = ["lg2", *args]

        result = subprocess.run(
                cmd,
                cwd = self.cwd,
                capture_output = True,
                text = True
                )
        if result.returncode != 0:
            msg = result.stderr.strip()
            if not msg:
                msg = result.stdout.strip()
                raise GitError(msg)

        return result.stdout.strip()

    def _open_repo(self):
        pass

    '''
    def _open_repo(self) -> pygit2.Repository:
        path = pygit2.discover_repository(str(self.cwd))
        if not path:
            raise GitError("Not a git repository.")
        return pygit2.Repository(path)
    '''

    def is_repo(self) -> bool:
        try:
            self._run("rev-parse")
            return True
        except GitError:
            return False

    def init(self) -> str:
        self._run("init")
        return "Initialized empty Git repository"

    def current_branch(self) -> str:
        try:
            return self._run("branch", "--show-current")
        except GitError:
            return "(no branch)"

    def remote_url(self) -> str | None:
        try:
            out = self._run("remote")
            if not out:
                return None
            remote = out.splitlines()[0]

            return self._run("remote", "get-url", remote)
        except GitError:
            return None

    def status(self):
        out = self._run("status", "--porcelain")

        print(f"DEBUG: out={out!r}")

        entries = []

        for line in out.splitlines():
            if len(line) < 3:
                continue

            index = line[0]
            worktree = line[1]
            path = line[3:]

            entries.append(FileStatus(index, worktree, path))

        return entries

    def stage_all(self) -> str:
        repo = self._open_repo()
        try:
            index = repo.index
            index.add_all()     # stages new + modified files
            index.update_all()  # also reflects deletions of tracked files
            index.write()
        except Exception as e:
            raise GitError(str(e))
        return "Staged all changes."

    def commit(self, message: str) -> str:
        repo = self._open_repo()
        try:
            index = repo.index
            index.write()
            tree_oid = index.write_tree()
        except Exception as e:
            raise GitError(str(e))

        try:
            signature = repo.default_signature
        except Exception:
            raise GitError(
                "No git identity configured. Set it with:\n"
                '  lg2 config user.name "Your Name"\n'
                '  lg2 config user.email "you@example.com"'
            )

        parents = [] if repo.head_is_unborn else [repo.head.target]
        try:
            oid = repo.create_commit(
                "HEAD", signature, signature, message, tree_oid, parents
            )
        except Exception as e:
            raise GitError(str(e))
        return f"Committed {str(oid)[:8]}."

    def push(self) -> str:
        repo = self._open_repo()
        if repo.head_is_unborn:
            raise GitError("Nothing to push yet -- make a commit first.")
        try:
            remote = repo.remotes["origin"]
        except KeyError:
            raise GitError("No remote 'origin' configured. Run: lg2 remote add origin <url>")

        branch_ref = repo.head.name  # e.g. "refs/heads/main"
        try:
            remote.push([f"{branch_ref}:{branch_ref}"], callbacks=_AuthCallbacks())
        except GitError:
            raise
        except Exception as e:
            raise GitError(str(e))
        return f"Pushed {branch_ref.rsplit('/', 1)[-1]} to {remote.name}."


# --------------------------------------------------------------------------
# Textual App
# --------------------------------------------------------------------------

class GitTUI(App):
    """A Textual TUI for common git workflows."""

    CSS = """
    Screen {
        layout: vertical;
    }

    #body {
        height: 1fr;
    }

    #sidebar {
        width: 26;
        padding: 1 2;
        border-right: solid $accent;
    }

    #sidebar Button {
        width: 100%;
        margin-bottom: 1;
    }

    #main {
        width: 1fr;
        padding: 1 2;
    }

    #info {
        height: auto;
        padding-bottom: 1;
        color: $text-muted;
    }

    #status-table {
        height: 1fr;
        min-height: 6;
        border: solid $accent;
    }

    #commit-row {
        height: auto;
        padding-top: 1;
    }

    #commit-input {
        width: 1fr;
    }

    #log {
        height: 8;
        min-height: 4;
        border: solid $accent;
        background: $panel;
    }

    .status-modified { color: yellow; }
    .status-added { color: green; }
    .status-deleted { color: red; }
    .status-untracked { color: cyan; }
    .status-renamed { color: magenta; }
    .status-conflict { color: red; text-style: bold; }
    .status-other { color: white; }
    """

    BINDINGS = [
        Binding("r", "refresh_status", "Refresh"),
        Binding("i", "init_repo", "Init"),
        Binding("a", "stage_all", "Stage All"),
        Binding("c", "focus_commit", "Focus Commit"),
        Binding("ctrl+p", "push", "Push"),
        Binding("q", "quit", "Quit"),
    ]

    repo_path: reactive[Path] = reactive(Path.cwd)

    def __init__(self, repo_path: Path):
        super().__init__()
        self.repo_path = repo_path
        self.git = LG2Git(repo_path)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Button("Init Repo", id="btn-init", variant="warning")
                yield Button("Refresh Status", id="btn-refresh", variant="primary")
                yield Button("Stage All", id="btn-stage", variant="default")
                yield Button("Commit", id="btn-commit", variant="success")
                yield Button("Push", id="btn-push", variant="success")
            with Vertical(id="main"):
                yield Static(id="info")
                yield DataTable(id="status-table")
                with Horizontal(id="commit-row"):
                    yield Input(placeholder="Commit message...", id="commit-input")
                yield RichLog(id="log", wrap=True, highlight=True, markup=True)
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#status-table", DataTable)
        table.add_columns("Staged", "Status", "File")
        table.cursor_type = "row"
        self.refresh_all()

    # ---------------- helpers ----------------

    def log_line(self, text: str, level: str = "info") -> None:
        log = self.query_one("#log", RichLog)
        colors = {"info": "white", "ok": "green", "error": "red", "warn": "yellow"}
        color = colors.get(level, "white")
        log.write(f"[{color}]{text}[/{color}]")

    def update_info(self) -> None:
        info = self.query_one("#info", Static)
        if not self.git.is_repo():
            info.update(
                f"[bold red]Not a git repository:[/bold red] {self.repo_path}\n"
                f"Press [bold]i[/bold] or click 'Init Repo' to initialize one."
            )
            return
        branch = self.git.current_branch()
        remote = self.git.remote_url() or "[i]no remote configured[/i]"
        info.update(
            f"[bold]Path:[/bold] {self.repo_path}\n"
            f"[bold]Branch:[/bold] {branch}    [bold]Remote:[/bold] {remote}"
        )

    def refresh_table(self, verbose: bool = True) -> None:
        table = self.query_one("#status-table", DataTable)
        table.clear()
        if not self.git.is_repo():
            if verbose:
                self.log_line("Not a git repository — skipping status.", "warn")
            return
        try:
            entries = self.git.status()
        except GitError as e:
            self.log_line(f"status failed: {e}", "error")
            return
        if verbose:
            self.log_line(f"git status returned {len(entries)} changed file(s).")
        if not entries:
            if verbose:
                self.log_line("Working tree clean — nothing to commit.", "ok")
            return
        try:
            for entry in entries:
                label, css_class = entry.describe()
                staged_marker = "[green]YES[/green]" if entry.staged else "[dim]no[/dim]"
                styled_label = f"[{self._class_to_color(css_class)}]{label}[/]"
                table.add_row(staged_marker, styled_label, entry.path)
        except Exception as e:  # defensive: surface any row-rendering error instead of failing silently
            self.log_line(f"error populating table: {e!r}", "error")

    @staticmethod
    def _class_to_color(css_class: str) -> str:
        return {
            "status-modified": "yellow",
            "status-added": "green",
            "status-deleted": "red",
            "status-untracked": "cyan",
            "status-renamed": "magenta",
            "status-conflict": "bold red",
            "status-other": "white",
        }.get(css_class, "white")

    def refresh_all(self, verbose: bool = True) -> None:
        self.update_info()
        self.refresh_table(verbose=verbose)

    # ---------------- actions ----------------

    def action_refresh_status(self) -> None:
        self.refresh_all()
        self.log_line("Status refreshed.")

    def action_init_repo(self) -> None:
        if self.git.is_repo():
            self.log_line("Already a git repository.", "warn")
            return
        try:
            msg = self.git.init()
            self.log_line(msg.strip(), "ok")
        except GitError as e:
            self.log_line(f"init failed: {e}", "error")
        self.refresh_all()

    def action_stage_all(self) -> None:
        if not self.git.is_repo():
            self.log_line("Not a git repository. Init first.", "error")
            return
        try:
            self.git.stage_all()
            self.log_line("Staged all changes.", "ok")
        except GitError as e:
            self.log_line(f"stage failed: {e}", "error")
        self.refresh_all()

    def action_focus_commit(self) -> None:
        self.query_one("#commit-input", Input).focus()

    def do_commit(self) -> None:
        if not self.git.is_repo():
            self.log_line("Not a git repository. Init first.", "error")
            return
        commit_input = self.query_one("#commit-input", Input)
        message = commit_input.value.strip()
        if not message:
            self.log_line("Commit message is empty.", "warn")
            commit_input.focus()
            return
        try:
            self.git.stage_all()
            out = self.git.commit(message)
            self.log_line(out.strip() or "Committed.", "ok")
            commit_input.value = ""
        except GitError as e:
            self.log_line(f"commit failed: {e}", "error")
        self.refresh_all()

    def action_push(self) -> None:
        if not self.git.is_repo():
            self.log_line("Not a git repository. Init first.", "error")
            return
        if not self.git.remote_url():
            self.log_line("No remote 'origin' configured. Run: lg2 remote add origin <url>", "error")
            return
        self.log_line("Pushing...", "info")
        try:
            out = self.git.push()
            self.log_line(out.strip() or "Pushed.", "ok")
        except GitError as e:
            self.log_line(f"push failed: {e}", "error")
        self.refresh_all()

    # ---------------- event wiring ----------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "btn-init":
            self.action_init_repo()
        elif button_id == "btn-refresh":
            self.action_refresh_status()
        elif button_id == "btn-stage":
            self.action_stage_all()
        elif button_id == "btn-commit":
            self.do_commit()
        elif button_id == "btn-push":
            self.action_push()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "commit-input":
            self.do_commit()


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    if not target.exists():
        print(f"Path does not exist: {target}")
        sys.exit(1)
    app = GitTUI(repo_path=target)
    app.run()


if __name__ == "__main__":
    main()
