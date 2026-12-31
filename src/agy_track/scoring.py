from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .models import Conversation, ScoredConversation, TrackedEntry

NOISE_PATTERNS = [
    re.compile(r"^\s*![^\s]+"),  # shell one-liners like !pwd
    re.compile(r"^\s*/resume\b", re.IGNORECASE),
    re.compile(r"^\s*(exit|quit|bye|ciao|hi|hello|test|ping)\s*$", re.IGNORECASE),
]


@dataclass(slots=True)
class ScoringConfig:
    # Conversations updated within this window are protected from size/title penalties.
    recent_grace_hours: float = 48.0
    # Minimum score required for historical (non-recent) conversations to be suggested.
    historical_min_score: float = 35.0
    # Historical conversations with fewer steps than this are treated as noise unless pinned.
    historical_min_steps: int = 12
    # Maximum age (days) for historical suggestions unless pinned or very large.
    historical_max_age_days: float = 90.0


def _is_obvious_noise(conv: Conversation) -> bool:
    """Detect throwaway one-liner / accidental sessions."""
    if conv.pinned:
        return False
    if conv.step_count > 6:
        return False
    sample = (conv.preview or conv.title or "").strip()
    if not sample:
        return False
    return any(pat.match(sample) for pat in NOISE_PATTERNS)


def _activity_time(conv: Conversation) -> datetime:
    if conv.last_user_input_time is not None:
        return max(conv.last_modified_time, conv.last_user_input_time)
    return conv.last_modified_time


def score_conversation(
    conv: Conversation,
    entry: TrackedEntry | None = None,
    config: ScoringConfig | None = None,
    now: datetime | None = None,
) -> ScoredConversation:
    """Deterministically score and classify a conversation into kept / suggested / other."""
    cfg = config or ScoringConfig()
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    activity_dt = _activity_time(conv)
    age_hours = max(0.0, (now_dt - activity_dt).total_seconds() / 3600.0)
    age_days = age_hours / 24.0
    is_recent = age_hours <= cfg.recent_grace_hours

    # Explicit user decisions always win.
    if entry is not None:
        if entry.status == "kept":
            return ScoredConversation(
                conversation=conv,
                bucket="kept",
                score=1000.0 - min(age_days, 365.0) * 0.1,
                reasons=["conservata"],
                is_recent=is_recent,
                entry=entry,
            )
        if entry.status in ("ignored", "done"):
            return ScoredConversation(
                conversation=conv,
                bucket="other",
                score=0.0,
                reasons=[entry.status],
                is_recent=is_recent,
                entry=entry,
            )

    # Archived conversations go to other unless kept.
    if conv.archived:
        return ScoredConversation(
            conversation=conv,
            bucket="other",
            score=0.0,
            reasons=["archiviata"],
            is_recent=is_recent,
            entry=entry,
        )

    # Obvious one-liner noise (e.g. !pwd, /resume, exit) with very few steps.
    if _is_obvious_noise(conv):
        return ScoredConversation(
            conversation=conv,
            bucket="other",
            score=0.0,
            reasons=["rumore"],
            is_recent=is_recent,
            entry=entry,
        )

    reasons: list[str] = []
    score = 0.0

    # 1. Native pin / active state
    if conv.pinned:
        score += 60.0
        reasons.append("pinnata")
    if conv.is_running or conv.has_waiting_steps or conv.not_fully_idle:
        score += 25.0
        reasons.append("attiva")

    # 2. Recent grace window: do NOT penalize small size or missing title.
    if is_recent:
        recency_boost = 55.0 + max(0.0, (cfg.recent_grace_hours - age_hours) / cfg.recent_grace_hours) * 25.0
        score += recency_boost
        reasons.append("recente")
        if conv.step_count >= 15:
            score += min(20.0, math.log2(conv.step_count) * 3.0)
            reasons.append(f"{conv.step_count} step")
        return ScoredConversation(
            conversation=conv,
            bucket="suggested",
            score=round(score, 2),
            reasons=reasons,
            is_recent=True,
            entry=entry,
        )

    # 3. Historical regime: step_count, size, recency decay
    if conv.step_count < cfg.historical_min_steps and not conv.pinned:
        return ScoredConversation(
            conversation=conv,
            bucket="other",
            score=round(score, 2),
            reasons=["pochi step"],
            is_recent=False,
            entry=entry,
        )

    # Step depth (log scale so huge chats don't drown everything else)
    if conv.step_count > 0:
        step_points = min(40.0, math.log2(conv.step_count + 1) * 6.5)
        score += step_points
        if conv.step_count >= 30:
            reasons.append(f"{conv.step_count} step")

    # Size on disk (MB)
    size_mb = conv.size_bytes / (1024 * 1024)
    if size_mb >= 0.5:
        size_points = min(20.0, math.log2(size_mb + 1.0) * 8.0)
        score += size_points
        if size_mb >= 1.0:
            reasons.append(f"{size_mb:.1f} MB")

    # Has a meaningful title (only used as mild positive signal for historical items)
    if conv.title.strip():
        score += 5.0

    # Age decay: smooth half-life around 21 days
    decay = math.exp(-age_days / 30.0)
    score *= (0.35 + 0.65 * decay)

    if age_days <= 14:
        reasons.append(f"{int(age_days)}g fa")

    if age_days > cfg.historical_max_age_days and not conv.pinned and size_mb < 2.0:
        bucket = "other"
    elif score >= cfg.historical_min_score or conv.pinned:
        bucket = "suggested"
    else:
        bucket = "other"

    return ScoredConversation(
        conversation=conv,
        bucket=bucket,
        score=round(score, 2),
        reasons=reasons,
        is_recent=False,
        entry=entry,
    )


def _sort_rank(sc: ScoredConversation) -> int:
    if sc.bucket == "kept":
        return 0
    if sc.bucket == "suggested":
        return 1
    if sc.entry is not None:
        if sc.entry.status == "done":
            return 3
        if sc.entry.status == "ignored":
            return 4
    return 2


def score_all(
    conversations: list[Conversation],
    entries: dict[str, TrackedEntry],
    config: ScoringConfig | None = None,
    now: datetime | None = None,
) -> list[ScoredConversation]:
    """Score and sort: kept -> suggested -> other -> done -> ignored."""
    scored = [
        score_conversation(c, entries.get(c.conversation_id), config=config, now=now)
        for c in conversations
    ]
    scored.sort(
        key=lambda s: (
            _sort_rank(s),
            -s.score,
            -s.conversation.last_modified_time.timestamp(),
        )
    )
    return scored
