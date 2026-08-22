from __future__ import annotations

from dataclasses import dataclass
try:
    from .sports_models import TeamInfo
except ImportError:  # direct-module test support
    from sports_models import TeamInfo


@dataclass(frozen=True)
class SportDefinition:
    id: str
    label: str
    team_label: str
    provider: str
    espn_sport: str | None = None
    espn_league: str | None = None
    next_game_horizon_days: int = 21
    offseason_label: str = "OFFSEASON"
    college_scoreboard_group: str | None = None
    has_conferences: bool = False


@dataclass(frozen=True)
class ConferenceDefinition:
    id: str
    label: str


SPORTS: tuple[SportDefinition, ...] = (
    SportDefinition("mlb", "MLB Baseball", "MLB team", "mlb", next_game_horizon_days=7),
    SportDefinition("nfl", "NFL Football", "NFL team", "espn", "football", "nfl", 28),
    SportDefinition("ufl", "UFL Football", "UFL team", "espn", "football", "ufl", 21),
    SportDefinition("ncaaf", "NCAA Football", "NCAA Football team", "espn", "football", "college-football", 28, college_scoreboard_group="80", has_conferences=True),
    SportDefinition("nba", "NBA Basketball", "NBA team", "espn", "basketball", "nba", 21),
    SportDefinition("wnba", "WNBA Basketball", "WNBA team", "espn", "basketball", "wnba", 21),
    SportDefinition("ncaab", "NCAA Basketball", "NCAA Basketball team", "espn", "basketball", "mens-college-basketball", 21, college_scoreboard_group="50", has_conferences=True),
    SportDefinition("ncaabaseball", "NCAA Baseball", "NCAA Baseball team", "espn", "baseball", "college-baseball", 21, has_conferences=True),
    SportDefinition("nhl", "NHL Hockey", "NHL team", "espn", "hockey", "nhl", 30),
    SportDefinition("mls", "MLS Soccer", "MLS team", "espn", "soccer", "usa.1", 21),
    SportDefinition("ucl", "Champions League Soccer", "Champions League team", "espn", "soccer", "uefa.champions", 28),
    SportDefinition("epl", "Premier League Soccer", "Premier League team", "espn", "soccer", "eng.1", 28),
    SportDefinition("laliga", "LALIGA Soccer", "LALIGA team", "espn", "soccer", "esp.1", 28),
)
SPORT_BY_ID = {sport.id: sport for sport in SPORTS}
DEFAULT_SPORT_ID = "mlb"


# ESPN group IDs. The conference choices themselves are stable filters; actual
# team membership is always fetched from ESPN at runtime so realignment does not
# require a plugin release.
COLLEGE_CONFERENCES: dict[str, tuple[ConferenceDefinition, ...]] = {
    "ncaaf": (
        ConferenceDefinition("all", "All teams"),
        ConferenceDefinition("80", "FBS (all)"),
        ConferenceDefinition("1", "ACC"),
        ConferenceDefinition("151", "American (AAC)"),
        ConferenceDefinition("4", "Big 12"),
        ConferenceDefinition("5", "Big Ten"),
        ConferenceDefinition("12", "Conference USA"),
        ConferenceDefinition("18", "FBS Independents"),
        ConferenceDefinition("15", "MAC"),
        ConferenceDefinition("17", "Mountain West"),
        ConferenceDefinition("9", "Pac-12"),
        ConferenceDefinition("8", "SEC"),
        ConferenceDefinition("37", "Sun Belt"),
        ConferenceDefinition("81", "FCS (all)"),
    ),
    "ncaab": (
        ConferenceDefinition("all", "All teams"),
        ConferenceDefinition("2", "ACC"),
        ConferenceDefinition("62", "American (AAC)"),
        ConferenceDefinition("1", "America East"),
        ConferenceDefinition("46", "ASUN"),
        ConferenceDefinition("3", "Atlantic 10"),
        ConferenceDefinition("8", "Big 12"),
        ConferenceDefinition("4", "Big East"),
        ConferenceDefinition("5", "Big Sky"),
        ConferenceDefinition("6", "Big South"),
        ConferenceDefinition("7", "Big Ten"),
        ConferenceDefinition("9", "Big West"),
        ConferenceDefinition("10", "CAA"),
        ConferenceDefinition("11", "Conference USA"),
        ConferenceDefinition("45", "Horizon"),
        ConferenceDefinition("12", "Ivy"),
        ConferenceDefinition("13", "MAAC"),
        ConferenceDefinition("14", "MAC"),
        ConferenceDefinition("16", "MEAC"),
        ConferenceDefinition("18", "Missouri Valley"),
        ConferenceDefinition("44", "Mountain West"),
        ConferenceDefinition("19", "NEC"),
        ConferenceDefinition("20", "Ohio Valley"),
        ConferenceDefinition("21", "Pac-12"),
        ConferenceDefinition("22", "Patriot"),
        ConferenceDefinition("23", "SEC"),
        ConferenceDefinition("24", "Southern"),
        ConferenceDefinition("25", "Southland"),
        ConferenceDefinition("49", "Summit"),
        ConferenceDefinition("27", "Sun Belt"),
        ConferenceDefinition("26", "SWAC"),
        ConferenceDefinition("30", "WAC"),
        ConferenceDefinition("29", "West Coast"),
        ConferenceDefinition("43", "Independent"),
    ),
    # NCAA baseball conference IDs are also refreshed dynamically from ESPN.
    # Keep the known ESPN baseball group IDs as a network-independent fallback
    # so the selector remains useful if the conference-catalog request fails.
    "ncaabaseball": (
        ConferenceDefinition("all", "All teams"),
        ConferenceDefinition("37", "ACC"),
        ConferenceDefinition("56", "ASUN"),
        ConferenceDefinition("44", "Big 12"),
        ConferenceDefinition("48", "Big Ten"),
        ConferenceDefinition("50", "Conference USA"),
        ConferenceDefinition("53", "Independent"),
        ConferenceDefinition("52", "MAAC"),
        ConferenceDefinition("51", "NEC"),
        ConferenceDefinition("46", "Pac-12"),
        ConferenceDefinition("27", "SEC"),
        ConferenceDefinition("54", "Southland"),
        ConferenceDefinition("55", "West Coast"),
    ),
}


def conferences_for_sport(sport_id: str) -> tuple[ConferenceDefinition, ...]:
    return COLLEGE_CONFERENCES.get(sport_id, ())


def _teams(rows):
    return tuple(TeamInfo(abbr, abbr, name) for abbr, name in rows)


FALLBACK_TEAMS: dict[str, tuple[TeamInfo, ...]] = {
    "nfl": _teams([
        ("ARI","Arizona Cardinals"),("ATL","Atlanta Falcons"),("BAL","Baltimore Ravens"),("BUF","Buffalo Bills"),
        ("CAR","Carolina Panthers"),("CHI","Chicago Bears"),("CIN","Cincinnati Bengals"),("CLE","Cleveland Browns"),
        ("DAL","Dallas Cowboys"),("DEN","Denver Broncos"),("DET","Detroit Lions"),("GB","Green Bay Packers"),
        ("HOU","Houston Texans"),("IND","Indianapolis Colts"),("JAX","Jacksonville Jaguars"),("KC","Kansas City Chiefs"),
        ("LV","Las Vegas Raiders"),("LAC","Los Angeles Chargers"),("LAR","Los Angeles Rams"),("MIA","Miami Dolphins"),
        ("MIN","Minnesota Vikings"),("NE","New England Patriots"),("NO","New Orleans Saints"),("NYG","New York Giants"),
        ("NYJ","New York Jets"),("PHI","Philadelphia Eagles"),("PIT","Pittsburgh Steelers"),("SF","San Francisco 49ers"),
        ("SEA","Seattle Seahawks"),("TB","Tampa Bay Buccaneers"),("TEN","Tennessee Titans"),("WSH","Washington Commanders")]),
    "nba": _teams([
        ("ATL","Atlanta Hawks"),("BOS","Boston Celtics"),("BKN","Brooklyn Nets"),("CHA","Charlotte Hornets"),("CHI","Chicago Bulls"),
        ("CLE","Cleveland Cavaliers"),("DAL","Dallas Mavericks"),("DEN","Denver Nuggets"),("DET","Detroit Pistons"),("GSW","Golden State Warriors"),
        ("HOU","Houston Rockets"),("IND","Indiana Pacers"),("LAC","LA Clippers"),("LAL","Los Angeles Lakers"),("MEM","Memphis Grizzlies"),
        ("MIA","Miami Heat"),("MIL","Milwaukee Bucks"),("MIN","Minnesota Timberwolves"),("NOP","New Orleans Pelicans"),("NYK","New York Knicks"),
        ("OKC","Oklahoma City Thunder"),("ORL","Orlando Magic"),("PHI","Philadelphia 76ers"),("PHX","Phoenix Suns"),("POR","Portland Trail Blazers"),
        ("SAC","Sacramento Kings"),("SAS","San Antonio Spurs"),("TOR","Toronto Raptors"),("UTA","Utah Jazz"),("WAS","Washington Wizards")]),
    "wnba": _teams([
        ("ATL","Atlanta Dream"),("CHI","Chicago Sky"),("CON","Connecticut Sun"),("DAL","Dallas Wings"),("GS","Golden State Valkyries"),
        ("IND","Indiana Fever"),("LV","Las Vegas Aces"),("LA","Los Angeles Sparks"),("MIN","Minnesota Lynx"),("NY","New York Liberty"),
        ("PHX","Phoenix Mercury"),("POR","Portland Fire"),("SEA","Seattle Storm"),("TOR","Toronto Tempo"),("WSH","Washington Mystics")]),
    "nhl": _teams([
        ("ANA","Anaheim Ducks"),("BOS","Boston Bruins"),("BUF","Buffalo Sabres"),("CAR","Carolina Hurricanes"),("CBJ","Columbus Blue Jackets"),
        ("CGY","Calgary Flames"),("CHI","Chicago Blackhawks"),("COL","Colorado Avalanche"),("DAL","Dallas Stars"),("DET","Detroit Red Wings"),
        ("EDM","Edmonton Oilers"),("FLA","Florida Panthers"),("LA","Los Angeles Kings"),("MIN","Minnesota Wild"),("MTL","Montreal Canadiens"),
        ("NJD","New Jersey Devils"),("NSH","Nashville Predators"),("NYI","New York Islanders"),("NYR","New York Rangers"),("OTT","Ottawa Senators"),
        ("PHI","Philadelphia Flyers"),("PIT","Pittsburgh Penguins"),("SEA","Seattle Kraken"),("SJ","San Jose Sharks"),("STL","St. Louis Blues"),
        ("TB","Tampa Bay Lightning"),("TOR","Toronto Maple Leafs"),("UTA","Utah Mammoth"),("VAN","Vancouver Canucks"),("VGK","Vegas Golden Knights"),
        ("WPG","Winnipeg Jets"),("WSH","Washington Capitals")]),
    "ufl": _teams([
        ("COL","Columbus Aviators"),("DAL","Dallas Renegades"),("DC","DC Defenders"),("LOU","Louisville Kings"),
        ("ORL","Orlando Storm"),("STL","St. Louis Battlehawks")]),
    "mls": _teams([
        ("ATL","Atlanta United FC"),("ATX","Austin FC"),("CLT","Charlotte FC"),("CHI","Chicago Fire FC"),("CIN","FC Cincinnati"),
        ("COL","Colorado Rapids"),("CLB","Columbus Crew"),("DAL","FC Dallas"),("DC","D.C. United"),("HOU","Houston Dynamo FC"),
        ("SKC","Sporting Kansas City"),("LAFC","Los Angeles FC"),("LAG","LA Galaxy"),("MIA","Inter Miami CF"),("MIN","Minnesota United FC"),
        ("MTL","CF Montréal"),("NSH","Nashville SC"),("NE","New England Revolution"),("NYC","New York City FC"),("NYRB","New York Red Bulls"),
        ("ORL","Orlando City SC"),("PHI","Philadelphia Union"),("POR","Portland Timbers"),("RSL","Real Salt Lake"),("SD","San Diego FC"),
        ("SJ","San Jose Earthquakes"),("SEA","Seattle Sounders FC"),("STL","St. Louis CITY SC"),("TOR","Toronto FC"),("VAN","Vancouver Whitecaps FC")]),
    "epl": _teams([
        ("ARS","Arsenal"),("AVL","Aston Villa"),("BOU","Bournemouth"),("BRE","Brentford"),("BHA","Brighton & Hove Albion"),
        ("CHE","Chelsea"),("COV","Coventry City"),("EVE","Everton"),("FUL","Fulham"),("HUL","Hull City"),
        ("IPS","Ipswich Town"),("LEE","Leeds United"),("LIV","Liverpool"),("MCI","Manchester City"),("MUN","Manchester United"),
        ("NEW","Newcastle United"),("NFO","Nottingham Forest"),("CRY","Crystal Palace"),("SUN","Sunderland"),("TOT","Tottenham Hotspur")]),
    "laliga": _teams([
        ("ATH","Athletic Club"),("ATM","Atlético Madrid"),("OSA","Osasuna"),("CEL","Celta Vigo"),("ALA","Deportivo Alavés"),
        ("ELC","Elche"),("BAR","Barcelona"),("GET","Getafe"),("LEV","Levante"),("RMA","Real Madrid"),
        ("BET","Real Betis"),("ESP","Espanyol"),("DEP","Deportivo La Coruña"),("RAC","Racing Santander"),("RAY","Rayo Vallecano"),
        ("RSO","Real Sociedad"),("SEV","Sevilla"),("VAL","Valencia"),("VIL","Villarreal"),("MAL","Málaga")]),
    "ucl": _teams([
        ("ARS","Arsenal"),("MCI","Manchester City"),("MUN","Manchester United"),("INT","Inter Milan"),("BAR","Barcelona"),
        ("RMA","Real Madrid"),("VIL","Villarreal"),("ATM","Atlético Madrid"),("BAY","Bayern Munich"),("DOR","Borussia Dortmund"),
        ("RBL","RB Leipzig"),("PSG","Paris Saint-Germain"),("LEN","Lens"),("PSV","PSV Eindhoven"),("FEY","Feyenoord"),
        ("POR","Porto"),("GAL","Galatasaray"),("SHA","Shakhtar Donetsk")]),
}


def fallback_teams(sport_id: str) -> tuple[TeamInfo, ...]:
    return FALLBACK_TEAMS.get(sport_id, ())
