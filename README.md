# Sports Scores for StreamController

Live sports scores on StreamController — one team per key, with the information you need at a glance.

<p align="center">
  <img src="docs/screenshots/live-score.png" alt="Live MLB score on a StreamController key" width="180">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/screenshots/final-score.png" alt="Final MLB score with team logo watermark" width="180">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/screenshots/streamcontroller-grid.png" alt="Sports Scores key inside StreamController" width="260">
</p>

<p align="center"><em>MLB examples shown. All supported sports use the same compact score-first layout.</em></p>

## What it does

Sports Scores turns a StreamController key into a live scoreboard for a team you follow. The selected team is always shown first, whether it is home or away, so the matchup and score stay consistent at a glance.

The key automatically changes between pregame, live, final, delayed/postponed, off-day, and offseason states. Team logos are displayed as background watermarks, and long text automatically shrinks to fit the key rather than clipping.

**One team. One button. The information you need at a glance. Press for everything else.**

## Supported sports

| Sport | Competition |
| --- | --- |
| Baseball | MLB Baseball |
| Baseball | NCAA Baseball |
| Football | NFL Football |
| Football | UFL Football |
| Football | NCAA Football |
| Basketball | NBA Basketball |
| Basketball | WNBA Basketball |
| Basketball | NCAA Basketball |
| Hockey | NHL Hockey |
| Soccer | MLS Soccer |
| Soccer | UEFA Champions League Soccer |
| Soccer | Premier League Soccer |
| Soccer | LALIGA Soccer |

## Key behavior

A normal key shows the selected team first, the opponent, the score or start time, and the current game state.

Examples:

```text
SD vs NYM
  5 - 2
  BOT 9
```

```text
DAL vs NYG
 24 - 17
 Q3 4:12
```

```text
ARS vs CHE
   2 - 1
    67'
```

When a team has two games on the same local date, a **short press** toggles between Game 1 and Game 2. This supports MLB doubleheaders and split-squad Spring Training games and is available to any sport that produces a same-day multi-game slate.

A **long press** opens the currently displayed game's detailed page when available. Outside an active game, it falls back to the selected team's page or the most appropriate league destination.

## Configure Action

Each Sports Scores key has a small set of settings:

- **Sport** — selects the competition.
- **Team** — dynamically changes to the selected sport's team list.
- **Conference** — appears only for NCAA Football, NCAA Basketball, and NCAA Baseball.
- **Live refresh** — polling interval while a game is active.
- **Pregame / idle refresh** — polling interval outside active play.
- **Team logo opacity** — controls the background watermark strength.

### College sports

Selecting an NCAA sport adds a conditional **Conference** dropdown:

```text
Sport        NCAA Football
Conference   SEC
Team         Alabama Crimson Tide
```

Changing conferences immediately rebuilds the team list. **All teams** is also available when you do not want to filter by conference.

College team and conference membership is loaded dynamically instead of being permanently hard-coded, which makes the plugin more resilient to conference realignment.

## Schedule and timezone handling

Sports Scores uses the computer's local timezone when deciding which game belongs to the current day and when displaying start times.

The plugin also looks ahead far enough for each sport to avoid incorrectly treating normal scheduling gaps as the offseason. This includes NFL/NCAA Football bye weeks, longer hockey breaks, soccer gaps, and MLB's transition into Spring Training.

When no game is within the sport's next-game horizon, the key falls back to an offseason state rather than continuously searching at the normal live-game rate.

## Efficient polling

The plugin does **not** create one network worker per key.

Instead, each sport uses a shared polling worker and cache. One league response can serve every key using that sport, including duplicate keys for the same team. Live score data is polled frequently while long-range schedule data is cached separately.

Default behavior:

- **Live / delayed:** 15 seconds
- **Pregame / idle:** 90 seconds
- **Offseason / no game in horizon:** 1 hour
- **Request failure:** retries while retaining the last useful cached result when possible

## Data sources

- **MLB:** MLB Stats API
- **NFL, UFL, NCAA Football, NBA, WNBA, NCAA Basketball, NCAA Baseball, NHL, MLS, UEFA Champions League, Premier League, and LALIGA:** ESPN scoreboard/team JSON feeds

The ESPN feeds used by the plugin are publicly reachable endpoints that power ESPN's own sports pages, but they are not a formally documented public developer API. Endpoint changes may therefore require future plugin updates.

Team catalogs for competitions with changing membership — especially soccer and NCAA sports — are refreshed dynamically. Smaller professional leagues also include fallback team information so configuration remains usable during temporary upstream failures.

## Installation

### Requirements

- StreamController
- Linux / Flatpak installation of StreamController
- Internet access for scores, schedules, team catalogs, and non-MLB logos

### Install from a release ZIP

Download the latest release ZIP, then run:

```bash
unzip StreamController-SportsScores-v0.3.6.zip
cd StreamController-SportsScores-v0.3.6
./install.sh
```

Fully restart StreamController afterward.

Then add:

```text
Sports Scores → Live Sports Score
```

The default Flatpak plugin destination is:

```text
~/.var/app/com.core447.StreamController/data/plugins/com_mattdubs9699_SportsScores
```

If StreamController is configured with a custom data path, the installer attempts to use that path automatically.

## Repository

**Author / maintainer:** [Mattdubs9699](https://github.com/Mattdubs9699)  
**Repository:** [Mattdubs9699/SportsScores](https://github.com/Mattdubs9699/SportsScores)

Issues and pull requests are welcome, particularly for league API changes, schedule edge cases, and team-logo visibility problems.

## Disclaimer

Sports Scores is an unofficial community plugin and is not affiliated with or endorsed by StreamController, MLB, NFL, UFL, NCAA, NBA, WNBA, NHL, MLS, UEFA, the Premier League, LALIGA, ESPN, or any of their member clubs, schools, teams, or affiliates.

Team names, logos, trademarks, and other marks belong to their respective owners.

## License

See [`LICENSE`](LICENSE) for the project's license terms.
