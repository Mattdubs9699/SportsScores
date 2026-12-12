from __future__ import annotations

import os
from pathlib import Path
import threading
import weakref
from urllib.request import Request, urlopen

from PIL import Image, ImageChops, ImageEnhance, ImageDraw, ImageFilter, ImageFont

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from loguru import logger as log

from src.backend.PluginManager.ActionCore import ActionCore
from src.backend.PluginManager.EventAssigner import EventAssigner
from src.backend.DeckManagement.InputIdentifier import Input
from src.backend.DeckManagement.Subclasses.KeyLabel import KeyLabel

from ..espn_client import cached_conferences, cached_teams, cached_teams_for_conference, fetch_conferences, fetch_teams, team_info
from ..espn_polling import get_espn_poll_manager
from ..mlb_client import TEAM_BY_ID, TEAMS
from ..mlb_polling import MLB_POLL_MANAGER
from ..sports_models import SportSnapshot, SportTeamUpdate, TeamInfo
from ..sports_registry import DEFAULT_SPORT_ID, SPORT_BY_ID, SPORTS, conferences_for_sport


class LiveSportsScore(ActionCore):
    """One-team-per-button multi-sport score action."""

    DEFAULT_TEAM_ID = 109
    DEFAULT_LIVE_REFRESH = 15
    DEFAULT_IDLE_REFRESH = 90
    DEFAULT_TOP_TEXT_SIZE = 60
    DEFAULT_CENTER_TEXT_SIZE = 120
    DEFAULT_BOTTOM_TEXT_SIZE = 60
    DEFAULT_LOGO_OPACITY = 65
    GLOBAL_DISPLAY_KEYS = ("logo_opacity",)

    _instances = weakref.WeakSet()
    _instances_lock = threading.Lock()
    _logo_inflight: set[tuple[str, str]] = set()
    _logo_lock = threading.Lock()

    LOGO_COLOR_OVERRIDES = {
        133: (42, 165, 80),
        135: (188, 149, 92),
        145: (255, 255, 255),
        147: (255, 255, 255),
    }
    LOGO_ENHANCE_OVERRIDES = {
        117: (1.0, 1.0), 121: (1.0, 1.0), 137: (1.0, 1.0),
        145: (1.0, 1.0), 158: (1.0, 1.0),
    }
    # Dark-background fixes for non-MLB marks whose normal artwork is too dark.
    SPORT_LOGO_WHITE_KEYS = {
        ("epl", "TOT"),
        ("ucl", "TOT"),
        ("ucl", "JUV"),
        ("ucl", "JUVE"),
    }
    SPORT_LOGO_BRIGHTNESS = {
        ("nhl", "WSH"): 2.0,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.has_configuration = True
        self._snapshot_lock = threading.Lock()
        self._snapshot: SportSnapshot | None = None
        self._snapshots: tuple[SportSnapshot, ...] = ()
        self._manual_event_id: str | None = None
        self._settings_lock = threading.Lock()
        self._sport_id = DEFAULT_SPORT_ID
        self._conference_id = "all"
        self._team_key = str(self.DEFAULT_TEAM_ID)
        self._live_refresh_seconds = self.DEFAULT_LIVE_REFRESH
        self._idle_refresh_seconds = self.DEFAULT_IDLE_REFRESH
        self._top_text_size = self.DEFAULT_TOP_TEXT_SIZE
        self._center_text_size = self.DEFAULT_CENTER_TEXT_SIZE
        self._bottom_text_size = self.DEFAULT_BOTTOM_TEXT_SIZE
        self._logo_opacity = self.DEFAULT_LOGO_OPACITY
        self._dirty = True
        self._last_render: tuple | None = None
        self._subscribed_manager = None
        self._config_teams: tuple[TeamInfo, ...] = ()
        self._config_conferences = ()
        self._updating_conference_row = False
        self._updating_team_row = False

        with self.__class__._instances_lock:
            self.__class__._instances.add(self)

        self.add_event_assigner(EventAssigner(
            id="Toggle Same-Day Game",
            ui_label="Toggle same-day game",
            default_events=[Input.Key.Events.SHORT_UP],
            callback=self._toggle_game,
            tooltip="Short press: toggle G1 / G2 when this team has multiple games on the displayed local date",
        ))
        self.add_event_assigner(EventAssigner(
            id="Open Sports Link",
            ui_label="Open game / team link",
            default_events=[Input.Key.Events.HOLD_START],
            callback=self._open_dynamic_link,
            tooltip="Long press: open the live game page when available, otherwise the selected team's site",
        ))

    def has_label_controls(self):
        return [False, False, False]

    def has_label_control(self, label_index):
        return False

    # --- lifecycle -----------------------------------------------------------------
    def on_ready(self) -> None:
        settings = self._normalized_action_settings(self.get_settings())
        self.set_settings(settings)
        self._apply_settings(settings)
        self._clear_runtime_labels()
        self._draw_loading(self._selected_abbreviation())
        self._subscribe_to_poll_manager(force_refresh=True)

    def on_update(self) -> None:
        settings = self._normalized_action_settings(self.get_settings())
        self._apply_settings(settings)
        self._last_render = None
        self._dirty = True
        self._clear_runtime_labels()
        self._subscribe_to_poll_manager(force_refresh=True)

    def on_tick(self) -> None:
        if not self._dirty:
            return
        with self._snapshot_lock:
            snapshot = self._snapshot
        if snapshot is None:
            self._draw_loading()
        else:
            self._render_snapshot(snapshot)
        self._dirty = False

    def on_labels_changed_in_ui(self):
        self._clear_runtime_labels()
        self._last_render = None
        self._dirty = True

    def on_remove(self) -> None:
        self._unsubscribe_current_manager()
        with self.__class__._instances_lock:
            self.__class__._instances.discard(self)

    def on_removed_from_cache(self) -> None:
        self._unsubscribe_current_manager()
        super().on_removed_from_cache()

    # --- settings/config ------------------------------------------------------------
    def _normalized_action_settings(self, settings: dict) -> dict:
        settings = dict(settings or {})
        sport_id = str(settings.get("sport_id") or DEFAULT_SPORT_ID)
        if sport_id not in SPORT_BY_ID:
            sport_id = DEFAULT_SPORT_ID
        settings["sport_id"] = sport_id

        team_by_sport = dict(settings.get("team_by_sport") or {})
        # Migrate every existing MLB key without changing its selected team.
        if "mlb" not in team_by_sport:
            old_team_id = settings.get("team_id", self.DEFAULT_TEAM_ID)
            try:
                old_team_id = int(old_team_id)
            except (TypeError, ValueError):
                old_team_id = self.DEFAULT_TEAM_ID
            if old_team_id not in TEAM_BY_ID:
                old_team_id = self.DEFAULT_TEAM_ID
            team_by_sport["mlb"] = str(old_team_id)
        if sport_id not in team_by_sport:
            team_by_sport[sport_id] = self._default_team_key(sport_id)
        settings["team_by_sport"] = team_by_sport
        settings.pop("team_id", None)

        conference_by_sport = dict(settings.get("conference_by_sport") or {})
        for college_sport_id, definition in SPORT_BY_ID.items():
            if not definition.has_conferences:
                continue
            # Conference IDs are refreshed dynamically from ESPN. Preserve a
            # stored ID here instead of validating only against the embedded
            # fallback list (which would erase newly discovered conferences).
            selected = str(conference_by_sport.get(college_sport_id) or "all").strip() or "all"
            conference_by_sport[college_sport_id] = selected
        settings["conference_by_sport"] = conference_by_sport

        settings["live_refresh_seconds"] = self._bounded_int(settings.get("live_refresh_seconds"), 5, 60, self.DEFAULT_LIVE_REFRESH)
        settings["idle_refresh_seconds"] = self._bounded_int(settings.get("idle_refresh_seconds"), 30, 600, self.DEFAULT_IDLE_REFRESH)
        return settings

    def _apply_settings(self, settings: dict) -> None:
        sport_id = settings["sport_id"]
        team_key = str((settings.get("team_by_sport") or {}).get(sport_id) or self._default_team_key(sport_id))
        conference_id = str((settings.get("conference_by_sport") or {}).get(sport_id) or "all")
        display = self._load_sport_display_settings(sport_id, legacy_action_settings=settings)
        with self._settings_lock:
            self._sport_id = sport_id
            self._conference_id = conference_id
            self._team_key = team_key
            self._live_refresh_seconds = settings["live_refresh_seconds"]
            self._idle_refresh_seconds = settings["idle_refresh_seconds"]
            self._top_text_size = display["top_text_size"]
            self._center_text_size = display["center_text_size"]
            self._bottom_text_size = display["bottom_text_size"]
            self._logo_opacity = display["logo_opacity"]

    def get_config_rows(self) -> list:
        settings = self._normalized_action_settings(self.get_settings())
        self.set_settings(settings)
        sport_id = settings["sport_id"]
        display = self._load_sport_display_settings(sport_id)

        self.sport_model = Gtk.StringList.new([sport.label for sport in SPORTS])
        self.sport_row = Adw.ComboRow()
        self.sport_row.set_title("Sport")
        self.sport_row.set_subtitle("Choose the league or competition this key follows")
        self.sport_row.set_model(self.sport_model)
        self.sport_row.set_selected(self._sport_index(sport_id))
        self.sport_row.connect("notify::selected", self._on_sport_changed)

        self.conference_row = Adw.ComboRow()
        self.conference_row.set_title("Conference")
        self.conference_row.set_subtitle("Filter the college team list by conference")
        self._rebuild_conference_row(sport_id, settings)
        self.conference_row.connect("notify::selected", self._on_conference_changed)

        self.team_row = Adw.ComboRow()
        self.team_row.set_subtitle("Choose the team this key follows")
        self._rebuild_team_row(sport_id, settings)
        self.team_row.connect("notify::selected", self._on_team_changed)

        self.live_refresh_row = Adw.SpinRow.new_with_range(5, 60, 1)
        self.live_refresh_row.set_title("Live refresh")
        self.live_refresh_row.set_subtitle("Seconds between score checks while a game is live")
        self.live_refresh_row.set_value(settings["live_refresh_seconds"])
        self.live_refresh_row.connect("changed", self._on_live_refresh_changed)

        self.idle_refresh_row = Adw.SpinRow.new_with_range(30, 600, 10)
        self.idle_refresh_row.set_title("Pregame / idle refresh")
        self.idle_refresh_row.set_subtitle("Seconds between checks when a game is not live")
        self.idle_refresh_row.set_value(settings["idle_refresh_seconds"])
        self.idle_refresh_row.connect("changed", self._on_idle_refresh_changed)

        self.logo_opacity_row = Adw.ActionRow()
        self.logo_opacity_row.set_title("Team logo opacity")
        self.logo_opacity_row.set_subtitle(self._global_style_subtitle(sport_id) + "; 0 = invisible, 100 = opaque")
        self.logo_opacity_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.logo_opacity_scale.set_size_request(220, -1)
        self.logo_opacity_scale.set_hexpand(True)
        self.logo_opacity_scale.set_draw_value(True)
        self.logo_opacity_scale.set_digits(0)
        self.logo_opacity_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.logo_opacity_scale.set_value(display["logo_opacity"])
        self.logo_opacity_scale.connect("value-changed", self._on_logo_opacity_changed)
        self.logo_opacity_row.add_suffix(self.logo_opacity_scale)

        if SPORT_BY_ID[sport_id].provider == "espn":
            if SPORT_BY_ID[sport_id].has_conferences:
                self._refresh_conferences_async(sport_id)
            self._refresh_teams_async(sport_id, self._conference_for_sport(sport_id, settings))

        return [
            self.sport_row, self.conference_row, self.team_row,
            self.live_refresh_row, self.idle_refresh_row, self.logo_opacity_row,
        ]

    def _rebuild_conference_row(self, sport_id: str, settings: dict | None = None, conferences=None) -> None:
        settings = settings or self._normalized_action_settings(self.get_settings())
        conferences = tuple(conferences) if conferences is not None else cached_conferences(sport_id)
        self._config_conferences = conferences
        has_conferences = bool(conferences) and SPORT_BY_ID[sport_id].has_conferences
        self._updating_conference_row = True
        try:
            self.conference_row.set_visible(has_conferences)
            if not has_conferences:
                self.conference_row.set_model(Gtk.StringList.new([]))
                return
            selected_id = self._conference_for_sport(sport_id, settings)
            self.conference_model = Gtk.StringList.new([conference.label for conference in conferences])
            self.conference_row.set_model(self.conference_model)
            index = next((i for i, conference in enumerate(conferences) if conference.id == selected_id), 0)
            self.conference_row.set_selected(index)
        finally:
            self._updating_conference_row = False

    def _rebuild_team_row(self, sport_id: str, settings: dict | None = None, teams: tuple[TeamInfo, ...] | None = None) -> None:
        settings = settings or self._normalized_action_settings(self.get_settings())
        conference_id = self._conference_for_sport(sport_id, settings)
        teams = self._teams_for_sport(sport_id, conference_id) if teams is None else teams
        if not teams:
            teams = (TeamInfo("TEAM", "TEAM", "Loading teams…"),)
        self._config_teams = teams
        selected_key = str((settings.get("team_by_sport") or {}).get(sport_id) or self._default_team_key(sport_id))
        self._updating_team_row = True
        try:
            self.team_model = Gtk.StringList.new([f"{team.abbreviation} — {team.name}" for team in teams])
            self.team_row.set_title(SPORT_BY_ID[sport_id].team_label)
            self.team_row.set_model(self.team_model)
            index = next((i for i, team in enumerate(teams) if team.key == selected_key), 0)
            self.team_row.set_selected(index)
        finally:
            self._updating_team_row = False

    def _on_sport_changed(self, row, _pspec) -> None:
        index = int(row.get_selected())
        if not (0 <= index < len(SPORTS)):
            return
        sport_id = SPORTS[index].id
        settings = self._normalized_action_settings(self.get_settings())
        settings["sport_id"] = sport_id
        team_by_sport = dict(settings.get("team_by_sport") or {})
        team_by_sport.setdefault(sport_id, self._default_team_key(sport_id))
        settings["team_by_sport"] = team_by_sport
        conference_by_sport = dict(settings.get("conference_by_sport") or {})
        if SPORT_BY_ID[sport_id].has_conferences:
            conference_by_sport.setdefault(sport_id, "all")
        settings["conference_by_sport"] = conference_by_sport
        self.set_settings(settings)
        self._unsubscribe_current_manager()
        self._apply_settings(settings)
        with self._snapshot_lock:
            self._snapshot = None
            self._snapshots = ()
            self._manual_event_id = None
        self._rebuild_conference_row(sport_id, settings)
        self._rebuild_team_row(sport_id, settings)
        self._sync_style_rows_for_sport(sport_id)
        self._last_render = None
        self._dirty = True
        self._draw_loading(self._selected_abbreviation())
        self._subscribe_to_poll_manager(force_refresh=True)
        if SPORT_BY_ID[sport_id].provider == "espn":
            if SPORT_BY_ID[sport_id].has_conferences:
                self._refresh_conferences_async(sport_id)
            self._refresh_teams_async(sport_id, self._conference_for_sport(sport_id, settings))

    def _on_conference_changed(self, row, _pspec) -> None:
        if self._updating_conference_row:
            return
        with self._settings_lock:
            sport_id = self._sport_id
        conferences = self._config_conferences
        if not conferences:
            return
        index = int(row.get_selected())
        if not (0 <= index < len(conferences)):
            return
        conference_id = conferences[index].id
        settings = self._normalized_action_settings(self.get_settings())
        conference_by_sport = dict(settings.get("conference_by_sport") or {})
        conference_by_sport[sport_id] = conference_id
        settings["conference_by_sport"] = conference_by_sport
        self.set_settings(settings)
        with self._settings_lock:
            self._conference_id = conference_id
        # Show cached conference membership immediately when available; otherwise
        # display a loading row until ESPN returns the current membership.
        self._rebuild_team_row(sport_id, settings)
        self._refresh_teams_async(sport_id, conference_id)

    def _on_team_changed(self, row, _pspec) -> None:
        if self._updating_team_row:
            return
        index = int(row.get_selected())
        if not (0 <= index < len(self._config_teams)):
            return
        team = self._config_teams[index]
        with self._settings_lock:
            sport_id = self._sport_id
        settings = self._normalized_action_settings(self.get_settings())
        team_by_sport = dict(settings.get("team_by_sport") or {})
        team_by_sport[sport_id] = team.key
        settings["team_by_sport"] = team_by_sport
        self.set_settings(settings)
        self._unsubscribe_current_manager()
        with self._settings_lock:
            self._team_key = team.key
        with self._snapshot_lock:
            self._snapshot = None
            self._snapshots = ()
            self._manual_event_id = None
        self._last_render = None
        self._dirty = True
        self._draw_loading(team.abbreviation)
        self._subscribe_to_poll_manager(force_refresh=True)
        self._ensure_logo_async(sport_id, team)

    def _refresh_conferences_async(self, sport_id: str) -> None:
        if not SPORT_BY_ID[sport_id].has_conferences:
            return
        def worker():
            try:
                conferences = fetch_conferences(sport_id, force=False)
            except Exception as exc:
                log.debug(f"Sports Scores [{sport_id}]: conference catalog refresh failed: {exc}")
                return
            GLib.idle_add(self._apply_refreshed_conferences, sport_id, conferences)
        threading.Thread(target=worker, name=f"SportsConferences-{sport_id}", daemon=True).start()

    def _apply_refreshed_conferences(self, sport_id: str, conferences):
        with self._settings_lock:
            if self._sport_id != sport_id:
                return False
        if not hasattr(self, "conference_row"):
            return False
        settings = self._normalized_action_settings(self.get_settings())
        current_id = self._conference_for_sport(sport_id, settings)
        valid_ids = {conference.id for conference in conferences}
        conference_changed = current_id not in valid_ids
        if conference_changed:
            current_id = "all"
            conference_by_sport = dict(settings.get("conference_by_sport") or {})
            conference_by_sport[sport_id] = current_id
            settings["conference_by_sport"] = conference_by_sport
            self.set_settings(settings)
            with self._settings_lock:
                self._conference_id = current_id
        self._rebuild_conference_row(sport_id, settings, conferences=conferences)
        if conference_changed:
            self._rebuild_team_row(sport_id, settings)
            self._refresh_teams_async(sport_id, current_id)
        return False

    def _refresh_teams_async(self, sport_id: str, conference_id: str | None = None) -> None:
        conference_id = conference_id or "all"
        def worker():
            try:
                teams = fetch_teams(sport_id, force=False, conference_id=conference_id)
            except Exception as exc:
                log.debug(f"Sports Scores [{sport_id}/{conference_id}]: team catalog refresh failed: {exc}")
                return
            GLib.idle_add(self._apply_refreshed_team_catalog, sport_id, conference_id, teams)
        threading.Thread(target=worker, name=f"SportsTeams-{sport_id}-{conference_id}", daemon=True).start()

    def _apply_refreshed_team_catalog(self, sport_id: str, conference_id: str, teams: tuple[TeamInfo, ...]):
        with self._settings_lock:
            if self._sport_id != sport_id:
                return False
            current_conference = self._conference_id
        if SPORT_BY_ID[sport_id].has_conferences and current_conference != conference_id:
            return False
        if not hasattr(self, "team_row"):
            return False

        settings = self._normalized_action_settings(self.get_settings())
        current_key = str((settings.get("team_by_sport") or {}).get(sport_id) or "")
        valid_keys = {team.key for team in teams}
        team_changed = False
        if teams and current_key not in valid_keys:
            # A conference filter may make the previous team invalid. Select the
            # first current member rather than leaving the button subscribed to a
            # hidden/nonexistent placeholder. Conference membership itself is live.
            selected = teams[0]
            team_by_sport = dict(settings["team_by_sport"])
            team_by_sport[sport_id] = selected.key
            settings["team_by_sport"] = team_by_sport
            self.set_settings(settings)
            with self._settings_lock:
                self._team_key = selected.key
            current_key = selected.key
            team_changed = True

        self._rebuild_team_row(sport_id, settings, teams=teams)
        selected = next((team for team in teams if team.key == current_key), None)
        if selected:
            self._ensure_logo_async(sport_id, selected)
        if team_changed:
            self._unsubscribe_current_manager()
            with self._snapshot_lock:
                self._snapshot = None
                self._snapshots = ()
                self._manual_event_id = None
            self._last_render = None
            self._dirty = True
            self._draw_loading(selected.abbreviation if selected else current_key)
            self._subscribe_to_poll_manager(force_refresh=True)
        return False

    def _on_live_refresh_changed(self, row, *args) -> None:
        value = int(row.get_value())
        settings = self._normalized_action_settings(self.get_settings())
        settings["live_refresh_seconds"] = value
        self.set_settings(settings)
        with self._settings_lock:
            self._live_refresh_seconds = value
        self._subscribe_to_poll_manager(force_refresh=False)

    def _on_idle_refresh_changed(self, row, *args) -> None:
        value = int(row.get_value())
        settings = self._normalized_action_settings(self.get_settings())
        settings["idle_refresh_seconds"] = value
        self.set_settings(settings)
        with self._settings_lock:
            self._idle_refresh_seconds = value
        self._subscribe_to_poll_manager(force_refresh=False)

    def _on_logo_opacity_changed(self, scale, *args):
        self._set_sport_display_setting("logo_opacity", int(round(scale.get_value())))

    # --- per-sport shared visual settings ------------------------------------------
    def _display_defaults(self):
        return {
            "top_text_size": self.DEFAULT_TOP_TEXT_SIZE,
            "center_text_size": self.DEFAULT_CENTER_TEXT_SIZE,
            "bottom_text_size": self.DEFAULT_BOTTOM_TEXT_SIZE,
            "logo_opacity": self.DEFAULT_LOGO_OPACITY,
        }

    def _display_bounds(self):
        return {"logo_opacity": (0, 100)}

    def _style_storage_key(self, sport_id: str, key: str) -> str:
        return f"display_{sport_id}_{key}"

    def _load_sport_display_settings(self, sport_id: str, legacy_action_settings: dict | None = None) -> dict[str, int]:
        # Typography is intentionally fixed at generous maximums; _fit_font shrinks
        # each line only when needed to stay inside the key's horizontal boundary.
        defaults = self._display_defaults()
        result = {
            "top_text_size": defaults["top_text_size"],
            "center_text_size": defaults["center_text_size"],
            "bottom_text_size": defaults["bottom_text_size"],
        }
        plugin_settings = dict(self.plugin_base.get_settings() or {})
        storage = self._style_storage_key(sport_id, "logo_opacity")
        fallback = defaults["logo_opacity"]
        if sport_id == "mlb" and storage not in plugin_settings and "logo_opacity" in plugin_settings:
            fallback = plugin_settings.get("logo_opacity", fallback)
        if legacy_action_settings and "logo_opacity" in legacy_action_settings:
            fallback = legacy_action_settings.get("logo_opacity", fallback)
        value = self._bounded_int(plugin_settings.get(storage, fallback), 0, 100, defaults["logo_opacity"])
        result["logo_opacity"] = value
        if plugin_settings.get(storage) != value:
            plugin_settings[storage] = value
            self.plugin_base.set_settings(plugin_settings)
        return result

    def _set_sport_display_setting(self, key: str, value: int) -> None:
        if key != "logo_opacity":
            return
        with self._settings_lock:
            sport_id = self._sport_id
        value = self._bounded_int(value, 0, 100, self.DEFAULT_LOGO_OPACITY)
        plugin_settings = dict(self.plugin_base.get_settings() or {})
        plugin_settings[self._style_storage_key(sport_id, key)] = value
        self.plugin_base.set_settings(plugin_settings)
        display = self._load_sport_display_settings(sport_id)
        with self.__class__._instances_lock:
            instances = list(self.__class__._instances)
        for instance in instances:
            with instance._settings_lock:
                same_sport = instance._sport_id == sport_id
            if same_sport:
                instance._apply_sport_display_settings(display)

    def _apply_sport_display_settings(self, display: dict[str, int]) -> None:
        with self._settings_lock:
            self._top_text_size = self.DEFAULT_TOP_TEXT_SIZE
            self._center_text_size = self.DEFAULT_CENTER_TEXT_SIZE
            self._bottom_text_size = self.DEFAULT_BOTTOM_TEXT_SIZE
            self._logo_opacity = display["logo_opacity"]
        self._request_style_redraw()

    def _sync_style_rows_for_sport(self, sport_id: str) -> None:
        display = self._load_sport_display_settings(sport_id)
        if hasattr(self, "logo_opacity_row"):
            subtitle = self._global_style_subtitle(sport_id)
            self.logo_opacity_row.set_subtitle(subtitle + "; 0 = invisible, 100 = opaque")
            self.logo_opacity_scale.set_value(display["logo_opacity"])

    def _global_style_subtitle(self, sport_id: str) -> str:
        return f"Global — applies to every {SPORT_BY_ID[sport_id].label} score key"

    # --- polling -------------------------------------------------------------------
    def _manager_and_key(self):
        with self._settings_lock:
            sport_id, team_key = self._sport_id, self._team_key
        if sport_id == "mlb":
            return MLB_POLL_MANAGER, int(team_key)
        return get_espn_poll_manager(sport_id), team_key.upper()

    def _unsubscribe_current_manager(self) -> None:
        manager = self._subscribed_manager
        if manager is not None:
            manager.unsubscribe(self)
            self._subscribed_manager = None

    def _subscribe_to_poll_manager(self, force_refresh: bool = False) -> None:
        manager, key = self._manager_and_key()
        if self._subscribed_manager is not None and self._subscribed_manager is not manager:
            self._subscribed_manager.unsubscribe(self)
        self._subscribed_manager = manager
        with self._settings_lock:
            live, idle = self._live_refresh_seconds, self._idle_refresh_seconds
        manager.subscribe(self, key=key, live_interval=live, idle_interval=idle,
                          callback_name="_on_shared_poll_update", force_refresh=force_refresh)

    def _on_shared_poll_update(self, update: SportTeamUpdate) -> None:
        if not update.snapshots:
            return
        with self._settings_lock:
            current_sport = self._sport_id
        snapshots = tuple(snapshot for snapshot in update.snapshots if snapshot.sport_id == current_sport)
        if not snapshots:
            return
        with self._snapshot_lock:
            by_id = {s.event_id: s for s in snapshots if s.event_id is not None}
            if len(snapshots) <= 1:
                self._manual_event_id = None
                displayed = snapshots[0]
            elif self._manual_event_id is not None and self._manual_event_id in by_id:
                displayed = by_id[self._manual_event_id]
            elif update.preferred_event_id is not None and update.preferred_event_id in by_id:
                self._manual_event_id = None
                displayed = by_id[update.preferred_event_id]
            else:
                self._manual_event_id = None
                displayed = snapshots[-1]
            self._snapshots = snapshots
            self._snapshot = displayed
        if displayed.logo_url:
            self._ensure_logo_async(displayed.sport_id, TeamInfo(displayed.selected_team_key, displayed.selected_abbr, displayed.selected_abbr, displayed.logo_url, displayed.team_url))
        self._dirty = True

    # --- input actions --------------------------------------------------------------
    def _toggle_game(self, _data=None) -> None:
        with self._snapshot_lock:
            snapshots = self._snapshots
            current = self._snapshot
            if current is None or len(snapshots) <= 1:
                return
            try:
                index = snapshots.index(current)
            except ValueError:
                index = 0
            next_snapshot = snapshots[(index + 1) % len(snapshots)]
            self._manual_event_id = next_snapshot.event_id
            self._snapshot = next_snapshot
        self._last_render = None
        self._render_snapshot(next_snapshot)
        self._dirty = False

    def _open_dynamic_link(self, _data=None) -> None:
        with self._snapshot_lock:
            snapshot = self._snapshot
        with self._settings_lock:
            sport_id = self._sport_id
        target_url = None
        if snapshot is not None:
            if snapshot.phase in {"live", "delayed"}:
                target_url = snapshot.event_url
                # ESPN does not always expose a usable game link for UFL. The
                # official UFL scores hub is a reliable live-game fallback.
                if not target_url and sport_id == "ufl":
                    target_url = "https://www.theufl.com/scores"
            else:
                target_url = snapshot.team_url
        if not target_url:
            selected = self._selected_team_info()
            target_url = selected.site_url if selected else None
        if not target_url and sport_id == "ufl":
            target_url = "https://www.theufl.com/scores"
        if not target_url:
            log.warning("Sports Scores: no URL available for the selected team/game")
            return
        try:
            Gio.AppInfo.launch_default_for_uri(target_url, None)
        except Exception as exc:
            log.warning(f"Sports Scores: could not open {target_url}: {exc}")

    # --- rendering -----------------------------------------------------------------
    def _display_lines(self, s: SportSnapshot) -> tuple[str, str, str]:
        if s.phase == "offseason":
            return s.selected_abbr, "OFFSEASON", ""
        if s.phase == "no_game":
            return s.selected_abbr, "NO GAME", ""
        if s.phase == "error":
            return s.selected_abbr, f"{s.sport_id.upper()} ERR", "RETRYING"

        opponent = s.opponent_abbr or "???"

        if s.is_home is True:
            left_abbr = opponent
            right_abbr = s.selected_abbr
            left_score = s.opponent_score
            right_score = s.selected_score
        elif s.is_home is False:
            left_abbr = s.selected_abbr
            right_abbr = opponent
            left_score = s.selected_score
            right_score = s.opponent_score
        else:
            # Fall back to the legacy selected-team-first order if the
            # provider does not supply home/away information.
            left_abbr = s.selected_abbr
            right_abbr = opponent
            left_score = s.selected_score
            right_score = s.opponent_score

        matchup = f"{left_abbr} vs {right_abbr}"
        tag = f"G{s.game_number}" if s.game_count > 1 and s.game_number is not None else ""
        if s.phase == "preview":
            return matchup, s.start_time or "SCHEDULED", f"{tag} {s.start_date or ''}".strip()
        if s.phase == "postponed":
            return matchup, "POSTPONED", tag
        score = f"{self._score(left_score)} - {self._score(right_score)}"
        if s.phase == "final":
            return matchup, score, f"{tag} {s.status_text or 'FINAL'}".strip()
        if s.phase == "delayed":
            return matchup, score, f"{tag} {s.status_text or 'DELAYED'}".strip()
        if s.phase == "live":
            return matchup, score, f"{tag} {s.status_text or 'LIVE'}".strip()
        detail = (s.detail or s.phase).upper()[:16]
        return matchup, score, f"{tag} {detail}".strip()

    def _render_snapshot(self, s: SportSnapshot) -> None:
        top, center, bottom = self._display_lines(s)
        center_style = "score" if s.phase in {"live", "final", "delayed"} else "status"
        if s.stale:
            bottom = f"{bottom} *".strip() if bottom else "STALE"
        with self._settings_lock:
            style = (self._top_text_size, self._center_text_size, self._bottom_text_size, self._logo_opacity)
        key = (s.sport_id, s.selected_team_key, top, center, bottom, center_style, style)
        if key == self._last_render:
            return
        self._last_render = key
        image = self._build_score_tile(s.sport_id, s.selected_team_key, top, center, bottom, center_style, s.logo_url)
        self.set_media(image=image, size=1.0, valign=0.5, halign=0.5, update=True)

    def _draw_loading(self, abbreviation: str | None = None) -> None:
        with self._settings_lock:
            sport_id, team_key = self._sport_id, self._team_key
        selected = self._selected_team_info()
        abbreviation = abbreviation or (selected.abbreviation if selected else self._selected_abbreviation())
        logo_url = selected.logo_url if selected else None
        if selected is not None and sport_id != "mlb":
            self._ensure_logo_async(sport_id, selected)
        image = self._build_score_tile(sport_id, team_key, abbreviation, "LOADING", sport_id.upper(), "status", logo_url)
        self._last_render = (sport_id, team_key, abbreviation, "LOADING", sport_id.upper(), "status", logo_url)
        self.set_media(image=image, size=1.0, valign=0.5, halign=0.5, update=True)

    def _build_score_tile(self, sport_id: str, team_key: str, top: str, center: str, bottom: str, center_style: str, logo_url: str | None) -> Image.Image:
        canvas = Image.new("RGBA", (256, 256), (8, 8, 10, 255))
        with self._settings_lock:
            top_size, center_size, bottom_size, opacity = self._top_text_size, self._center_text_size, self._bottom_text_size, self._logo_opacity
        logo_path = self._team_logo_path(sport_id, team_key)
        logo = None
        try:
            if logo_path and os.path.exists(logo_path):
                with Image.open(logo_path) as source:
                    logo = source.convert("RGBA")
        except Exception as exc:
            log.debug(f"Sports Scores: could not load logo {logo_path}: {exc}")
        if logo is None and logo_url:
            team = TeamInfo(team_key, top.split(" vs ")[0], top.split(" vs ")[0], logo_url)
            self._ensure_logo_async(sport_id, team)
        if logo is not None:
            logo = self._prepare_logo_for_dark_tile(logo, sport_id, team_key, opacity)
            x = (256 - logo.width) // 2; y = (256 - logo.height) // 2 + 2
            canvas.alpha_composite(logo, (x, y))

        draw = ImageDraw.Draw(canvas); white=(255,255,255,255); stroke=(0,0,0,210)
        status_size = max(18, round(center_size * 48 / 82))
        requested_center = center_size if center_style == "score" else status_size
        top_font = self._fit_font(draw, top, top_size, 230, 4)
        center_font = self._fit_font(draw, center, requested_center, 232, 4)
        bottom_font = self._fit_font(draw, bottom, bottom_size, 230, 4)
        self._draw_centered_text(draw, (128,26), top, top_font, white, stroke, "ma")
        self._draw_centered_text(draw, (128,128), center, center_font, white, stroke, "mm")
        self._draw_centered_text(draw, (128,230), bottom, bottom_font, white, stroke, "ms")
        return canvas

    def _prepare_logo_for_dark_tile(self, logo: Image.Image, sport_id: str, team_key: str, opacity: int) -> Image.Image:
        alpha=logo.getchannel("A"); bbox=alpha.getbbox()
        if bbox is not None: logo=logo.crop(bbox)
        logo.thumbnail((164,164), Image.Resampling.LANCZOS)
        if sport_id == "mlb":
            try: team_id=int(team_key)
            except (TypeError,ValueError): team_id=-1
            if team_id in self.LOGO_COLOR_OVERRIDES:
                rgb=self.LOGO_COLOR_OVERRIDES[team_id]; alpha=logo.getchannel("A")
                recolored=Image.new("RGBA", logo.size, (*rgb,0)); recolored.putalpha(alpha); logo=recolored
            elif team_id == 142:
                logo=self._lighten_blue_dominant_pixels(logo,(70,130,220))
            else:
                c,b=self.LOGO_ENHANCE_OVERRIDES.get(team_id,(1.0,1.0))
                if c != 1.0: logo=ImageEnhance.Color(logo).enhance(c)
                if b != 1.0: logo=ImageEnhance.Brightness(logo).enhance(b)
        else:
            normalized_key = str(team_key).upper()
            selected = team_info(sport_id, normalized_key)
            team_name = (selected.name if selected else "").lower()
            force_white = (sport_id, normalized_key) in self.SPORT_LOGO_WHITE_KEYS
            force_white = force_white or "juventus" in team_name or "tottenham" in team_name
            if force_white:
                alpha = logo.getchannel("A")
                recolored = Image.new("RGBA", logo.size, (255,255,255,0))
                recolored.putalpha(alpha)
                logo = recolored
            else:
                brightness = self.SPORT_LOGO_BRIGHTNESS.get((sport_id, normalized_key), 1.0)
                if sport_id == "nhl" and (normalized_key == "WSH" or "washington capitals" in team_name):
                    brightness = max(brightness, 2.0)
                if brightness != 1.0:
                    logo = ImageEnhance.Brightness(logo).enhance(brightness)
                logo = self._add_visibility_outline_if_dark(logo)
        alpha=logo.getchannel("A").point(lambda value:int(value*(opacity/100.0))); logo.putalpha(alpha)
        return logo

    # --- logo cache ----------------------------------------------------------------
    def _team_logo_path(self, sport_id: str, team_key: str) -> str:
        if sport_id == "mlb":
            return os.path.join(self.plugin_base.PATH, "assets", "team_logos", f"{team_key}.png")
        cache_root = Path(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))) / "streamcontroller-sports-scores" / "logos" / sport_id
        safe = "".join(ch for ch in team_key if ch.isalnum() or ch in "-_" ) or "team"
        return str(cache_root / f"{safe}.png")

    def _ensure_logo_async(self, sport_id: str, team: TeamInfo) -> None:
        if sport_id == "mlb" or not team.logo_url:
            return
        path = self._team_logo_path(sport_id, team.key)
        if os.path.exists(path):
            return
        token=(sport_id,team.key)
        with self.__class__._logo_lock:
            if token in self.__class__._logo_inflight: return
            self.__class__._logo_inflight.add(token)
        def worker():
            try:
                request=Request(team.logo_url, headers={
                    "User-Agent":"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 SportsScores/0.3.8",
                    "Accept":"image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                    "Referer":"https://www.espn.com/",
                })
                with urlopen(request, timeout=12) as response:
                    raw=response.read()
                if not raw:
                    raise ValueError("empty logo response")
                from io import BytesIO
                with Image.open(BytesIO(raw)) as source:
                    image=source.convert("RGBA")
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                image.save(path, "PNG")
                with self.__class__._instances_lock:
                    targets=list(self.__class__._instances)
                for instance in targets:
                    with instance._settings_lock:
                        matches=instance._sport_id==sport_id and instance._team_key==team.key
                    if matches: GLib.idle_add(instance._request_style_redraw)
            except Exception as exc:
                log.debug(f"Sports Scores [{sport_id}]: logo download failed for {team.key}: {exc}")
            finally:
                with self.__class__._logo_lock: self.__class__._logo_inflight.discard(token)
        threading.Thread(target=worker,name=f"SportsLogo-{sport_id}-{team.key}",daemon=True).start()

    # --- helpers -------------------------------------------------------------------
    def _conference_for_sport(self, sport_id: str, settings: dict | None = None) -> str:
        if not SPORT_BY_ID[sport_id].has_conferences:
            return "all"
        settings = settings or self._normalized_action_settings(self.get_settings())
        return str((settings.get("conference_by_sport") or {}).get(sport_id) or "all")

    def _teams_for_sport(self, sport_id: str, conference_id: str | None = None) -> tuple[TeamInfo, ...]:
        if sport_id == "mlb":
            return tuple(TeamInfo(str(team.id), team.abbreviation, team.name, None, team.site_url) for team in TEAMS)
        if SPORT_BY_ID[sport_id].has_conferences:
            return cached_teams_for_conference(sport_id, conference_id or "all")
        return cached_teams(sport_id)

    def _default_team_key(self, sport_id: str) -> str:
        if sport_id == "mlb":
            return str(self.DEFAULT_TEAM_ID)
        teams = self._teams_for_sport(sport_id, "all")
        return teams[0].key if teams else "TEAM"

    def _selected_team_info(self) -> TeamInfo | None:
        with self._settings_lock: sport_id,team_key=self._sport_id,self._team_key
        if sport_id == "mlb":
            try: team=TEAM_BY_ID.get(int(team_key))
            except (TypeError,ValueError): team=None
            return TeamInfo(str(team.id),team.abbreviation,team.name,None,team.site_url) if team else None
        return team_info(sport_id,team_key)

    def _selected_abbreviation(self) -> str:
        team=self._selected_team_info()
        with self._settings_lock: team_key=self._team_key
        return team.abbreviation if team else str(team_key).upper()[:6]

    def _sport_index(self, sport_id: str) -> int:
        return next((i for i,sport in enumerate(SPORTS) if sport.id==sport_id),0)

    def _request_style_redraw(self):
        self._last_render=None; self._dirty=True
        with self._snapshot_lock: snapshot=self._snapshot
        if snapshot is None: self._draw_loading()
        else: self._render_snapshot(snapshot)
        self._dirty=False
        return False

    def _clear_runtime_labels(self) -> None:
        state=self.get_state()
        if state is None: return
        try:
            empty=KeyLabel(controller_input=state.controller_input,text="")
            for position in ("top","center","bottom"):
                state.label_manager.set_action_label(label=empty,position=position,update=False)
            self.get_input().update()
        except Exception as exc:
            log.debug(f"Sports Scores: could not clear runtime labels: {exc}")

    @staticmethod
    def _score(value): return "-" if value is None else str(value)

    _font_path_cache: dict = {}

    @classmethod
    def _font_path(cls,bold=False):
        # StreamController's Flatpak runtime ships DejaVu, but a native host
        # (e.g. Ballista) may not, so also try other common sans fonts and
        # fontconfig before giving up.
        if bold in cls._font_path_cache:
            return cls._font_path_cache[bold]
        suffix="-Bold" if bold else ""
        candidates=[]
        for directory in ("/usr/share/fonts/truetype/dejavu","/usr/share/fonts/dejavu","/usr/share/fonts/TTF"):
            candidates.append(f"{directory}/DejaVuSans{suffix}.ttf")
        candidates += [
            f"/usr/share/fonts/noto/NotoSans-{'Bold' if bold else 'Regular'}.ttf",
            f"/usr/share/fonts/truetype/noto/NotoSans-{'Bold' if bold else 'Regular'}.ttf",
            f"/usr/share/fonts/liberation/LiberationSans-{'Bold' if bold else 'Regular'}.ttf",
            f"/usr/share/fonts/truetype/liberation/LiberationSans-{'Bold' if bold else 'Regular'}.ttf",
        ]
        path=next((p for p in candidates if os.path.exists(p)),"")
        if not path:
            try:
                import subprocess
                out=subprocess.run(["fc-match","-f","%{file}",f"DejaVu Sans:{'bold' if bold else 'regular'}"],
                                   capture_output=True,text=True,timeout=3).stdout.strip()
                if out and os.path.exists(out): path=out
            except Exception:
                pass
        cls._font_path_cache[bold]=path
        return path

    @classmethod
    def _load_font(cls,size,bold=False):
        path=cls._font_path(bold)
        if path:
            try: return ImageFont.truetype(path,size=int(size))
            except OSError: pass
        try:
            # Pillow >= 10.1: a scalable default font that honours the size
            return ImageFont.load_default(size=int(size))
        except TypeError:
            return ImageFont.load_default()

    def _fit_font(self,draw,text,requested_size,max_width,stroke_width=0):
        size=max(8,int(requested_size))
        while size>8:
            font=self._load_font(size)
            if not text: return font
            bbox=draw.textbbox((0,0),text,font=font,stroke_width=stroke_width)
            if bbox[2]-bbox[0] <= max_width: return font
            size-=1
        return self._load_font(8)

    @staticmethod
    def _draw_centered_text(draw,xy,text,font,fill,stroke_fill,anchor="mm"):
        if text:
            draw.text(xy,text,font=font,fill=fill,anchor=anchor,stroke_width=4,stroke_fill=stroke_fill)

    @staticmethod
    def _add_visibility_outline_if_dark(logo: Image.Image) -> Image.Image:
        """Add a subtle white edge only when a mark is predominantly very dark.

        College catalogs contain hundreds of school marks and some are effectively
        black/navy on the plugin's near-black background.  A conditional edge keeps
        original colors intact while making those marks readable without maintaining
        a school-by-school brightness table.
        """
        rgba = logo.convert("RGBA")
        samples = []
        for r, g, b, a in rgba.getdata():
            if a < 48:
                continue
            samples.append((0.2126 * r) + (0.7152 * g) + (0.0722 * b))
        if not samples or (sum(samples) / len(samples)) >= 72:
            return rgba
        pad = 5
        padded = Image.new("RGBA", (rgba.width + pad * 2, rgba.height + pad * 2), (0, 0, 0, 0))
        padded.alpha_composite(rgba, (pad, pad))
        alpha = padded.getchannel("A")
        expanded = alpha.filter(ImageFilter.MaxFilter(9))
        edge = ImageChops.subtract(expanded, alpha).point(lambda value: int(value * 0.72))
        outline = Image.new("RGBA", padded.size, (255, 255, 255, 0))
        outline.putalpha(edge)
        outline.alpha_composite(padded)
        return outline

    @staticmethod
    def _lighten_blue_dominant_pixels(logo,replacement):
        logo=logo.copy(); pixels=logo.load()
        for y in range(logo.height):
            for x in range(logo.width):
                r,g,b,a=pixels[x,y]
                if a and b>r and b>g and max(r,g,b)<120:
                    pixels[x,y]=(*replacement,a)
        return logo

    @staticmethod
    def _bounded_int(value,minimum,maximum,fallback):
        try: value=int(value)
        except (TypeError,ValueError): value=fallback
        return max(minimum,min(maximum,value))
