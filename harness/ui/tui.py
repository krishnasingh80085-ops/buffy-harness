"""Terminal approval client for the Proactive AI Agent Harness.

A Textual TUI that mirrors the web approval queue: it lists pending proposals,
renders their dry-run diffs, and approves/rejects/rolls them back through the
same HTTP control plane the browser uses (default http://127.0.0.1:9220).

Run with::

    ./.venvs/core/Scripts/python.exe -m harness.ui.tui

Keys: a approve · r reject · R rollback · f refresh · q quit.
``delta`` is detected and used to highlight the selected diff when available;
otherwise diffs are colourised in-place.
"""

from __future__ import annotations

import argparse
import os
import shutil
from typing import Any

import httpx
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Header, Input, Label, ListItem, ListView, Static


class HarnessClient:
    """Thin async client for the harness approval endpoints."""

    def __init__(self, base_url: str, actor: str = "tui-operator") -> None:
        self.base_url = base_url.rstrip("/")
        self.actor = actor
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=120.0)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def pending(self) -> list[dict[str, Any]]:
        response = await self._http.get("/api/approvals", params={"status": "pending"})
        response.raise_for_status()
        payload = response.json()
        if payload.get("ok") is False:
            raise RuntimeError(payload.get("error") or "approval queue unavailable")
        return list(payload.get("proposals") or payload.get("items") or [])

    async def decided(self, limit: int = 40) -> list[dict[str, Any]]:
        response = await self._http.get("/api/approvals")
        response.raise_for_status()
        rows = list(response.json().get("proposals") or [])
        return [row for row in rows if row.get("status") != "pending"][:limit]

    async def decide(
        self, proposal_id: str, decision: str, note: str = ""
    ) -> dict[str, Any]:
        response = await self._http.post(
            f"/api/approvals/{proposal_id}/{decision}",
            json={"actor": self.actor, "note": note},
        )
        response.raise_for_status()
        return response.json()


def style_diff(diff: str) -> Text:
    """Colourise a unified diff for the Rich renderer."""
    text = Text()
    for line in (diff or "No diff attached to this proposal.").splitlines():
        if line.startswith("+++") or line.startswith("---"):
            text.append(line + "\n", style="bold cyan")
        elif line.startswith("+"):
            text.append(line + "\n", style="green")
        elif line.startswith("-"):
            text.append(line + "\n", style="red")
        elif line.startswith("@@"):
            text.append(line + "\n", style="magenta")
        else:
            text.append(line + "\n")
    return text


class ApprovalListItem(ListItem):
    def __init__(self, proposal: dict[str, Any]) -> None:
        super().__init__(
            Label(
                f"[{proposal.get('severity', 'info')}] {proposal.get('title', '(untitled)')}"
                f"\n[dim]{proposal.get('action_class', '')} · {proposal.get('id', '')}[/dim]"
            )
        )
        self.proposal = proposal


class ApprovalsApp(App[None]):
    """One-tap approval and diff review from the terminal."""

    CSS = """
    Screen { layout: vertical; }
    #body { height: 1fr; }
    #queue { width: 38%; border: round $accent; }
    #detail { width: 62%; }
    #meta { height: auto; padding: 0 1; }
    #diff { height: 1fr; border: round $primary; padding: 0 1; }
    #note { dock: bottom; }
    .empty { padding: 1 2; color: $text-muted; }
    """

    BINDINGS = [
        Binding("a", "approve", "Approve"),
        Binding("r", "reject", "Reject"),
        Binding("R", "rollback", "Rollback"),
        Binding("f", "refresh", "Refresh"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, base_url: str, actor: str = "tui-operator") -> None:
        super().__init__()
        self.client = HarnessClient(base_url, actor)
        self.proposals: list[dict[str, Any]] = []
        self.selected: dict[str, Any] | None = None
        self.delta = shutil.which("delta") or shutil.which("delta.exe")
        self._note = ""

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            with Vertical(id="queue"):
                yield Label("Pending approvals", classes="empty")
                yield ListView(id="list")
            with Vertical(id="detail"):
                yield Static("Select a proposal to inspect its dry-run diff.", id="meta")
                with VerticalScroll(id="diff"):
                    yield Static("", id="diff-body")
                yield Input(placeholder="Decision note (audited)", id="note")
        yield Static(
            f"endpoint {self.client.base_url} · delta "
            f"{'available' if self.delta else 'not installed (inline colours)'}",
            id="status",
        )
        yield Footer()

    async def on_mount(self) -> None:
        self.title = "Harness approvals"
        self.sub_title = self.client.base_url
        await self.action_refresh()
        self.set_interval(5.0, self._poll)

    async def _poll(self) -> None:
        try:
            proposals = await self.client.pending()
        except Exception:  # noqa: BLE001 - a dead API must not kill the TUI
            return
        if [p.get("id") for p in proposals] != [p.get("id") for p in self.proposals]:
            self.proposals = proposals
            await self._render_list()

    async def action_refresh(self) -> None:
        try:
            self.proposals = await self.client.pending()
            await self._render_list()
        except Exception as exc:  # noqa: BLE001
            self.query_one("#meta", Static).update(
                Text(f"Cannot reach {self.client.base_url}: {exc}", style="bold red")
            )

    async def _render_list(self) -> None:
        view = self.query_one("#list", ListView)
        await view.clear()
        if not self.proposals:
            self.query_one("#meta", Static).update(
                Text("Queue is clear — nothing is waiting for a decision.", style="dim")
            )
            self.query_one("#diff-body", Static).update("")
            self.selected = None
            return
        for proposal in self.proposals:
            await view.append(ApprovalListItem(proposal))
        view.index = 0
        self._show(self.proposals[0])

    def _show(self, proposal: dict[str, Any]) -> None:
        self.selected = proposal
        meta = Text()
        meta.append(f"{proposal.get('title', '')}\n", style="bold")
        meta.append(
            f"{proposal.get('severity', 'info')} · {proposal.get('action_class', '')} · "
            f"{proposal.get('source', '')} · {proposal.get('id', '')}\n",
            style="dim",
        )
        meta.append(proposal.get("rationale", ""), style="italic")
        self.query_one("#meta", Static).update(meta)
        self.query_one("#diff-body", Static).update(style_diff(str(proposal.get("diff") or "")))

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        item = event.item
        if isinstance(item, ApprovalListItem):
            self._show(item.proposal)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "note":
            self._note = event.value

    async def _decide(self, decision: str) -> None:
        if not self.selected:
            self.notify("No proposal selected", severity="warning")
            return
        proposal_id = str(self.selected.get("id"))
        try:
            payload = await self.client.decide(proposal_id, decision, self._note)
        except Exception as exc:  # noqa: BLE001
            self.notify(f"{decision} failed: {exc}", severity="error", timeout=8)
            return
        if payload.get("ok") is False:
            self.notify(f"{decision} refused: {payload.get('error')}", severity="error")
            return
        proposal = payload.get("proposal") or {}
        self.notify(f"{proposal_id}: {proposal.get('status', decision)}", timeout=5)
        self._note = ""
        self.query_one("#note", Input).value = ""
        await self.action_refresh()

    async def action_approve(self) -> None:
        await self._decide("approve")

    async def action_reject(self) -> None:
        await self._decide("reject")

    async def action_rollback(self) -> None:
        await self._decide("rollback")


def main() -> int:
    parser = argparse.ArgumentParser(description="Harness terminal approval client")
    parser.add_argument(
        "--url",
        default=os.environ.get("HARNESS_UI_URL", "http://127.0.0.1:9220"),
        help="harness UI base URL",
    )
    parser.add_argument("--actor", default=os.environ.get("HARNESS_ACTOR", "tui-operator"))
    args = parser.parse_args()
    ApprovalsApp(args.url, actor=args.actor).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
