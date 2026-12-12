"""Minimal MLB Stats API client helpers for the StreamController plugin."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API_BASE = "https://statsapi.mlb.com/api/v1"
UPCOMING_LOOKAHEAD_DAYS = 7


@dataclass(frozen=True)
class Team:
    id: int
    abbreviation: str
    name: str
    site_slug: str
    gameday_slug: str

    @property
    def site_url(self) -> str:
        return f"https://www.mlb.com/{self.site_slug}"


# Current MLB clubs / Stats API team ids.
TEAMS: tuple[Team, ...] = (
    Team(109, "AZ", "Arizona Diamondbacks", "dbacks", "d-backs"),
    Team(144, "ATL", "Atlanta Braves", "braves", "braves"),
    Team(110, "BAL", "Baltimore Orioles", "orioles", "orioles"),
    Team(111, "BOS", "Boston Red Sox", "redsox", "red-sox"),
    Team(112, "CHC", "Chicago Cubs", "cubs", "cubs"),
    Team(145, "CWS", "Chicago White Sox", "whitesox", "white-sox"),
    Team(113, "CIN", "Cincinnati Reds", "reds", "reds"),
    Team(114, "CLE", "Cleveland Guardians", "guardians", "guardians"),
    Team(115, "COL", "Colorado Rockies", "rockies", "rockies"),
    Team(116, "DET", "Detroit Tigers", "tigers", "tigers"),
    Team(117, "HOU", "Houston Astros", "astros", "astros"),
    Team(118, "KC", "Kansas City Royals", "royals", "royals"),
    Team(108, "LAA", "Los Angeles Angels", "angels", "angels"),
    Team(119, "LAD", "Los Angeles Dodgers", "dodgers", "dodgers"),
    Team(146, "MIA", "Miami Marlins", "marlins", "marlins"),
    Team(158, "MIL", "Milwaukee Brewers", "brewers", "brewers"),
    Team(142, "MIN", "Minnesota Twins", "twins", "twins"),
    Team(121, "NYM", "New York Mets", "mets", "mets"),
    Team(147, "NYY", "New York Yankees", "yankees", "yankees"),
    Team(133, "ATH", "Athletics", "athletics", "athletics"),
    Team(143, "PHI", "Philadelphia Phillies", "phillies", "phillies"),
    Team(134, "PIT", "Pittsburgh Pirates", "pirates", "pirates"),
    Team(135, "SD", "San Diego Padres", "padres", "padres"),
    Team(136, "SEA", "Seattle Mariners", "mariners", "mariners"),
    Team(137, "SF", "San Francisco Giants", "giants", "giants"),
    Team(138, "STL", "St. Louis Cardinals", "cardinals", "cardinals"),
    Team(139, "TB", "Tampa Bay Rays", "rays", "rays"),
    Team(140, "TEX", "Texas Rangers", "rangers", "rangers"),
    Team(141, "TOR", "Toronto Blue Jays", "bluejays", "blue-jays"),
    Team(120, "WSH", "Washington Nationals", "nationals", "nationals"),
)

TEAM_BY_ID = {team.id: team for team in TEAMS}


@dataclass(frozen=True)
class ScoreSnapshot:
    selected_team_id: int
    selected_abbr: str
    opponent_abbr: str | None
    selected_score: int | None
    opponent_score: int | None
    is_home: bool | None
    phase: str  # live, preview, final, delayed, postponed, no_game, offseason, error
    detail: str
    inning: int | None = None
    inning_state: str | None = None
    start_time: str | None = None
    start_date: str | None = None
    game_pk: int | None = None
    gameday_url: str | None = None
    game_number: int | None = None
    game_count: int = 1
    stale: bool = False


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (TypeError, ValueError):
        return None


def _local_datetime(value: str | None, local_tz=None) -> datetime | None:
    dt = _parse_iso_datetime(value)
    if dt is None:
        return None
    return dt.astimezone(local_tz) if local_tz is not None else dt.astimezone()


def _format_local_start(value: str | None, local_tz=None) -> str | None:
    local = _local_datetime(value, local_tz=local_tz)
    if local is None:
        return None
    hour = local.strftime("%I").lstrip("0") or "0"
    return f"{hour}:{local.strftime('%M %p')}"


def _format_local_game_date(value: str | None, local_tz=None) -> str | None:
    local = _local_datetime(value, local_tz=local_tz)
    if local is None:
        return None
    return local.strftime("%b %d").upper().replace(" 0", " ")


def _team_abbr(team_obj: dict[str, Any], fallback_id: int | None = None) -> str:
    # Hydrated schedule responses may include abbreviation; plain schedule responses may not.
    abbr = team_obj.get("abbreviation")
    if abbr:
        return str(abbr).upper()
    team_id = _safe_int(team_obj.get("id")) or fallback_id
    known = TEAM_BY_ID.get(team_id) if team_id is not None else None
    if known:
        return known.abbreviation
    name = str(team_obj.get("name") or "TEAM")
    pieces = [piece for piece in name.replace(".", "").split() if piece]
    if len(pieces) >= 2:
        return "".join(piece[0] for piece in pieces[-2:]).upper()[:3]
    return name[:3].upper()


def _all_games(payload: dict[str, Any]) -> list[dict[str, Any]]:
    games: list[dict[str, Any]] = []
    for date_block in payload.get("dates") or []:
        games.extend(date_block.get("games") or [])
    return games


def _game_team_ids(game: dict[str, Any]) -> tuple[int | None, int | None]:
    teams = game.get("teams") or {}
    home = (teams.get("home") or {}).get("team") or {}
    away = (teams.get("away") or {}).get("team") or {}
    return _safe_int(home.get("id")), _safe_int(away.get("id"))


def _games_for_team(games: list[dict[str, Any]], team_id: int) -> list[dict[str, Any]]:
    return [game for game in games if team_id in _game_team_ids(game)]


def _game_start_timestamp(game: dict[str, Any]) -> float:
    dt = _parse_iso_datetime(game.get("gameDate"))
    if dt is None:
        return 0.0
    return dt.timestamp()


def _abstract_state(game: dict[str, Any]) -> str:
    status = game.get("status") or {}
    return str(status.get("abstractGameState") or "").lower()


def select_relevant_game(
    games: list[dict[str, Any]],
    today: date | None = None,
    now: datetime | None = None,
    local_tz=None,
) -> dict[str, Any] | None:
    """Pick the game the key should show using the computer's local game date.

    MLB ``officialDate`` follows the baseball schedule's U.S. date and can differ
    from the user's calendar date (for example, a New York night game is often
    the next morning in Japan).  Use each game's actual UTC ``gameDate`` converted
    to the user's local timezone instead.
    """
    live = [g for g in games if _abstract_state(g) == "live"]
    if live:
        return max(live, key=_game_start_timestamp)

    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if local_tz is None:
        local_now = now.astimezone()
        local_tz = local_now.tzinfo
    else:
        local_now = now.astimezone(local_tz)

    local_day = today or local_now.date()

    local_day_games: list[dict[str, Any]] = []
    for game in games:
        local_start = _local_datetime(game.get("gameDate"), local_tz=local_tz)
        if local_start is not None and local_start.date() == local_day:
            local_day_games.append(game)

    if not local_day_games:
        future_by_day: list[tuple[date, dict[str, Any]]] = []
        for game in games:
            local_start = _local_datetime(game.get("gameDate"), local_tz=local_tz)
            if local_start is not None and local_start.date() > local_day:
                future_by_day.append((local_start.date(), game))
        if not future_by_day:
            return None
        next_day = min(game_day for game_day, _game in future_by_day)
        local_day_games = [game for game_day, game in future_by_day if game_day == next_day]

    preview = [g for g in local_day_games if _abstract_state(g) == "preview"]
    if preview:
        now_ts = now.timestamp()
        # Keep a small grace period for feeds that have not flipped out of Preview
        # immediately at scheduled first pitch.
        future = [g for g in preview if _game_start_timestamp(g) >= now_ts - 4 * 3600]
        if future:
            return min(future, key=_game_start_timestamp)
        return max(preview, key=_game_start_timestamp)

    finals = [g for g in local_day_games if _abstract_state(g) == "final"]
    if finals:
        return max(finals, key=_game_start_timestamp)

    # Delayed/postponed/suspended statuses sometimes use a non-standard abstract state.
    return max(local_day_games, key=_game_start_timestamp)


def _build_gameday_url(away_id: int | None, home_id: int | None, official_date: str | None, game_pk: int | None) -> str | None:
    if away_id is None or home_id is None or not official_date or game_pk is None:
        return None
    away = TEAM_BY_ID.get(away_id)
    home = TEAM_BY_ID.get(home_id)
    if away is None or home is None:
        return None
    try:
        yyyy, mm, dd = official_date.split("-")
    except ValueError:
        return None
    matchup = f"{away.gameday_slug}-vs-{home.gameday_slug}"
    return f"https://www.mlb.com/gameday/{matchup}/{yyyy}/{mm}/{dd}/{game_pk}/live"


def _relevant_slate_games(
    games: list[dict[str, Any]],
    today: date | None = None,
    now: datetime | None = None,
    local_tz=None,
    lookahead_days: int = UPCOMING_LOOKAHEAD_DAYS,
) -> list[dict[str, Any]]:
    """Return the local-date slate the key should currently represent.

    Priority is intentionally simple:

    1. If a game is live, anchor the slate to that game's local start date so
       G1/G2 remains available even if G2 crosses local midnight.
    2. Otherwise, show all games whose *start timestamp* falls on the user's
       current local date.
    3. On an off day, show the earliest future local-date slate within the
       lookahead window. This makes the next game appear without filling the
       entire offseason with a months-away matchup.
    4. If nothing is scheduled inside the window, return an empty slate; the
       caller renders the offseason state.

    Grouping by local start date also makes Spring Training split-squad games
    behave exactly like doubleheaders: both games are retained and toggleable.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if local_tz is None:
        local_now = now.astimezone()
        local_tz = local_now.tzinfo
    else:
        local_now = now.astimezone(local_tz)

    local_day = today or local_now.date()

    live = [g for g in games if _abstract_state(g) == "live"]
    if live:
        anchor = max(live, key=_game_start_timestamp)
        anchor_local = _local_datetime(anchor.get("gameDate"), local_tz=local_tz)
        anchor_day = anchor_local.date() if anchor_local is not None else local_day
        selected = [
            game
            for game in games
            if (local_start := _local_datetime(game.get("gameDate"), local_tz=local_tz)) is not None
            and local_start.date() == anchor_day
        ]
        return sorted(selected, key=_game_start_timestamp)

    dated_games: list[tuple[date, dict[str, Any]]] = []
    for game in games:
        local_start = _local_datetime(game.get("gameDate"), local_tz=local_tz)
        if local_start is not None:
            dated_games.append((local_start.date(), game))

    today_games = [game for game_day, game in dated_games if game_day == local_day]
    if today_games:
        return sorted(today_games, key=_game_start_timestamp)

    last_future_day = local_day + timedelta(days=max(0, int(lookahead_days)))
    future_days = [
        game_day
        for game_day, _game in dated_games
        if local_day < game_day <= last_future_day
    ]
    if not future_days:
        return []

    next_day = min(future_days)
    next_games = [game for game_day, game in dated_games if game_day == next_day]
    return sorted(next_games, key=_game_start_timestamp)

def _snapshot_from_game(
    game: dict[str, Any],
    selected_team_id: int,
    local_tz=None,
    game_number: int | None = None,
    game_count: int = 1,
) -> ScoreSnapshot:
    selected = TEAM_BY_ID.get(selected_team_id, Team(selected_team_id, str(selected_team_id), "Selected team", "", ""))

    teams = game.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    home_team = home.get("team") or {}
    away_team = away.get("team") or {}
    home_id = _safe_int(home_team.get("id"))
    away_id = _safe_int(away_team.get("id"))

    if home_id == selected_team_id:
        selected_side, opponent_side = home, away
        selected_team_obj, opponent_team_obj = home_team, away_team
        is_home = True
    elif away_id == selected_team_id:
        selected_side, opponent_side = away, home
        selected_team_obj, opponent_team_obj = away_team, home_team
        is_home = False
    else:
        selected_side, opponent_side = away, home
        selected_team_obj, opponent_team_obj = away_team, home_team
        is_home = None

    selected_abbr = _team_abbr(selected_team_obj, selected_team_id)
    opponent_id = _safe_int(opponent_team_obj.get("id"))
    opponent_abbr = _team_abbr(opponent_team_obj, opponent_id)
    selected_score = _safe_int(selected_side.get("score"))
    opponent_score = _safe_int(opponent_side.get("score"))

    status = game.get("status") or {}
    abstract = str(status.get("abstractGameState") or "").lower()
    detailed = str(status.get("detailedState") or status.get("statusCode") or "").strip()
    detail_lower = detailed.lower()
    linescore = game.get("linescore") or {}
    inning = _safe_int(linescore.get("currentInning"))
    inning_state = str(linescore.get("inningState") or linescore.get("inningHalf") or "").strip() or None
    game_pk = _safe_int(game.get("gamePk"))
    official_date = str(game.get("officialDate") or "") or None

    if "postpon" in detail_lower or "cancel" in detail_lower:
        phase = "postponed"
    elif "delay" in detail_lower or "suspend" in detail_lower:
        phase = "delayed"
    elif abstract == "live":
        phase = "live"
    elif abstract == "final" or "final" in detail_lower or "completed" in detail_lower:
        phase = "final"
    elif abstract == "preview" or "scheduled" in detail_lower or "pre-game" in detail_lower:
        phase = "preview"
    else:
        phase = abstract or "preview"

    return ScoreSnapshot(
        selected_team_id=selected_team_id,
        selected_abbr=selected_abbr,
        opponent_abbr=opponent_abbr,
        selected_score=selected_score,
        opponent_score=opponent_score,
        is_home=is_home,
        phase=phase,
        detail=detailed or phase.title(),
        inning=inning,
        inning_state=inning_state,
        start_time=_format_local_start(game.get("gameDate"), local_tz=local_tz),
        start_date=_format_local_game_date(game.get("gameDate"), local_tz=local_tz),
        game_pk=game_pk,
        gameday_url=_build_gameday_url(away_id, home_id, official_date, game_pk),
        game_number=game_number,
        game_count=game_count,
    )


def _parse_schedule_games_from_games(
    games: list[dict[str, Any]],
    selected_team_id: int,
    today: date | None = None,
    now: datetime | None = None,
    local_tz=None,
) -> tuple[tuple[ScoreSnapshot, ...], int | None]:
    selected = TEAM_BY_ID.get(selected_team_id, Team(selected_team_id, str(selected_team_id), "Selected team", "", ""))
    slate = _relevant_slate_games(
        games,
        today=today,
        now=now,
        local_tz=local_tz,
        lookahead_days=UPCOMING_LOOKAHEAD_DAYS,
    )

    if not slate:
        offseason = ScoreSnapshot(
            selected_team_id=selected_team_id,
            selected_abbr=selected.abbreviation,
            opponent_abbr=None,
            selected_score=None,
            opponent_score=None,
            is_home=None,
            phase="offseason",
            detail=f"No game in next {UPCOMING_LOOKAHEAD_DAYS} local days",
        )
        return (offseason,), None

    count = len(slate)
    snapshots = tuple(
        _snapshot_from_game(
            game,
            selected_team_id=selected_team_id,
            local_tz=local_tz,
            game_number=index if count > 1 else None,
            game_count=count,
        )
        for index, game in enumerate(slate, start=1)
    )

    preferred_game = select_relevant_game(slate, today=today, now=now, local_tz=local_tz)
    preferred_pk = _safe_int(preferred_game.get("gamePk")) if preferred_game is not None else None
    if preferred_pk is None and snapshots:
        preferred_pk = snapshots[-1].game_pk
    return snapshots, preferred_pk


def parse_schedule_games(
    payload: dict[str, Any],
    selected_team_id: int,
    today: date | None = None,
    now: datetime | None = None,
    local_tz=None,
) -> tuple[tuple[ScoreSnapshot, ...], int | None]:
    """Parse one team's current or next local-date slate from a schedule payload.

    The payload may be team-specific or league-wide. Only games containing the
    selected team are considered, which lets one downloaded MLB schedule feed all
    subscribed buttons locally.
    """
    games = _games_for_team(_all_games(payload), selected_team_id)
    return _parse_schedule_games_from_games(
        games,
        selected_team_id=selected_team_id,
        today=today,
        now=now,
        local_tz=local_tz,
    )


def parse_schedule_games_bulk(
    payload: dict[str, Any],
    team_ids: list[int] | tuple[int, ...] | set[int] | None = None,
    today: date | None = None,
    now: datetime | None = None,
    local_tz=None,
) -> dict[int, tuple[tuple[ScoreSnapshot, ...], int | None]]:
    """Parse a single league-wide payload into independent per-team slates.

    Games are indexed by home/away team once, so parsing all 30 clubs is cheap even
    when every Stream Deck button is showing a different team.
    """
    requested = set(TEAM_BY_ID) if team_ids is None else {int(team_id) for team_id in team_ids if int(team_id) in TEAM_BY_ID}
    by_team: dict[int, list[dict[str, Any]]] = {team_id: [] for team_id in requested}
    for game in _all_games(payload):
        home_id, away_id = _game_team_ids(game)
        if home_id in by_team:
            by_team[home_id].append(game)
        if away_id in by_team and away_id != home_id:
            by_team[away_id].append(game)

    return {
        team_id: _parse_schedule_games_from_games(
            games,
            selected_team_id=team_id,
            today=today,
            now=now,
            local_tz=local_tz,
        )
        for team_id, games in by_team.items()
    }


def parse_schedule(
    payload: dict[str, Any],
    selected_team_id: int,
    today: date | None = None,
    now: datetime | None = None,
    local_tz=None,
) -> ScoreSnapshot:
    """Backward-compatible single-game view using the slate's preferred game."""
    snapshots, preferred_pk = parse_schedule_games(
        payload,
        selected_team_id=selected_team_id,
        today=today,
        now=now,
        local_tz=local_tz,
    )
    if preferred_pk is not None:
        for snapshot in snapshots:
            if snapshot.game_pk == preferred_pk:
                return snapshot
    return snapshots[-1]

def _fetch_schedule_payload(selected_team_id: int, today: date | None = None, timeout: float = 8.0) -> tuple[dict[str, Any], date]:
    """Fetch yesterday through the seven-day upcoming-game horizon.

    One prior MLB schedule date protects local-time conversion near midnight;
    seven future dates are enough to show ordinary off-day next games while
    intentionally keeping distant offseason/Spring Training games hidden.
    """
    today = today or date.today()
    params = urlencode(
        {
            "sportId": 1,
            "teamId": selected_team_id,
            "startDate": (today - timedelta(days=1)).isoformat(),
            "endDate": (today + timedelta(days=UPCOMING_LOOKAHEAD_DAYS)).isoformat(),
            "hydrate": "linescore,team",
        }
    )
    request = Request(
        f"{API_BASE}/schedule?{params}",
        headers={
            "User-Agent": "StreamController-SportsScores/0.3.8 (+StreamController plugin)",
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return json.load(response), today


def _fetch_league_schedule_payload(today: date | None = None, timeout: float = 8.0) -> tuple[dict[str, Any], date]:
    """Fetch one league-wide MLB schedule payload for the active horizon.

    Unlike the legacy per-team helper, this request intentionally omits ``teamId``.
    The returned feed is parsed and distributed to team buttons locally, so 1, 15,
    or all 30 displayed clubs cost the same single network request per poll cycle.
    """
    today = today or date.today()
    params = urlencode(
        {
            "sportId": 1,
            "startDate": (today - timedelta(days=1)).isoformat(),
            "endDate": (today + timedelta(days=UPCOMING_LOOKAHEAD_DAYS)).isoformat(),
            "hydrate": "linescore,team",
        }
    )
    request = Request(
        f"{API_BASE}/schedule?{params}",
        headers={
            "User-Agent": "StreamController-SportsScores/0.3.8 (+StreamController plugin)",
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return json.load(response), today


def fetch_schedule_games_bulk(
    team_ids: list[int] | tuple[int, ...] | set[int] | None = None,
    today: date | None = None,
    timeout: float = 8.0,
) -> dict[int, tuple[tuple[ScoreSnapshot, ...], int | None]]:
    """Fetch one league feed and return parsed slates for many/all MLB teams."""
    payload, resolved_today = _fetch_league_schedule_payload(today=today, timeout=timeout)
    return parse_schedule_games_bulk(payload, team_ids=team_ids, today=resolved_today)


def fetch_schedule_games(selected_team_id: int, today: date | None = None, timeout: float = 8.0) -> tuple[tuple[ScoreSnapshot, ...], int | None]:
    """Fetch one team's slate; retained for compatibility/tests and direct callers."""
    payload, resolved_today = _fetch_schedule_payload(selected_team_id, today=today, timeout=timeout)
    return parse_schedule_games(payload, selected_team_id=selected_team_id, today=resolved_today)


def fetch_schedule(selected_team_id: int, today: date | None = None, timeout: float = 8.0) -> ScoreSnapshot:
    """Fetch the preferred game while preserving the legacy single-snapshot API."""
    snapshots, preferred_pk = fetch_schedule_games(selected_team_id, today=today, timeout=timeout)
    if preferred_pk is not None:
        for snapshot in snapshots:
            if snapshot.game_pk == preferred_pk:
                return snapshot
    return snapshots[-1]

