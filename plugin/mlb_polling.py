"""MLB adapter for the reusable shared polling manager."""
from __future__ import annotations

from loguru import logger as log

from .mlb_client import ScoreSnapshot, TEAM_BY_ID, fetch_schedule_games_bulk
from .shared_polling import SharedPollingManager
from .sports_models import SportSnapshot, SportTeamUpdate


def _inning_text(s: ScoreSnapshot) -> str:
    if s.inning is None:
        return "LIVE"
    state = (s.inning_state or "").lower()
    if state.startswith("top"):
        prefix = "TOP"
    elif state.startswith("bottom"):
        prefix = "BOT"
    elif state.startswith("middle"):
        prefix = "MID"
    elif state.startswith("end"):
        prefix = "END"
    else:
        prefix = "IN"
    return f"{prefix} {s.inning}"


def _normalize(snapshot: ScoreSnapshot) -> SportSnapshot:
    team = TEAM_BY_ID[snapshot.selected_team_id]
    if snapshot.phase == "live":
        status_text = _inning_text(snapshot)
    elif snapshot.phase == "final":
        status_text = "FINAL"
    elif snapshot.phase == "delayed":
        status_text = "DELAYED"
    elif snapshot.phase == "postponed":
        status_text = "POSTPONED"
    else:
        status_text = None
    return SportSnapshot(
        sport_id="mlb",
        selected_team_key=str(snapshot.selected_team_id),
        selected_abbr=snapshot.selected_abbr,
        opponent_abbr=snapshot.opponent_abbr,
        selected_score=snapshot.selected_score,
        opponent_score=snapshot.opponent_score,
        phase=snapshot.phase,
        detail=snapshot.detail,
        is_home=snapshot.is_home,
        status_text=status_text,
        start_time=snapshot.start_time,
        start_date=snapshot.start_date,
        event_id=str(snapshot.game_pk) if snapshot.game_pk is not None else None,
        event_url=snapshot.gameday_url,
        team_url=team.site_url,
        logo_url=None,
        game_number=snapshot.game_number,
        game_count=snapshot.game_count,
        stale=snapshot.stale,
    )


def _fetch_league(_requested_team_ids: set[int]) -> dict[int, SportTeamUpdate]:
    parsed = fetch_schedule_games_bulk(team_ids=set(TEAM_BY_ID))
    updates: dict[int, SportTeamUpdate] = {}
    for team_id, (snapshots, preferred_game_pk) in parsed.items():
        normalized = tuple(_normalize(snapshot) for snapshot in snapshots)
        updates[team_id] = SportTeamUpdate(
            snapshots=normalized,
            preferred_event_id=str(preferred_game_pk) if preferred_game_pk is not None else None,
        )
    return updates


def _classify(update: SportTeamUpdate) -> str:
    if any(snapshot.phase in {"live", "delayed"} for snapshot in update.snapshots):
        return "live"
    if update.snapshots and all(snapshot.phase == "offseason" for snapshot in update.snapshots):
        return "offseason"
    return "idle"


def _error_update(team_id: int, previous: SportTeamUpdate | None, exc: Exception) -> SportTeamUpdate:
    log.warning(f"Sports Scores [MLB]: shared league update failed for team {team_id}: {exc}")
    if previous is not None and previous.snapshots:
        stale = tuple(SportSnapshot(**{**snapshot.__dict__, "stale": True}) for snapshot in previous.snapshots)
        return SportTeamUpdate(stale, previous.preferred_event_id)
    team = TEAM_BY_ID[team_id]
    snapshot = SportSnapshot(
        sport_id="mlb",
        selected_team_key=str(team_id),
        selected_abbr=team.abbreviation,
        opponent_abbr=None,
        selected_score=None,
        opponent_score=None,
        phase="error",
        detail="Network error",
        team_url=team.site_url,
    )
    return SportTeamUpdate((snapshot,), None)


MLB_POLL_MANAGER: SharedPollingManager[int, SportTeamUpdate] = SharedPollingManager(
    name="MLB",
    batch_fetch_fn=_fetch_league,
    classify_fn=_classify,
    error_result_fn=_error_update,
    offseason_interval=3600,
    error_retry_interval=30,
    batch_all_subscribed=True,
)

# Backward-compatible alias for older tests/imports.
MLBTeamUpdate = SportTeamUpdate
