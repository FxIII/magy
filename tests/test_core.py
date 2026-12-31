from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agy_track.launcher import LaunchTarget, build_iterm2_applescript, build_resume_shell_command
from agy_track.models import AiAnalysis, Conversation, TrackedEntry
from agy_track.ollama import parse_analysis_json
from agy_track.scoring import ScoringConfig, score_all, score_conversation
from agy_track.source import load_conversation_excerpt, parse_timestamp, parse_workspace_uris
from agy_track.state import StateStore
from agy_track.tui import AgyTrackApp


def _make_conv(
    cid: str = "abc-123",
    title: str = "",
    preview: str = "",
    steps: int = 10,
    age_hours: float = 1.0,
    size_bytes: int = 100_000,
    pinned: bool = False,
    archived: bool = False,
    now: datetime | None = None,
) -> Conversation:
    ref = now or datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
    ts = ref - timedelta(hours=age_hours)
    return Conversation(
        conversation_id=cid,
        title=title,
        preview=preview,
        step_count=steps,
        last_modified_time=ts,
        last_user_input_time=ts,
        workspace_paths=["/Users/fmontagna/projects/demo"],
        status="CASCADE_RUN_STATUS_IDLE",
        non_top_level=False,
        pinned=pinned,
        archived=archived,
        size_bytes=size_bytes,
    )


def test_parse_workspace_uris_and_timestamps() -> None:
    uris = '["file:///Users/fmontagna/projects/my%20app"]'
    assert parse_workspace_uris(uris) == ["/Users/fmontagna/projects/my app"]
    assert parse_workspace_uris("") == []

    dt = parse_timestamp("2026-12-31 13:09:13.094652+00:00")
    assert dt is not None and dt.year == 2026
    assert parse_timestamp("0001-01-01 00:00:00+00:00") is None


def test_recent_small_untitled_conversation_is_suggested() -> None:
    now = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
    conv = _make_conv(title="", preview="devo fare un refactor", steps=2, age_hours=0.5, size_bytes=20_000, now=now)
    scored = score_conversation(conv, config=ScoringConfig(), now=now)
    assert scored.bucket == "suggested"
    assert scored.is_recent is True


def test_obvious_noise_is_filtered() -> None:
    now = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
    conv = _make_conv(title="", preview="!pwd", steps=2, age_hours=1.0, now=now)
    scored = score_conversation(conv, config=ScoringConfig(), now=now)
    assert scored.bucket == "other"


def test_historical_scoring_separates_rich_vs_tiny() -> None:
    now = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
    tiny_old = _make_conv(title="quick", steps=4, age_hours=24 * 10, size_bytes=120_000, now=now)
    rich_old = _make_conv(title="Auth refactor", steps=60, age_hours=24 * 10, size_bytes=2_000_000, now=now)

    assert score_conversation(tiny_old, now=now).bucket == "other"
    assert score_conversation(rich_old, now=now).bucket == "suggested"


def test_state_store_workspaces_and_entries(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    store = StateStore(state_file)
    assert store.workspaces[0].id == "default"

    ws = store.create_workspace("Lavoro")
    store.set_status("cid-1", "kept", workspace_id=ws.id)
    store.set_note("cid-1", "fermo ai test")
    store.set_title("cid-1", "Titolo Custom")

    reloaded = StateStore(state_file)
    assert reloaded.workspace_name(ws.id) == "Lavoro"
    assert reloaded.entries["cid-1"].status == "kept"
    assert reloaded.entries["cid-1"].note == "fermo ai test"
    assert reloaded.entries["cid-1"].custom_title == "Titolo Custom"
    assert reloaded.kept_ids_for_workspace(ws.id) == ["cid-1"]

    # Deleting workspace moves kept entries back to default
    assert reloaded.delete_workspace(ws.id) is True
    assert reloaded.entries["cid-1"].workspace_id == "default"

    # Undo restores deleted workspace and assignment
    assert reloaded.undo() is not None
    assert reloaded.get_workspace(ws.id) is not None
    assert reloaded.entries["cid-1"].workspace_id == ws.id
    assert reloaded.undo() is None


def test_score_all_ordering_done_above_ignored() -> None:
    now = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
    convs = [
        _make_conv(cid="ign", title="Ignorata", steps=50, age_hours=1, now=now),
        _make_conv(cid="done", title="Finita", steps=50, age_hours=1, now=now),
        _make_conv(cid="other", title="Vecchia piccola", steps=4, age_hours=24 * 20, now=now),
        _make_conv(cid="sugg", title="Recente", steps=20, age_hours=1, now=now),
        _make_conv(cid="kept", title="Conservata", steps=10, age_hours=24 * 5, now=now),
    ]
    entries = {
        "ign": TrackedEntry(status="ignored"),
        "done": TrackedEntry(status="done"),
        "kept": TrackedEntry(status="kept"),
    }
    ordered = [s.conversation.conversation_id for s in score_all(convs, entries, now=now)]
    assert ordered == ["kept", "sugg", "other", "done", "ign"]


def test_iterm2_applescript_generation() -> None:
    targets = [
        LaunchTarget(conversation_id="id-1", title='Fix "Auth"', cwd="/tmp/my dir"),
        LaunchTarget(conversation_id="id-2", title="UI polish", cwd=None),
    ]
    assert build_resume_shell_command(targets[0]) == "cd '/tmp/my dir' && agy --resume id-1"
    script = build_iterm2_applescript(targets, delay_seconds=0.5)
    assert 'tell application "iTerm2"' in script
    assert "create window with default profile" in script
    assert "create tab with default profile" in script
    assert 'set name to "Fix \\"Auth\\""' in script


def test_parse_analysis_json_handles_fences_and_think() -> None:
    raw = """<think>ragionamento interno</think>
```json
{
  "title": "Build Docker ESP-IDF 5.5.7",
  "goal": "Compilare il firmware in container",
  "status": "Immagine Docker pronta e build ok",
  "next_step": "Testare flash su board",
  "suggested_status": "keep"
}
```"""
    parsed = parse_analysis_json(raw)
    assert parsed["title"] == "Build Docker ESP-IDF 5.5.7"
    assert parsed["suggested_status"] == "keep"
    assert "Testare flash" in parsed["next_step"]


def test_state_store_persists_ai_cache(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    store = StateStore(state_file)
    analysis = AiAnalysis(
        title="Refactor Auth",
        goal="Pulire middleware JWT",
        status="Test passati",
        next_step="Nessuno (attività conclusa)",
        suggested_status="done",
        model="qwen3.5:9b",
        analyzed_step_count=42,
        analyzed_at="2026-12-31T15:00:00+00:00",
    )
    store.set_ai_analysis("cid-ai", analysis)
    assert "cid-ai" not in store.entries

    reloaded = StateStore(state_file)
    loaded = reloaded.get_ai_analysis("cid-ai")
    assert loaded is not None
    assert loaded.title == "Refactor Auth"
    assert loaded.analyzed_step_count == 42
    assert loaded.suggested_status == "done"


def test_load_conversation_excerpt_and_tui_ai_flow(tmp_path: Path) -> None:
    agy_dir = tmp_path / "agy"
    agy_dir.mkdir()
    db_path = agy_dir / "conversation_summaries.db"
    con = sqlite3.connect(db_path)
    con.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT,
            title TEXT,
            preview TEXT,
            step_count INTEGER,
            last_modified_time TEXT,
            last_user_input_time TEXT,
            workspace_uris TEXT,
            status TEXT,
            non_top_level INTEGER,
            pinned INTEGER,
            has_waiting_steps INTEGER,
            not_fully_idle INTEGER
        )
        """
    )
    con.execute(
        """
        CREATE TABLE conversations_fts (
            conversation_id TEXT,
            chunk_index INTEGER,
            user_body TEXT,
            agent_body TEXT,
            archived INTEGER
        )
        """
    )
    con.execute(
        """
        INSERT INTO conversation_summaries VALUES (
            'cid-test-1', 'Titolo fuorviante', 'primo prompt', 25,
            '2026-12-31 14:00:00+00:00', '2026-12-31 14:00:00+00:00',
            '["file:///tmp/demo"]', 'CASCADE_RUN_STATUS_IDLE', 0, 0, 0, 0
        )
        """
    )
    con.execute(
        "INSERT INTO conversations_fts VALUES ('cid-test-1', 0, 'avvia docker build', 'ho compilato ESP-IDF', 0)"
    )
    con.commit()
    con.close()

    excerpt = load_conversation_excerpt("cid-test-1", agy_dir=agy_dir)
    assert "avvia docker build" in excerpt
    assert "ho compilato ESP-IDF" in excerpt

    def fake_analyzer(conv: Conversation, **_kwargs: object) -> AiAnalysis:
        return AiAnalysis(
            title="Build Docker ESP-IDF",
            goal="Compilare firmware",
            status="Build verde",
            next_step="Flash su scheda",
            suggested_status="keep",
            model="qwen3.5:9b",
            analyzed_step_count=conv.step_count,
            analyzed_at="2026-12-31T15:00:00+00:00",
        )

    state_file = tmp_path / "state.json"

    async def _run_tui() -> None:
        app = AgyTrackApp(agy_dir=agy_dir, state_path=state_file, analyzer=fake_analyzer)
        async with app.run_test() as pilot:
            await pilot.press("a")
            await app.workers.wait_for_complete()
            await pilot.pause()

            cached = app.store.get_ai_analysis("cid-test-1")
            assert cached is not None
            assert cached.title == "Build Docker ESP-IDF"

            # Apply AI title with Shift+A, then undo with u
            await pilot.press("A")
            await pilot.pause()
            assert app.store.entries["cid-test-1"].custom_title == "Build Docker ESP-IDF"

            await pilot.press("u")
            await pilot.pause()
            assert "cid-test-1" not in app.store.entries

            # Clear AI analysis with x, then restore it with u
            await pilot.press("x")
            await pilot.pause()
            assert app.store.get_ai_analysis("cid-test-1") is None

            await pilot.press("u")
            await pilot.pause()
            assert app.store.get_ai_analysis("cid-test-1") is not None

    asyncio.run(_run_tui())
