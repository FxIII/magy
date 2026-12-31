from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from agy_track.launcher import LaunchTarget, build_iterm2_applescript, build_resume_shell_command
from agy_track.models import Conversation, TrackedEntry
from agy_track.scoring import ScoringConfig, score_all, score_conversation
from agy_track.source import parse_timestamp, parse_workspace_uris
from agy_track.state import StateStore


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
