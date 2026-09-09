from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import gzip
import json
import re
import threading
import time
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from loguru import logger as log

try:
    from .sports_models import SportSnapshot, SportTeamUpdate, TeamInfo
    from .sports_registry import ConferenceDefinition, SPORT_BY_ID, conferences_for_sport, fallback_teams
except ImportError:  # direct-module test support
    from sports_models import SportSnapshot, SportTeamUpdate, TeamInfo
    from sports_registry import ConferenceDefinition, SPORT_BY_ID, conferences_for_sport, fallback_teams

API_BASES = (
    "https://site.api.espn.com/apis/site/v2/sports",
    "https://site.web.api.espn.com/apis/site/v2/sports",
)
API_BASE = API_BASES[0]
CORE_API_BASE = "https://sports.core.api.espn.com/v2/sports"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 SportsScores/0.3.7"

_TEAM_CACHE: dict[str, tuple[TeamInfo, ...]] = {}
_TEAM_CACHE_AT: dict[str, float] = {}
_TEAM_CACHE_LOCK = threading.RLock()
_TEAM_GROUP_CACHE: dict[tuple[str, str], tuple[TeamInfo, ...]] = {}
_TEAM_GROUP_CACHE_AT: dict[tuple[str, str], float] = {}
TEAM_CACHE_SECONDS = 6 * 3600

_CONFERENCE_CACHE: dict[str, tuple[ConferenceDefinition, ...]] = {}
_CONFERENCE_CACHE_AT: dict[str, float] = {}
_CONFERENCE_CACHE_LOCK = threading.RLock()
CONFERENCE_CACHE_SECONDS = 6 * 3600

_FUTURE_EVENT_CACHE: dict[str, tuple[dict[str, Any], ...]] = {}
_FUTURE_EVENT_CACHE_AT: dict[str, float] = {}
_FUTURE_LOCK = threading.RLock()
FUTURE_CACHE_SECONDS = 6 * 3600
FUTURE_FAILURE_RETRY_SECONDS = 10 * 60

# Our embedded catalogs use common broadcast abbreviations. ESPN differs for a
# handful of clubs; accepting both forms keeps score matching functional even
# before the live team catalog has refreshed.
ESPN_TEAM_KEY_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "nba": {
        "GSW": ("GSW", "GS"),
        "NOP": ("NOP", "NO"),
        "NYK": ("NYK", "NY"),
        "SAS": ("SAS", "SA"),
    },
    "nhl": {
        "NJD": ("NJD", "NJ"),
    },
}


INACTIVE_TEAMS_BY_SPORT: dict[str, set[str]] = {
    # UFL announced Birmingham and Houston are leaving after 2026.
    # Suppress them even if an offseason ESPN feed continues to expose stale clubs.
    "ufl": {"BIR", "HOU", "BIRMINGHAMSTALLIONS", "HOUSTONGAMBLERS"},
}

ESPN_LOGO_SLUG_OVERRIDES: dict[str, dict[str, str]] = {
    "nba": {"GSW": "gs", "NOP": "no", "NYK": "ny", "SAS": "sa"},
    "nhl": {"NJD": "nj"},
}


def _alternate_espn_urls(url: str) -> tuple[str, ...]:
    """Return the primary ESPN site API URL plus the web-api mirror when applicable."""
    parsed = urlsplit(url)
    hosts = ("site.api.espn.com", "site.web.api.espn.com")
    if parsed.netloc not in hosts:
        return (url,)
    urls = []
    for host in hosts:
        candidate = urlunsplit((parsed.scheme, host, parsed.path, parsed.query, parsed.fragment))
        if candidate not in urls:
            urls.append(candidate)
    return tuple(urls)


def _decode_json_response(response) -> dict[str, Any]:
    raw = response.read()
    encoding = str(response.headers.get("Content-Encoding") or "").lower()
    if encoding == "gzip":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def _request_json(url: str, params: dict[str, Any] | None = None, timeout: float = 12.0) -> dict[str, Any]:
    if params:
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}{urlencode(params)}"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
    }
    errors: list[str] = []
    for candidate in _alternate_espn_urls(url):
        try:
            request = Request(candidate, headers=headers)
            with urlopen(request, timeout=timeout) as response:
                return _decode_json_response(response)
        except Exception as exc:
            errors.append(f"{candidate}: {type(exc).__name__}: {exc}")
    raise RuntimeError("ESPN request failed; " + " | ".join(errors))


def _parse_iso(value: str | None) -> datetime | None:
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


def _local_dt(value: str | None, local_tz=None) -> datetime | None:
    dt = _parse_iso(value)
    if dt is None:
        return None
    return dt.astimezone(local_tz) if local_tz is not None else dt.astimezone()


def _format_time(value: str | None, local_tz=None) -> str | None:
    dt = _local_dt(value, local_tz)
    if dt is None:
        return None
    hour = dt.strftime("%I").lstrip("0") or "0"
    return f"{hour}:{dt.strftime('%M %p')}"


def _format_date(value: str | None, local_tz=None) -> str | None:
    dt = _local_dt(value, local_tz)
    if dt is None:
        return None
    return dt.strftime("%b %d").upper().replace(" 0", " ")


def _href_from_links(links: list[dict[str, Any]] | None, wanted: tuple[str, ...] = ()) -> str | None:
    links = links or []
    for wanted_rel in wanted:
        for link in links:
            rels = [str(rel).lower() for rel in link.get("rel") or []]
            if wanted_rel in rels and link.get("href"):
                return str(link["href"])
    for link in links:
        if link.get("href"):
            return str(link["href"])
    return None


def _team_from_obj(team: dict[str, Any]) -> TeamInfo:
    abbreviation = str(team.get("abbreviation") or team.get("shortDisplayName") or team.get("name") or "TEAM").upper()
    logos = team.get("logos") or []
    logo_url = team.get("logo") or (logos[0].get("href") if logos and isinstance(logos[0], dict) else None)
    provider_id = str(team.get("id") or "") or None
    return TeamInfo(
        key=abbreviation,
        abbreviation=abbreviation,
        name=str(team.get("displayName") or team.get("name") or abbreviation),
        logo_url=str(logo_url) if logo_url else None,
        site_url=_href_from_links(team.get("links"), ("clubhouse", "team")),
        provider_id=provider_id,
    )



UFL_OFFICIAL_TEAM_URLS_BY_NAME = {
    "birminghamstallions": "https://www.theufl.com/teams/birmingham",
    "columbusaviators": "https://www.theufl.com/teams/columbus",
    "dallasrenegades": "https://www.theufl.com/teams/dallas",
    "dcdefenders": "https://www.theufl.com/teams/dc",
    "houstongamblers": "https://www.theufl.com/teams/houston",
    "louisvillekings": "https://www.theufl.com/teams/louisville",
    "orlandostorm": "https://www.theufl.com/teams/orlando",
    "stlouisbattlehawks": "https://www.theufl.com/teams/st-louis",
}

def _official_team_site_url(sport_id: str, team: TeamInfo) -> str | None:
    if sport_id != "ufl":
        return team.site_url
    key = _normalize_team_name(team.name)
    return UFL_OFFICIAL_TEAM_URLS_BY_NAME.get(key) or team.site_url

def _with_official_team_site(sport_id: str, team: TeamInfo) -> TeamInfo:
    site_url = _official_team_site_url(sport_id, team)
    if site_url == team.site_url:
        return team
    return TeamInfo(team.key, team.abbreviation, team.name, team.logo_url, site_url, team.provider_id)

def _team_is_active_for_sport(sport_id: str, team: TeamInfo) -> bool:
    blocked = INACTIVE_TEAMS_BY_SPORT.get(sport_id)
    if not blocked:
        return True
    key = str(team.key or "").upper()
    name = _normalize_team_name(team.name).upper()
    return key not in blocked and name not in blocked


def _with_espn_fallbacks(sport_id: str, team: TeamInfo) -> TeamInfo:
    sport = SPORT_BY_ID[sport_id]
    logo_url = team.logo_url
    site_url = team.site_url
    if sport.has_conferences and team.provider_id:
        # NCAA assets use ESPN's numeric school id across football, basketball,
        # and baseball.  This keeps a watermark available even when a team-list
        # response omits its logo collection.
        logo_url = logo_url or f"https://a.espncdn.com/i/teamlogos/ncaa/500/{team.provider_id}.png"
    if not site_url and team.provider_id and sport.espn_league:
        site_url = f"https://www.espn.com/{sport.espn_league}/team/_/id/{team.provider_id}"
    enriched = TeamInfo(team.key, team.abbreviation, team.name, logo_url, site_url, team.provider_id)
    return _with_official_team_site(sport_id, enriched)


def _parse_team_catalog(sport_id: str, payload: dict[str, Any]) -> tuple[TeamInfo, ...]:
    parsed: list[TeamInfo] = []
    for sport_block in payload.get("sports") or []:
        for league in sport_block.get("leagues") or []:
            for entry in league.get("teams") or []:
                team_obj = entry.get("team") if isinstance(entry, dict) else None
                if isinstance(team_obj, dict):
                    parsed.append(_with_espn_fallbacks(sport_id, _team_from_obj(team_obj)))
    for league in payload.get("leagues") or []:
        for entry in league.get("teams") or []:
            team_obj = entry.get("team") if isinstance(entry, dict) else None
            if isinstance(team_obj, dict):
                parsed.append(_with_espn_fallbacks(sport_id, _team_from_obj(team_obj)))
    unique = {team.key: team for team in parsed if _team_is_active_for_sport(sport_id, team)}
    return tuple(sorted(unique.values(), key=lambda team: team.name))


def _parse_conferences(payload: dict[str, Any]) -> tuple[ConferenceDefinition, ...]:
    result: list[ConferenceDefinition] = [ConferenceDefinition("all", "All teams")]
    seen = {"all"}
    for item in payload.get("conferences") or []:
        if not isinstance(item, dict):
            continue
        group_id = str(item.get("id") or item.get("groupId") or item.get("group_id") or "").strip()
        label = str(item.get("shortName") or item.get("short_name") or item.get("abbreviation") or item.get("name") or "").strip()
        normalized = _normalize_team_name(label)
        if not group_id or not label or group_id in seen or normalized in {"top25", "all", "allteams"}:
            continue
        seen.add(group_id)
        result.append(ConferenceDefinition(group_id, label))
    return tuple(result)


def fetch_conferences(sport_id: str, force: bool = False) -> tuple[ConferenceDefinition, ...]:
    sport = SPORT_BY_ID[sport_id]
    if sport.provider != "espn" or not sport.has_conferences:
        return ()
    now = time.monotonic()
    with _CONFERENCE_CACHE_LOCK:
        cached = _CONFERENCE_CACHE.get(sport_id)
        cached_at = _CONFERENCE_CACHE_AT.get(sport_id, 0.0)
        if cached and not force and now - cached_at < CONFERENCE_CACHE_SECONDS:
            return cached
    url = f"{API_BASE}/{sport.espn_sport}/{sport.espn_league}/scoreboard/conferences"
    try:
        payload = _request_json(url, {"seasontype": 2})
        conferences = _parse_conferences(payload)
    except Exception as exc:
        log.debug(f"Sports Scores [{sport_id}]: conference catalog request failed; using embedded fallback: {exc}")
        conferences = ()
    if len(conferences) <= 1:
        conferences = conferences_for_sport(sport_id)
    with _CONFERENCE_CACHE_LOCK:
        _CONFERENCE_CACHE[sport_id] = conferences
        _CONFERENCE_CACHE_AT[sport_id] = now
    return conferences


def cached_conferences(sport_id: str) -> tuple[ConferenceDefinition, ...]:
    with _CONFERENCE_CACHE_LOCK:
        cached = _CONFERENCE_CACHE.get(sport_id)
    return cached or conferences_for_sport(sport_id)


def _college_season_candidates(sport_id: str, today: date | None = None) -> tuple[int, ...]:
    today = today or datetime.now().astimezone().date()
    year = today.year
    if sport_id in {"ncaab", "ncaabaseball"}:
        primary = year + 1 if today.month >= 7 else year
    else:
        primary = year
    ordered = [primary, year, year - 1, year + 1]
    return tuple(dict.fromkeys(ordered))


def _team_ids_from_core_payload(payload: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("$ref") or item.get("ref") or "")
        match = re.search(r"/teams/([^/?]+)", ref)
        if match:
            ids.add(match.group(1))
            continue
        item_id = str(item.get("id") or "").strip()
        if item_id:
            ids.add(item_id)
    return ids


def _fetch_college_group_team_ids(sport_id: str, group_id: str) -> set[str]:
    sport = SPORT_BY_ID[sport_id]
    errors: list[str] = []
    for season in _college_season_candidates(sport_id):
        url = (
            f"{CORE_API_BASE}/{sport.espn_sport}/leagues/{sport.espn_league}"
            f"/seasons/{season}/types/2/groups/{group_id}/teams"
        )
        try:
            ids = _team_ids_from_core_payload(_request_json(url, {"limit": 1000}))
            if ids:
                return ids
        except Exception as exc:
            errors.append(f"season {season}: {type(exc).__name__}: {exc}")

    # Fallback for leagues whose current season graph has not been published yet.
    # Core-v2 documents `groups` on the league teams endpoint as well.
    url = f"{CORE_API_BASE}/{sport.espn_sport}/leagues/{sport.espn_league}/teams"
    try:
        ids = _team_ids_from_core_payload(_request_json(url, {"limit": 1000, "groups": group_id, "active": "true"}))
        if ids:
            return ids
    except Exception as exc:
        errors.append(f"league teams: {type(exc).__name__}: {exc}")
    raise RuntimeError(f"Could not resolve ESPN conference membership for {sport_id}/{group_id}: " + " | ".join(errors[:3]))


def fetch_teams(sport_id: str, force: bool = False, conference_id: str | None = None) -> tuple[TeamInfo, ...]:
    sport = SPORT_BY_ID[sport_id]
    if sport.provider != "espn":
        return fallback_teams(sport_id)

    group_id = str(conference_id or "all")
    filtered = bool(sport.has_conferences and group_id not in {"", "all"})
    now = time.monotonic()
    with _TEAM_CACHE_LOCK:
        if filtered:
            cache_key = (sport_id, group_id)
            cached = _TEAM_GROUP_CACHE.get(cache_key)
            cached_at = _TEAM_GROUP_CACHE_AT.get(cache_key, 0.0)
        else:
            cached = _TEAM_CACHE.get(sport_id)
            cached_at = _TEAM_CACHE_AT.get(sport_id, 0.0)
        if cached and cached_at > 0 and not force and now - cached_at < TEAM_CACHE_SECONDS:
            return cached

    if filtered:
        # ESPN's site `/teams?groups=...` endpoint can return the complete
        # college catalog for NCAAF/NCAAB/baseball, so filtering on that response is not
        # reliable.  Resolve the group's numeric team ids from ESPN core-v2 and
        # intersect them with the normal site team catalog instead.
        all_teams = fetch_teams(sport_id, force=force, conference_id="all")
        member_ids = _fetch_college_group_team_ids(sport_id, group_id)
        teams = tuple(sorted(
            (team for team in all_teams if team.provider_id and team.provider_id in member_ids),
            key=lambda team: team.name,
        ))
        if not teams:
            raise RuntimeError(f"ESPN group {group_id} returned no matching {sport_id} teams")
        with _TEAM_CACHE_LOCK:
            cache_key = (sport_id, group_id)
            _TEAM_GROUP_CACHE[cache_key] = teams
            _TEAM_GROUP_CACHE_AT[cache_key] = now
        return teams

    url = f"{API_BASE}/{sport.espn_sport}/{sport.espn_league}/teams"
    payload = _request_json(url, {"limit": 1000})
    teams = _parse_team_catalog(sport_id, payload)
    if not teams:
        teams = tuple(_enrich_fallback_team(sport_id, team) for team in fallback_teams(sport_id))
    with _TEAM_CACHE_LOCK:
        _TEAM_CACHE[sport_id] = teams
        _TEAM_CACHE_AT[sport_id] = now
    return teams


def _fallback_logo_url(sport_id: str, team_key: str) -> str | None:
    # ESPN uses stable abbreviation-based scoreboard assets for these leagues.
    # This gives the key a watermark even before the team-catalog request returns.
    league_dir = {"nfl": "nfl", "nba": "nba", "wnba": "wnba", "nhl": "nhl"}.get(sport_id)
    if not league_dir:
        return None
    normalized = str(team_key).upper()
    slug = ESPN_LOGO_SLUG_OVERRIDES.get(sport_id, {}).get(normalized, normalized.lower())
    return f"https://a.espncdn.com/i/teamlogos/{league_dir}/500/scoreboard/{slug}.png"


def _enrich_fallback_team(sport_id: str, team: TeamInfo) -> TeamInfo:
    enriched = TeamInfo(
        key=team.key,
        abbreviation=team.abbreviation,
        name=team.name,
        logo_url=team.logo_url or _fallback_logo_url(sport_id, team.key),
        site_url=team.site_url,
        provider_id=team.provider_id,
    )
    return _with_espn_fallbacks(sport_id, enriched)


def cached_teams(sport_id: str) -> tuple[TeamInfo, ...]:
    with _TEAM_CACHE_LOCK:
        cached = _TEAM_CACHE.get(sport_id)
    if cached:
        return cached
    return tuple(
        _enrich_fallback_team(sport_id, team)
        for team in fallback_teams(sport_id)
        if _team_is_active_for_sport(sport_id, team)
    )


def cached_teams_for_conference(sport_id: str, conference_id: str | None) -> tuple[TeamInfo, ...]:
    group_id = str(conference_id or "all")
    if group_id in {"", "all"}:
        return cached_teams(sport_id)
    with _TEAM_CACHE_LOCK:
        cached = _TEAM_GROUP_CACHE.get((sport_id, group_id))
    return cached or ()


def remember_team(sport_id: str, team: TeamInfo) -> None:
    with _TEAM_CACHE_LOCK:
        current = {item.key: item for item in (_TEAM_CACHE.get(sport_id) or fallback_teams(sport_id))}
        previous = current.get(team.key)
        if previous is not None:
            team = TeamInfo(
                key=team.key,
                abbreviation=team.abbreviation or previous.abbreviation,
                name=team.name or previous.name,
                logo_url=team.logo_url or previous.logo_url,
                site_url=team.site_url or previous.site_url,
                provider_id=team.provider_id or previous.provider_id,
            )
        team = _with_espn_fallbacks(sport_id, team)
        current[team.key] = team
        _TEAM_CACHE[sport_id] = tuple(sorted(current.values(), key=lambda item: item.name))
        if not SPORT_BY_ID[sport_id].has_conferences:
            _TEAM_CACHE_AT.setdefault(sport_id, time.monotonic())


def team_info(sport_id: str, team_key: str) -> TeamInfo | None:
    team_key = str(team_key).upper()
    for team in cached_teams(sport_id):
        if team.key.upper() == team_key:
            return team
    return None


def _scoreboard_payload(sport_id: str, dates: str) -> dict[str, Any]:
    sport = SPORT_BY_ID[sport_id]
    url = f"{API_BASE}/{sport.espn_sport}/{sport.espn_league}/scoreboard"
    params: dict[str, Any] = {"dates": dates, "limit": 1000}
    if sport.college_scoreboard_group:
        params["groups"] = sport.college_scoreboard_group
    return _request_json(url, params)


def _events_from_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    return tuple(event for event in payload.get("events") or [] if isinstance(event, dict))


def _scoreboard_events(sport_id: str, start: date, end: date) -> tuple[dict[str, Any], ...]:
    """Fetch a scoreboard window, falling back to daily queries if needed.

    Men's college basketball can exceed ESPN's practical range-result limit across
    a multi-week window, so longer NCAAB windows intentionally use daily requests.
    Those future requests are cached for six hours rather than run every live poll.
    """
    if end < start:
        return ()
    dates = start.strftime("%Y%m%d") if start == end else f"{start:%Y%m%d}-{end:%Y%m%d}"
    force_daily = sport_id in {"ncaab", "ncaabaseball"} and (end - start).days > 3
    if not force_daily:
        try:
            return _events_from_payload(_scoreboard_payload(sport_id, dates))
        except Exception as range_exc:
            if start == end:
                raise
            log.debug(f"Sports Scores [{sport_id}]: ESPN range {dates} failed; trying daily queries: {range_exc}")

    combined: dict[str, dict[str, Any]] = {}
    day = start
    failures: list[str] = []
    successes = 0
    while day <= end:
        stamp = day.strftime("%Y%m%d")
        try:
            payload = _scoreboard_payload(sport_id, stamp)
            successes += 1
            for event in _events_from_payload(payload):
                event_id = str(event.get("id") or event.get("uid") or id(event))
                combined[event_id] = event
        except Exception as exc:
            failures.append(f"{stamp}: {type(exc).__name__}: {exc}")
        day += timedelta(days=1)

    if successes == 0 and failures:
        raise RuntimeError(f"ESPN scoreboard failed for {sport_id}; " + " | ".join(failures[:3]))
    return tuple(combined.values())


def fetch_league_events(sport_id: str, now: datetime | None = None, local_tz=None) -> tuple[dict[str, Any], ...]:
    """Fetch a small near-term scoreboard every poll plus a long-range schedule cache.

    This keeps 15-second live polling light while still knowing the next game across
    bye weeks, All-Star/Olympic breaks and soccer international breaks.
    """
    sport = SPORT_BY_ID[sport_id]
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local_now = now.astimezone(local_tz) if local_tz is not None else now.astimezone()
    today = local_now.date()

    near = _scoreboard_events(sport_id, today - timedelta(days=1), today + timedelta(days=1))

    monotonic_now = time.monotonic()
    with _FUTURE_LOCK:
        future = _FUTURE_EVENT_CACHE.get(sport_id)
        future_at = _FUTURE_EVENT_CACHE_AT.get(sport_id, 0.0)
    cache_age = monotonic_now - future_at
    retry_after = FUTURE_CACHE_SECONDS if future else FUTURE_FAILURE_RETRY_SECONDS
    if future is None or cache_age >= retry_after:
        try:
            fresh_future = _scoreboard_events(
                sport_id,
                today + timedelta(days=2),
                today + timedelta(days=sport.next_game_horizon_days),
            )
            future = fresh_future
            with _FUTURE_LOCK:
                _FUTURE_EVENT_CACHE[sport_id] = future
                _FUTURE_EVENT_CACHE_AT[sport_id] = monotonic_now
        except Exception as exc:
            # Current/live score data is more important than long-range scheduling.
            # Never turn a usable near-term scoreboard into ERR just because the
            # auxiliary next-game horizon endpoint had a transient/league-specific failure.
            log.warning(f"Sports Scores [{sport_id}]: future schedule lookup failed; using near-term data only: {exc}")
            if future is None:
                future = ()
            with _FUTURE_LOCK:
                _FUTURE_EVENT_CACHE.setdefault(sport_id, future)
                _FUTURE_EVENT_CACHE_AT[sport_id] = monotonic_now

    combined: dict[str, dict[str, Any]] = {}
    for event in tuple(near) + tuple(future or ()):
        event_id = str(event.get("id") or event.get("uid") or id(event))
        combined[event_id] = event
    return tuple(combined.values())


def _competitors(event: dict[str, Any]) -> list[dict[str, Any]]:
    competitions = event.get("competitions") or []
    if not competitions:
        return []
    return [item for item in (competitions[0].get("competitors") or []) if isinstance(item, dict)]


def _normalize_team_name(value: str | None) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _team_key_aliases(sport_id: str, team_key: str) -> set[str]:
    key = str(team_key).upper()
    return set(ESPN_TEAM_KEY_ALIASES.get(sport_id, {}).get(key, (key,)))


def _team_obj_matches(sport_id: str, team_key: str, team_obj: dict[str, Any]) -> bool:
    event_abbr = str(team_obj.get("abbreviation") or "").upper()
    if event_abbr and event_abbr in _team_key_aliases(sport_id, team_key):
        return True
    configured = team_info(sport_id, team_key)
    if configured is None:
        return False
    wanted = _normalize_team_name(configured.name)
    if not wanted:
        return False
    candidates = (
        team_obj.get("displayName"), team_obj.get("shortDisplayName"),
        team_obj.get("name"), team_obj.get("location"),
    )
    return any(_normalize_team_name(value) == wanted for value in candidates if value)


def _event_has_team(sport_id: str, event: dict[str, Any], team_key: str) -> bool:
    for comp in _competitors(event):
        team = comp.get("team") or {}
        if _team_obj_matches(sport_id, team_key, team):
            return True
    return False


def _event_start(event: dict[str, Any]) -> datetime:
    return _parse_iso(str(event.get("date") or "")) or datetime.min.replace(tzinfo=timezone.utc)


def _event_local_day(event: dict[str, Any], local_tz=None) -> date | None:
    dt = _local_dt(str(event.get("date") or ""), local_tz)
    return dt.date() if dt else None


def _phase(status: dict[str, Any]) -> str:
    status_type = status.get("type") or {}
    text = " ".join(str(status_type.get(key) or "") for key in ("name", "description", "detail", "shortDetail")).lower()
    if "postpon" in text or "cancel" in text:
        return "postponed"
    if "delay" in text or "suspend" in text:
        return "delayed"
    state = str(status_type.get("state") or "").lower()
    if state == "pre":
        return "preview"
    if state == "in":
        return "live"
    if state == "post" or bool(status_type.get("completed")):
        return "final"
    return "preview"


def _live_status(sport_id: str, status: dict[str, Any]) -> str:
    sport = SPORT_BY_ID[sport_id]
    status_type = status.get("type") or {}
    detail = str(status_type.get("shortDetail") or status_type.get("detail") or "").upper()
    clock = str(status.get("displayClock") or "").upper()
    try:
        period = int(status.get("period") or 0)
    except (TypeError, ValueError):
        period = 0

    if sport.espn_sport == "soccer":
        if detail in {"HT", "HALFTIME"}:
            return "HT"
        if clock:
            return clock
        return detail or "LIVE"
    if sport_id == "ncaabaseball":
        # ESPN normally supplies inning state in shortDetail (for example
        # "Top 4th" / "Bot 7th"). Keep that compact scoreboard wording.
        if detail:
            return (detail.replace("TOP ", "TOP ").replace("BOTTOM ", "BOT ").replace("BOT ", "BOT "))[:16]
        return f"INN {period}" if period else "LIVE"
    if sport_id in {"nfl", "ufl", "ncaaf"}:
        prefix = f"Q{period}" if 1 <= period <= 4 else (f"OT{period - 4}" if period > 4 else "LIVE")
        return f"{prefix} {clock}".strip()
    if sport_id in {"nba", "wnba", "ncaab"}:
        prefix = f"Q{period}" if 1 <= period <= 4 else (f"OT{period - 4}" if period > 4 else "LIVE")
        return f"{prefix} {clock}".strip()
    if sport_id == "nhl":
        prefix = f"P{period}" if 1 <= period <= 3 else (f"OT{period - 3}" if period > 3 else "LIVE")
        return f"{prefix} {clock}".strip()
    return detail or clock or "LIVE"


def _final_status(sport_id: str, status: dict[str, Any]) -> str:
    detail = str((status.get("type") or {}).get("shortDetail") or (status.get("type") or {}).get("detail") or "FINAL").upper()
    if SPORT_BY_ID[sport_id].espn_sport == "soccer":
        if "FINAL" in detail or detail == "FT":
            return "FT"
        return detail[:16]
    return detail.replace("FINAL", "FINAL")[:16]


def _event_url(sport_id: str, event: dict[str, Any]) -> str | None:
    url = _href_from_links(event.get("links"), ("summary", "gamecast", "boxscore"))
    if url:
        return url
    event_id = str(event.get("id") or "")
    if not event_id:
        return None
    sport = SPORT_BY_ID[sport_id]
    if sport.espn_sport == "soccer":
        return f"https://www.espn.com/soccer/match/_/gameId/{event_id}"
    return f"https://www.espn.com/{sport.espn_league}/game/_/gameId/{event_id}"


def _snapshot_for_event(sport_id: str, team_key: str, event: dict[str, Any], game_number: int, game_count: int, local_tz=None) -> SportSnapshot:
    selected = None
    opponent = None
    for comp in _competitors(event):
        team_obj = comp.get("team") or {}
        abbr = str(team_obj.get("abbreviation") or "").upper()
        info = _team_from_obj(team_obj)
        remember_team(sport_id, info)
        if _team_obj_matches(sport_id, team_key, team_obj):
            selected = (comp, info)
        else:
            opponent = (comp, info)

    if selected is None:
        raise ValueError(f"team {team_key!r} missing from event {event.get('id')!r}")
    selected_comp, selected_info = selected
    opponent_comp, opponent_info = opponent if opponent is not None else ({}, TeamInfo("???", "???", "Unknown"))
    status = event.get("status") or {}
    phase = _phase(status)
    if phase == "live":
        status_text = _live_status(sport_id, status)
    elif phase == "final":
        status_text = _final_status(sport_id, status)
    else:
        status_text = str((status.get("type") or {}).get("shortDetail") or (status.get("type") or {}).get("detail") or "").upper() or None

    score_selected = selected_comp.get("score")
    score_opponent = opponent_comp.get("score")

    home_away = str(selected_comp.get("homeAway") or "").lower()
    if home_away == "home":
        is_home = True
    elif home_away == "away":
        is_home = False
    else:
        is_home = None

    event_id = str(event.get("id") or "") or None
    return SportSnapshot(
        sport_id=sport_id,
        selected_team_key=selected_info.key,
        selected_abbr=selected_info.abbreviation,
        opponent_abbr=opponent_info.abbreviation,
        selected_score=score_selected if score_selected not in (None, "") else None,
        opponent_score=score_opponent if score_opponent not in (None, "") else None,
        phase=phase,
        detail=str((status.get("type") or {}).get("detail") or (status.get("type") or {}).get("description") or phase),
        is_home=is_home,
        status_text=status_text,
        start_time=_format_time(str(event.get("date") or ""), local_tz),
        start_date=_format_date(str(event.get("date") or ""), local_tz),
        event_id=event_id,
        event_url=_event_url(sport_id, event),
        team_url=selected_info.site_url,
        logo_url=selected_info.logo_url,
        game_number=game_number if game_count > 1 else None,
        game_count=game_count,
    )


def parse_team_update(sport_id: str, team_key: str, events: tuple[dict[str, Any], ...], now: datetime | None = None, local_tz=None) -> SportTeamUpdate:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local_now = now.astimezone(local_tz) if local_tz is not None else now.astimezone()
    today = local_now.date()
    team_events = [event for event in events if _event_has_team(sport_id, event, team_key)]
    team_events.sort(key=_event_start)

    live = [event for event in team_events if _phase(event.get("status") or {}) in {"live", "delayed"}]
    target_day: date | None = None
    if live:
        target_day = _event_local_day(live[-1], local_tz)
    else:
        today_events = [event for event in team_events if _event_local_day(event, local_tz) == today]
        if today_events:
            target_day = today
        else:
            future_days = sorted({day for event in team_events if (day := _event_local_day(event, local_tz)) is not None and day > today})
            if future_days:
                target_day = future_days[0]

    selected_info = team_info(sport_id, team_key) or TeamInfo(team_key, team_key, team_key)
    if target_day is None:
        snapshot = SportSnapshot(
            sport_id=sport_id,
            selected_team_key=team_key,
            selected_abbr=selected_info.abbreviation,
            opponent_abbr=None,
            selected_score=None,
            opponent_score=None,
            phase="offseason",
            detail="No game in schedule horizon",
            team_url=selected_info.site_url,
            logo_url=selected_info.logo_url,
        )
        return SportTeamUpdate((snapshot,), None)

    slate = [event for event in team_events if _event_local_day(event, local_tz) == target_day]
    slate.sort(key=_event_start)
    snapshots = tuple(
        _snapshot_for_event(sport_id, team_key, event, index + 1, len(slate), local_tz)
        for index, event in enumerate(slate)
    )

    preferred: SportSnapshot | None = next((snapshot for snapshot in snapshots if snapshot.phase in {"live", "delayed"}), None)
    if preferred is None:
        preferred = next((snapshot for snapshot in snapshots if snapshot.phase == "preview"), None)
    if preferred is None and snapshots:
        preferred = snapshots[-1]
    return SportTeamUpdate(snapshots=snapshots, preferred_event_id=preferred.event_id if preferred else None)


def fetch_league_updates(sport_id: str, requested_team_keys: set[str]) -> dict[str, SportTeamUpdate]:
    sport = SPORT_BY_ID[sport_id]
    # Professional/soccer catalogs are small enough to refresh opportunistically.
    # College catalogs are much larger and are refreshed by the Configure Action
    # conference selector instead, avoiding a giant all-schools request on polling.
    if not sport.has_conferences:
        try:
            fetch_teams(sport_id)
        except Exception:
            pass
    events = fetch_league_events(sport_id)
    requested = {key.upper() for key in requested_team_keys}
    if sport.has_conferences:
        all_keys = requested
    else:
        # For smaller leagues, populate every known team so newly added buttons can
        # consume the current league cache without forcing another network request.
        all_keys = {team.key for team in cached_teams(sport_id)} | requested
    return {key: parse_team_update(sport_id, key, events) for key in all_keys}
