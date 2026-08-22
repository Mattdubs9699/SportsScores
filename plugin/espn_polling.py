from __future__ import annotations

from loguru import logger as log

from .espn_client import cached_teams, fetch_league_updates
from .shared_polling import SharedPollingManager
from .sports_models import SportSnapshot, SportTeamUpdate
from .sports_registry import SPORT_BY_ID


def _make_manager(sport_id: str) -> SharedPollingManager[str, SportTeamUpdate]:
    def fetch_batch(requested: set[str]) -> dict[str, SportTeamUpdate]:
        return fetch_league_updates(sport_id, requested)

    def classify(update: SportTeamUpdate) -> str:
        if any(snapshot.phase in {"live", "delayed"} for snapshot in update.snapshots):
            return "live"
        if update.snapshots and all(snapshot.phase == "offseason" for snapshot in update.snapshots):
            return "offseason"
        return "idle"

    def error_result(team_key: str, previous: SportTeamUpdate | None, exc: Exception) -> SportTeamUpdate:
        log.warning(f"Sports Scores [{sport_id}]: shared update failed for {team_key}: {exc}")
        if previous is not None and previous.snapshots:
            stale = tuple(
                SportSnapshot(**{**snapshot.__dict__, "stale": True})
                for snapshot in previous.snapshots
            )
            return SportTeamUpdate(stale, previous.preferred_event_id)
        team = next((team for team in cached_teams(sport_id) if team.key == team_key), None)
        abbr = team.abbreviation if team else team_key
        snapshot = SportSnapshot(
            sport_id=sport_id,
            selected_team_key=team_key,
            selected_abbr=abbr,
            opponent_abbr=None,
            selected_score=None,
            opponent_score=None,
            phase="error",
            detail="Network error",
            team_url=team.site_url if team else None,
            logo_url=team.logo_url if team else None,
        )
        return SportTeamUpdate((snapshot,), None)

    return SharedPollingManager(
        name=sport_id.upper(),
        batch_fetch_fn=fetch_batch,
        classify_fn=classify,
        error_result_fn=error_result,
        offseason_interval=3600,
        error_retry_interval=30,
        batch_all_subscribed=True,
    )


ESPN_POLL_MANAGERS: dict[str, SharedPollingManager[str, SportTeamUpdate]] = {
    sport_id: _make_manager(sport_id)
    for sport_id, definition in SPORT_BY_ID.items()
    if definition.provider == "espn"
}


def get_espn_poll_manager(sport_id: str) -> SharedPollingManager[str, SportTeamUpdate]:
    return ESPN_POLL_MANAGERS[sport_id]
