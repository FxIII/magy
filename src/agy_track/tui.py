from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from rich.markup import escape as rich_escape
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    Static,
)

from .launcher import LaunchTarget, open_workspace_in_iterm2, resolve_cwd
from .models import AiAnalysis, ScoredConversation, Workspace
from .ollama import DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, OllamaError, analyze_conversation
from .scoring import ScoringConfig, score_all
from .source import DEFAULT_AGY_DIR, load_conversations, search_fts_conversation_ids
from .state import DEFAULT_STATE_PATH, StateStore


def _effective_title(sc: ScoredConversation) -> str:
    if sc.entry and sc.entry.custom_title.strip():
        return sc.entry.custom_title.strip()
    return sc.conversation.display_title


def _format_age(dt: datetime, now: datetime | None = None) -> str:
    ref = now or datetime.now(timezone.utc)
    delta = max(0.0, (ref - dt).total_seconds())
    if delta < 60:
        return "ora"
    if delta < 3600:
        return f"{int(delta // 60)}m fa"
    if delta < 86400:
        return f"{int(delta // 3600)}h fa"
    days = int(delta // 86400)
    if days < 30:
        return f"{days}g fa"
    return dt.astimezone().strftime("%Y-%m-%d")


def _short_cwd(path: str | None) -> str:
    if not path:
        return "—"
    home = str(Path.home())
    if path.startswith(home):
        path = "~" + path[len(home) :]
    parts = Path(path).parts
    if len(parts) > 3:
        return str(Path("…", *parts[-2:]))
    return path


class TextPromptModal(ModalScreen[str | None]):
    """Simple single-line text input modal."""

    CSS = """
    TextPromptModal {
        align: center middle;
    }
    #prompt-box {
        width: 64;
        height: auto;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    #prompt-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #prompt-hint {
        color: $text-muted;
        margin-top: 1;
    }
    """

    def __init__(self, title: str, initial: str = "", placeholder: str = "") -> None:
        super().__init__()
        self._title = title
        self._initial = initial
        self._placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt-box"):
            yield Label(self._title, id="prompt-title")
            yield Input(value=self._initial, placeholder=self._placeholder, id="prompt-input")
            yield Static("Enter: conferma  ·  Esc: annulla", id="prompt-hint")

    def on_mount(self) -> None:
        inp = self.query_one("#prompt-input", Input)
        inp.focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)


class WorkspacePickerModal(ModalScreen[str | None]):
    """Arrow-key modal picker opened by `k` + `Space`."""

    CSS = """
    WorkspacePickerModal {
        align: center middle;
    }
    #picker-box {
        width: 56;
        max-height: 20;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    #picker-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #picker-list {
        height: auto;
        max-height: 12;
        border: solid $panel;
    }
    #picker-hint {
        color: $text-muted;
        margin-top: 1;
    }
    """

    def __init__(self, workspaces: list[Workspace], counts: dict[str, int]) -> None:
        super().__init__()
        self._workspaces = workspaces
        self._counts = counts

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-box"):
            yield Label("Scegli workspace (Keep)", id="picker-title")
            items = [
                ListItem(
                    Label(f"[{idx}] {ws.name}  ({self._counts.get(ws.id, 0)})"),
                    name=ws.id,
                )
                for idx, ws in enumerate(self._workspaces)
            ]
            yield ListView(*items, id="picker-list")
            yield Static("↑/↓ + Enter: seleziona  ·  Esc: annulla", id="picker-hint")

    def on_mount(self) -> None:
        lv = self.query_one("#picker-list", ListView)
        lv.focus()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        ws_id = event.item.name
        self.dismiss(ws_id)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)


class AgyTrackApp(App[LaunchTarget | None]):
    """Textual TUI for tracking, triaging, and resuming agy sessions & iTerm2 workspaces."""

    TITLE = "magy"
    SUB_TITLE = "Antigravity Sessioni & Workspace"

    CSS = """
    Screen {
        layout: vertical;
    }
    #topbar {
        height: 3;
        padding: 0 1;
        align-vertical: middle;
        background: $panel;
    }
    #mode-tabs {
        width: auto;
        padding: 0 1;
        content-align: left middle;
    }
    #search-input {
        width: 1fr;
        margin-left: 1;
    }
    #filter-badge {
        width: auto;
        padding: 0 1;
        color: $text-muted;
        content-align: right middle;
    }
    #main-area {
        height: 1fr;
    }
    #sessions-pane {
        height: 1fr;
    }
    #sessions-table {
        height: 1fr;
    }
    #session-detail {
        height: auto;
        min-height: 5;
        max-height: 12;
        border-top: solid $panel;
        padding: 0 1;
        background: $surface;
    }
    #workspaces-pane {
        height: 1fr;
    }
    #ws-left {
        width: 38;
        border-right: solid $panel;
    }
    #ws-right {
        width: 1fr;
    }
    #ws-table, #ws-sessions-table {
        height: 1fr;
    }
    #ws-hint {
        height: 2;
        padding: 0 1;
        color: $text-muted;
        border-top: solid $panel;
    }
    #chord-bar {
        height: 1;
        padding: 0 1;
        background: $accent-darken-2;
        color: $text;
        display: none;
    }
    #chord-bar.visible {
        display: block;
    }
    .hidden {
        display: none;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Esci"),
        Binding("u", "undo_last", "Annulla"),
        Binding("r", "refresh_data", "Ricarica"),
    ]

    def __init__(
        self,
        agy_dir: Path = DEFAULT_AGY_DIR,
        state_path: Path = DEFAULT_STATE_PATH,
        config: ScoringConfig | None = None,
        initial_cid: str | None = None,
        ollama_model: str = DEFAULT_OLLAMA_MODEL,
        ollama_url: str = DEFAULT_OLLAMA_URL,
        analyzer: Callable[..., AiAnalysis] | None = None,
    ) -> None:
        super().__init__()
        self.agy_dir = agy_dir
        self.store = StateStore(state_path)
        self.config = config or ScoringConfig()
        self._initial_cid = initial_cid
        self.ollama_model = ollama_model
        self.ollama_url = ollama_url
        self._analyzer = analyzer

        self.active_view: str = "sessions"  # "sessions" | "workspaces"
        self.show_all: bool = True
        self.search_query: str = ""
        self.pending_keep: bool = False
        self._ai_in_progress: set[str] = set()

        self.all_scored: list[ScoredConversation] = []
        self.visible_sessions: list[ScoredConversation] = []
        self.by_id: dict[str, ScoredConversation] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="topbar"):
            yield Static("", id="mode-tabs")
            yield Input(placeholder="/ cerca per titolo, cartella o testo...", id="search-input")
            yield Static("", id="filter-badge")

        with Vertical(id="main-area"):
            with Vertical(id="sessions-pane"):
                yield DataTable(id="sessions-table", cursor_type="row")
                yield Static("", id="session-detail")

            with Horizontal(id="workspaces-pane", classes="hidden"):
                with Vertical(id="ws-left"):
                    yield DataTable(id="ws-table", cursor_type="row")
                    yield Static("Enter: apri iTerm2  ·  c: nuovo  e: rinomina  x: elimina", id="ws-hint")
                with Vertical(id="ws-right"):
                    yield DataTable(id="ws-sessions-table", cursor_type="row")

        yield Static("", id="chord-bar")
        yield Footer()

    def on_mount(self) -> None:
        st = self.query_one("#sessions-table", DataTable)
        st.add_columns("Stato", "WS", "Titolo", "Cartella", "Step", "Agg.", "Info")

        wt = self.query_one("#ws-table", DataTable)
        wt.add_columns("#", "Workspace", "Sess.")

        wst = self.query_one("#ws-sessions-table", DataTable)
        wst.add_columns("Titolo", "Cartella", "Nota", "Stato")

        self._reload_conversations(preserve_cid=self._initial_cid)
        self._initial_cid = None
        self._update_mode_ui()
        st.focus()

    # ------------------------------------------------------------------
    # Data loading & rendering
    # ------------------------------------------------------------------

    def _reload_conversations(self, preserve_cid: str | None = None) -> None:
        convs = load_conversations(self.agy_dir)
        self.all_scored = score_all(convs, self.store.entries, config=self.config)
        self.by_id = {s.conversation.conversation_id: s for s in self.all_scored}
        self._render_sessions_table(preserve_cid=preserve_cid)
        self._render_workspaces_tables()

    def _workspace_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {w.id: 0 for w in self.store.workspaces}
        for entry in self.store.entries.values():
            if entry.status == "kept":
                counts[entry.workspace_id] = counts.get(entry.workspace_id, 0) + 1
        return counts

    def _filtered_sessions(self) -> list[ScoredConversation]:
        query = self.search_query.strip()
        if query:
            q_lower = query.lower()
            fts_ids = search_fts_conversation_ids(query, self.agy_dir)
            matched: list[ScoredConversation] = []
            for sc in self.all_scored:
                c = sc.conversation
                note = sc.entry.note.lower() if sc.entry else ""
                ws_name = (
                    self.store.workspace_name(sc.entry.workspace_id).lower()
                    if sc.entry
                    else ""
                )
                ai = self.store.get_ai_analysis(c.conversation_id)
                ai_blob = (
                    f"{ai.title} {ai.goal} {ai.status} {ai.next_step}".lower()
                    if ai
                    else ""
                )
                in_meta = (
                    q_lower in _effective_title(sc).lower()
                    or q_lower in c.display_title.lower()
                    or q_lower in (c.primary_cwd or "").lower()
                    or q_lower in note
                    or q_lower in ws_name
                    or q_lower in ai_blob
                    or q_lower in c.conversation_id.lower()
                )
                if in_meta or c.conversation_id in fts_ids:
                    matched.append(sc)
            return matched

        if self.show_all:
            return list(self.all_scored)
        return [s for s in self.all_scored if s.bucket in ("kept", "suggested")]

    def _render_sessions_table(self, preserve_cid: str | None = None) -> None:
        table = self.query_one("#sessions-table", DataTable)
        prev_row = max(0, table.cursor_row)
        prev_scroll_y = table.scroll_y

        self.visible_sessions = self._filtered_sessions()
        with self.batch_update():
            table.clear()

            now = datetime.now(timezone.utc)
            found_row: int | None = None
            for idx, sc in enumerate(self.visible_sessions):
                c = sc.conversation
                if preserve_cid and c.conversation_id == preserve_cid:
                    found_row = idx

                if sc.bucket == "kept":
                    st_label = "★ KEEP"
                elif sc.bucket == "suggested":
                    st_label = "● NEW" if sc.is_recent else "○ SUGG"
                else:
                    st_label = f"· {sc.entry.status}" if sc.entry else "· alt"

                if sc.entry and sc.entry.status == "kept":
                    ws_idx = self.store.workspace_index(sc.entry.workspace_id)
                    ws_name = self.store.workspace_name(sc.entry.workspace_id)
                    ws_label = f"[{ws_idx}] {ws_name[:12]}" if ws_idx is not None else ws_name[:14]
                else:
                    ws_label = "—"

                title = _effective_title(sc)[:46]
                if sc.entry and sc.entry.note:
                    title = f"{title}  📝"

                info_parts = list(sc.reasons[:2])
                if c.is_running:
                    info_parts.insert(0, "RUN")
                if c.conversation_id in self._ai_in_progress:
                    info_parts.insert(0, "AI…")
                else:
                    ai = self.store.get_ai_analysis(c.conversation_id)
                    if ai is not None:
                        stale = c.step_count > ai.analyzed_step_count
                        info_parts.insert(0, "AI*" if stale else "AI")
                info = " · ".join(info_parts)

                table.add_row(
                    st_label,
                    ws_label,
                    title,
                    _short_cwd(resolve_cwd(c, sc.entry)),
                    str(c.step_count),
                    _format_age(c.last_modified_time, now),
                    info,
                    key=c.conversation_id,
                )

            if self.visible_sessions:
                target_row = found_row if found_row is not None else min(prev_row, len(self.visible_sessions) - 1)
                table.move_cursor(row=target_row, animate=False, scroll=(found_row is not None))
                if found_row is None:
                    table.scroll_to(y=prev_scroll_y, animate=False, immediate=True)
                    self.call_after_refresh(table.scroll_to, y=prev_scroll_y, animate=False, immediate=True)

            kept_n = sum(1 for s in self.all_scored if s.bucket == "kept")
            sugg_n = sum(1 for s in self.all_scored if s.bucket == "suggested")
            mode_lbl = "TUTTE" if self.show_all else "ATTIVE+SUGG"
            self.query_one("#filter-badge", Static).update(
                f"[{mode_lbl}] ★{kept_n}  ●{sugg_n}  tot:{len(self.all_scored)}"
            )
            self._update_session_detail()

    def _update_session_detail(self) -> None:
        detail = self.query_one("#session-detail", Static)
        sc = self._selected_session()
        if sc is None:
            detail.update("Nessuna conversazione selezionata. Premi [f] per cambiare filtro o [/] per cercare.")
            return
        c = sc.conversation
        cwd = resolve_cwd(c, sc.entry) or "(nessuna cartella rilevata)"
        note = sc.entry.note if sc.entry and sc.entry.note else "—"
        size_kb = c.size_bytes / 1024.0
        size_str = f"{size_kb / 1024:.1f} MB" if size_kb >= 1024 else f"{size_kb:.0f} KB"
        eff_title = rich_escape(_effective_title(sc))

        lines = [
            f"[b]{eff_title}[/b]  ({c.conversation_id[:8]} · {c.step_count} step · {size_str})",
            f"Cartella: {rich_escape(cwd)}   |   Nota: {rich_escape(note)}",
        ]

        if c.conversation_id in self._ai_in_progress:
            lines.append(f"[cyan]AI: analisi con {rich_escape(self.ollama_model)} in corso...[/cyan]")
        else:
            ai = self.store.get_ai_analysis(c.conversation_id)
            if ai is not None:
                model_lbl = rich_escape(ai.model or self.ollama_model)
                stale_lbl = " [yellow](aggiornabile: premi a)[/yellow]" if c.step_count > ai.analyzed_step_count else ""
                sugg_lbl = f"  ·  Suggerimento: [b]{rich_escape(ai.suggested_status)}[/b]" if ai.suggested_status else ""
                lines.append(
                    f"[cyan]AI ({model_lbl})[/cyan]{stale_lbl}: "
                    f"Titolo: [b]{rich_escape(ai.title)}[/b] [dim][A applica][/dim]{sugg_lbl}"
                )
                if ai.goal:
                    lines.append(f"  Obiettivo: {rich_escape(ai.goal)}")
                if ai.status:
                    lines.append(f"  Stato:     {rich_escape(ai.status)}")
                if ai.next_step:
                    lines.append(f"  Aperto:    {rich_escape(ai.next_step)}")

        lines.append(
            "[dim]Enter: resume · kk/k0-9/k+Spazio: keep · a: AI · A: applica titolo · x: rimuovi AI · e: rinomina · i: ignora · d: done · u: annulla · n: nota · f: filtro · Tab: ws[/dim]"
        )
        detail.update("\n".join(lines))

    def _render_workspaces_tables(self, preserve_ws_id: str | None = None) -> None:
        wt = self.query_one("#ws-table", DataTable)
        prev_ws = preserve_ws_id
        if prev_ws is None:
            ws = self._selected_workspace()
            if ws:
                prev_ws = ws.id

        counts = self._workspace_counts()
        wt.clear()
        target_row = 0
        for idx, ws in enumerate(self.store.workspaces):
            if prev_ws and ws.id == prev_ws:
                target_row = idx
            wt.add_row(str(idx), ws.name, str(counts.get(ws.id, 0)), key=ws.id)

        if self.store.workspaces:
            wt.move_cursor(row=min(target_row, len(self.store.workspaces) - 1))
        self._render_workspace_sessions()

    def _render_workspace_sessions(self) -> None:
        wst = self.query_one("#ws-sessions-table", DataTable)
        wst.clear()
        ws = self._selected_workspace()
        if ws is None:
            return
        for cid in self.store.kept_ids_for_workspace(ws.id):
            sc = self.by_id.get(cid)
            if sc is None:
                continue
            c = sc.conversation
            note = sc.entry.note if sc.entry else ""
            st = "RUNNING" if c.is_running else "idle"
            wst.add_row(
                _effective_title(sc)[:42],
                _short_cwd(resolve_cwd(c, sc.entry)),
                note[:30] if note else "—",
                st,
                key=cid,
            )

    def _update_mode_ui(self) -> None:
        tabs = self.query_one("#mode-tabs", Static)
        s_pane = self.query_one("#sessions-pane")
        w_pane = self.query_one("#workspaces-pane")

        if self.active_view == "sessions":
            tabs.update("[b reverse] 1 Sessioni [/b reverse]  [dim]2 Workspace (Tab)[/dim]")
            s_pane.remove_class("hidden")
            w_pane.add_class("hidden")
            self.query_one("#sessions-table", DataTable).focus()
        else:
            tabs.update("[dim]1 Sessioni (Tab)[/dim]  [b reverse] 2 Workspace [/b reverse]")
            s_pane.add_class("hidden")
            w_pane.remove_class("hidden")
            self._render_workspaces_tables()
            self.query_one("#ws-table", DataTable).focus()

    # ------------------------------------------------------------------
    # Selection helpers
    # ------------------------------------------------------------------

    def _selected_session(self) -> ScoredConversation | None:
        if not self.visible_sessions:
            return None
        table = self.query_one("#sessions-table", DataTable)
        row_idx = table.cursor_row
        if 0 <= row_idx < len(self.visible_sessions):
            return self.visible_sessions[row_idx]
        return None

    def _selected_workspace(self) -> Workspace | None:
        if not self.store.workspaces:
            return None
        table = self.query_one("#ws-table", DataTable)
        row_idx = table.cursor_row
        if 0 <= row_idx < len(self.store.workspaces):
            return self.store.workspaces[row_idx]
        return None

    # ------------------------------------------------------------------
    # Chord UI (`k` -> `k` | `0..9` | `Space`)
    # ------------------------------------------------------------------

    def _enter_keep_chord(self) -> None:
        self.pending_keep = True
        parts = ["[b]KEEP →[/b]", "[k] Default"]
        for idx, ws in enumerate(self.store.workspaces[:10]):
            parts.append(f"[{idx}] {ws.name[:12]}")
        parts.append("[Spazio] Elenco")
        parts.append("[Esc] Annulla")
        bar = self.query_one("#chord-bar", Static)
        bar.update("  ".join(parts))
        bar.add_class("visible")

    def _exit_keep_chord(self) -> None:
        self.pending_keep = False
        bar = self.query_one("#chord-bar", Static)
        bar.remove_class("visible")
        bar.update("")

    def _apply_keep(self, workspace_id: str) -> None:
        sc = self._selected_session()
        if sc is None:
            return
        self.store.set_status(sc.conversation.conversation_id, "kept", workspace_id=workspace_id)
        ws_name = self.store.workspace_name(workspace_id)
        self.notify(f"Conservata in '{ws_name}': {sc.conversation.display_title[:40]}")
        self._reload_conversations()

    # ------------------------------------------------------------------
    # Events & Keyboard handling
    # ------------------------------------------------------------------

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "sessions-table":
            self._update_session_detail()
        elif event.data_table.id == "ws-table":
            self._render_workspace_sessions()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "sessions-table":
            self._launch_selected_session()
        elif event.data_table.id == "ws-table":
            self._launch_selected_workspace(skip_running=True)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search-input":
            self.search_query = event.value
            self._render_sessions_table()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "search-input":
            self.query_one("#sessions-table", DataTable).focus()

    def on_key(self, event: events.Key) -> None:
        # Ignore shortcuts while typing in search input (except Esc)
        search_inp = self.query_one("#search-input", Input)
        if self.focused is search_inp:
            if event.key == "escape":
                event.stop()
                if search_inp.value:
                    search_inp.value = ""
                    self.search_query = ""
                    self._render_sessions_table()
                self.query_one("#sessions-table", DataTable).focus()
            return

        # Handle second key of `k` chord
        if self.pending_keep:
            event.stop()
            key = event.key
            self._exit_keep_chord()
            if key == "escape":
                return
            if key == "k":
                self._apply_keep("default")
                return
            if key == "space":
                self.push_screen(
                    WorkspacePickerModal(self.store.workspaces, self._workspace_counts()),
                    callback=lambda ws_id: self._apply_keep(ws_id) if ws_id else None,
                )
                return
            if len(key) == 1 and key.isdigit():
                ws = self.store.workspace_by_index(int(key))
                if ws is not None:
                    self._apply_keep(ws.id)
                else:
                    self.notify(f"Nessun workspace all'indice {key}", severity="warning")
                return
            return

        # Global Tab switches between Sessions and Workspaces
        if event.key == "tab":
            event.stop()
            self.active_view = "workspaces" if self.active_view == "sessions" else "sessions"
            self._update_mode_ui()
            return

        if self.active_view == "sessions":
            self._handle_sessions_key(event)
        else:
            self._handle_workspaces_key(event)

    def _handle_sessions_key(self, event: events.Key) -> None:
        key = event.key
        if key == "k":
            event.stop()
            if self._selected_session() is not None:
                self._enter_keep_chord()
        elif key == "i":
            event.stop()
            sc = self._selected_session()
            if sc:
                self.store.set_status(sc.conversation.conversation_id, "ignored")
                self.notify(f"Ignorata: {sc.conversation.display_title[:40]}")
                self._reload_conversations()
        elif key == "d":
            event.stop()
            sc = self._selected_session()
            if sc:
                self.store.set_status(sc.conversation.conversation_id, "done")
                self.notify(f"Completata: {sc.conversation.display_title[:40]}")
                self._reload_conversations()
        elif key == "U":
            event.stop()
            sc = self._selected_session()
            if sc:
                self.store.untrack(sc.conversation.conversation_id)
                self.notify("Rimossa dallo stato salvato")
                self._reload_conversations()
        elif key == "e":
            event.stop()
            sc = self._selected_session()
            if sc:
                cid = sc.conversation.conversation_id
                current_title = _effective_title(sc)
                self.push_screen(
                    TextPromptModal(
                        "Rinomina sessione (vuoto = titolo originale)",
                        initial=current_title,
                        placeholder="es. UIFlow2 Docker Build (ESP-IDF 5.5.7)",
                    ),
                    callback=lambda val: self._on_title_saved(cid, val),
                )
        elif key == "n":
            event.stop()
            sc = self._selected_session()
            if sc:
                current_note = sc.entry.note if sc.entry else ""
                cid = sc.conversation.conversation_id
                self.push_screen(
                    TextPromptModal(
                        "Nota rapida (es. dove eri rimasto)",
                        initial=current_note,
                        placeholder="es. fermo al bug sul login",
                    ),
                    callback=lambda val: self._on_note_saved(cid, val),
                )
        elif key == "slash":
            event.stop()
            self.query_one("#search-input", Input).focus()
        elif key == "f":
            event.stop()
            self.show_all = not self.show_all
            self._render_sessions_table()
        elif key == "a":
            event.stop()
            self._trigger_ai_analysis()
        elif key == "A":
            event.stop()
            self._apply_ai_title()
        elif key == "x":
            event.stop()
            self._clear_ai_analysis()

    def _handle_workspaces_key(self, event: events.Key) -> None:
        key = event.key
        if key == "c":
            event.stop()
            self.push_screen(
                TextPromptModal("Nuovo workspace", placeholder="es. Lavoro, Side Project..."),
                callback=self._on_workspace_created,
            )
        elif key == "e":
            event.stop()
            ws = self._selected_workspace()
            if ws:
                self.push_screen(
                    TextPromptModal("Rinomina workspace", initial=ws.name),
                    callback=lambda val: self._on_workspace_renamed(ws.id, val),
                )
        elif key == "x":
            event.stop()
            ws = self._selected_workspace()
            if ws is None:
                return
            if ws.id == "default":
                self.notify("Il workspace Default non può essere eliminato", severity="warning")
                return
            self.store.delete_workspace(ws.id)
            self.notify(f"Workspace '{ws.name}' eliminato (sessioni spostate in Default)")
            self._reload_conversations()
        elif key == "O":
            event.stop()
            self._launch_selected_workspace(skip_running=False)

    # ------------------------------------------------------------------
    # Callbacks & Launch actions
    # ------------------------------------------------------------------

    def _on_title_saved(self, cid: str, value: str | None) -> None:
        if value is None:
            return
        self.store.set_title(cid, value)
        msg = "Titolo aggiornato" if value.strip() else "Titolo ripristinato all'originale"
        self.notify(msg)
        self._reload_conversations()

    def _on_note_saved(self, cid: str, value: str | None) -> None:
        if value is None:
            return
        self.store.set_note(cid, value)
        self.notify("Nota salvata")
        self._reload_conversations()

    def _trigger_ai_analysis(self) -> None:
        sc = self._selected_session()
        if sc is None:
            return
        conv = sc.conversation
        cid = conv.conversation_id
        if cid in self._ai_in_progress:
            self.notify("Analisi AI già in corso per questa sessione")
            return

        self._ai_in_progress.add(cid)
        self._render_sessions_table()
        self.notify(f"Analisi con {self.ollama_model} avviata...")

        analyzer = self._analyzer or analyze_conversation

        def _worker() -> None:
            try:
                result = analyzer(
                    conv,
                    agy_dir=self.agy_dir,
                    model=self.ollama_model,
                    base_url=self.ollama_url,
                )
            except OllamaError as exc:
                self.call_from_thread(self._on_ai_done, cid, None, str(exc))
                return
            except Exception as exc:  # pragma: no cover - defensive
                self.call_from_thread(self._on_ai_done, cid, None, f"Errore imprevisto AI: {exc}")
                return
            self.call_from_thread(self._on_ai_done, cid, result, None)

        self.run_worker(_worker, thread=True, exclusive=False)

    def _on_ai_done(
        self,
        cid: str,
        analysis: AiAnalysis | None,
        error_msg: str | None,
    ) -> None:
        self._ai_in_progress.discard(cid)
        if error_msg is not None or analysis is None:
            self.notify(error_msg or "Analisi AI fallita", severity="error")
            self._render_sessions_table()
            return
        self.store.set_ai_analysis(cid, analysis)
        self.notify(f"AI pronta: {analysis.title[:48]}")
        self._render_sessions_table()

    def _apply_ai_title(self) -> None:
        sc = self._selected_session()
        if sc is None:
            return
        cid = sc.conversation.conversation_id
        ai = self.store.get_ai_analysis(cid)
        if ai is None or not ai.title.strip():
            self.notify("Nessun titolo AI disponibile: premi 'a' per analizzare prima", severity="warning")
            return
        self.store.set_title(cid, ai.title)
        self.notify(f"Titolo AI applicato: {ai.title[:48]}")
        self._reload_conversations()

    def _clear_ai_analysis(self) -> None:
        sc = self._selected_session()
        if sc is None:
            return
        cid = sc.conversation.conversation_id
        if self.store.clear_ai_analysis(cid):
            self.notify("Analisi AI rimossa")
            self._render_sessions_table()
        else:
            self.notify("Nessuna analisi AI da rimuovere", severity="warning")

    def _on_workspace_created(self, value: str | None) -> None:
        if not value or not value.strip():
            return
        ws = self.store.create_workspace(value)
        self.notify(f"Workspace creato: {ws.name}")
        self._render_workspaces_tables(preserve_ws_id=ws.id)

    def _on_workspace_renamed(self, ws_id: str, value: str | None) -> None:
        if not value or not value.strip():
            return
        if self.store.rename_workspace(ws_id, value):
            self.notify(f"Workspace rinominato in '{value.strip()}'")
            self._reload_conversations()

    def _launch_selected_session(self) -> None:
        sc = self._selected_session()
        if sc is None:
            return
        c = sc.conversation
        target = LaunchTarget(
            conversation_id=c.conversation_id,
            title=_effective_title(sc),
            cwd=resolve_cwd(c, sc.entry),
            is_running=c.is_running,
        )
        self.exit(target)

    def _launch_selected_workspace(self, *, skip_running: bool = True) -> None:
        ws = self._selected_workspace()
        if ws is None:
            return
        targets: list[LaunchTarget] = []
        for cid in self.store.kept_ids_for_workspace(ws.id):
            sc = self.by_id.get(cid)
            if sc is None:
                continue
            c = sc.conversation
            targets.append(
                LaunchTarget(
                    conversation_id=c.conversation_id,
                    title=_effective_title(sc),
                    cwd=resolve_cwd(c, sc.entry),
                    is_running=c.is_running,
                )
            )
        if not targets:
            self.notify(f"Il workspace '{ws.name}' non ha sessioni conservate", severity="warning")
            return

        opened, skipped, err = open_workspace_in_iterm2(targets, skip_running=skip_running)
        if err:
            self.notify(f"Errore iTerm2: {err}", severity="error")
        elif opened == 0 and skipped > 0:
            self.notify(
                f"Tutte le {skipped} sessioni risultano già RUNNING (premi Shift+O per forzare)",
                severity="warning",
            )
        else:
            extra = f" ({skipped} già running saltate)" if skipped else ""
            self.notify(f"Aperto '{ws.name}' in iTerm2: {opened} tab{extra}")

    def action_undo_last(self) -> None:
        label = self.store.undo()
        if label is None:
            self.notify("Nessuna operazione da annullare", severity="warning")
            return
        self._reload_conversations()
        self.notify(f"Annullata: {label}")

    def action_refresh_data(self) -> None:
        self._reload_conversations()
        self.notify("Dati aggiornati")
