from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TeamInfo:
    key: str
    abbreviation: str
    name: str
    logo_url: str | None = None
    site_url: str | None = None
    provider_id: str | None = None


@dataclass(frozen=True)
class SportSnapshot:
    sport_id: str
    selected_team_key: str
    selected_abbr: str
    opponent_abbr: str | None
    selected_score: int | str | None
    opponent_score: int | str | None
    phase: str  # live, preview, final, delayed, postponed, no_game, offseason, error
    detail: str
    is_home: bool | None = None
    status_text: str | None = None
    start_time: str | None = None
    start_date: str | None = None
    event_id: str | None = None
    event_url: str | None = None
    team_url: str | None = None
    logo_url: str | None = None
    game_number: int | None = None
    game_count: int = 1
    stale: bool = False


@dataclass(frozen=True)
class SportTeamUpdate:
    snapshots: tuple[SportSnapshot, ...]
    preferred_event_id: str | None
