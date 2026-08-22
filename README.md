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

The three text-size controls were intentionally removed. The renderer starts with maximum sizes of **60 px / 120 px / 60 px** for the top, center, and bottom lines and automatically shrinks text only when needed to remain inside the key boundary.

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

### Install directly from StreamController

Before the plugin is accepted into the official Store, it can be tested as a custom plugin using:

```text
https://github.com/Mattdubs9699/SportsScores
```

This repository follows StreamController's direct-install layout: `main.py`, `manifest.json`, `attribution.json`, and `actions.json` are at the repository root.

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

## Updating

Install a newer release using the same process. The installer replaces the existing Sports Scores plugin files while keeping StreamController's normal saved action settings intact when the plugin identity is unchanged.

The current public plugin ID is:

```text
com_mattdubs9699_SportsScores
```

Older pre-publication builds used `com_mattw_MLBScores`. The installer removes that obsolete development plugin directory to avoid duplicate entries.

## Project layout

StreamController requires several plugin entry/metadata files at the repository root, so those are intentionally kept there while the implementation remains organized in subfolders:

```text
main.py           StreamController plugin entry point
manifest.json     StreamController Store metadata
attribution.json  Third-party asset attribution
actions.json      Action metadata/schema
plugin/           Python implementation and actions
assets/           bundled artwork and MLB team logos
store/            StreamController Store thumbnail
docs/             README screenshots and documentation assets
```

Development-only test files are intentionally omitted from release ZIPs. `install.sh` preserves this same Store-compatible runtime layout for manual installs.

## Repository

**Author / maintainer:** [Mattdubs9699](https://github.com/Mattdubs9699)  
**Repository:** [Mattdubs9699/SportsScores](https://github.com/Mattdubs9699/SportsScores)

Issues and pull requests are welcome, particularly for league API changes, schedule edge cases, and team-logo visibility problems.

## Disclaimer

Sports Scores is an unofficial community plugin and is not affiliated with or endorsed by StreamController, MLB, NFL, UFL, NCAA, NBA, WNBA, NHL, MLS, UEFA, the Premier League, LALIGA, ESPN, or any of their member clubs, schools, teams, or affiliates.

Team names, logos, trademarks, and other marks belong to their respective owners.

## License

See [`LICENSE`](LICENSE) for the project's license terms.


## StreamController Store submission

Sports Scores is structured for direct installation from its GitHub repository. The Store-facing entry files (`main.py`, `manifest.json`, `attribution.json`, and `actions.json`) intentionally remain at the repository root, while the implementation modules live under `plugin/`.

The official StreamController Store pins plugin entries to a repository URL and exact commit hash. Before submitting a Store pull request, test this repository through StreamController's Custom Plugins feature.
