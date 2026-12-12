import os
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from src.backend.DeckManagement.InputIdentifier import Input
from src.backend.PluginManager.ActionHolder import ActionHolder
from src.backend.PluginManager.ActionInputSupport import ActionInputSupport
from src.backend.PluginManager.PluginBase import PluginBase
from .plugin.actions.LiveSportsScore import LiveSportsScore


class SportsScoresPlugin(PluginBase):
    """Sports Scores plugin entry point."""
    def __init__(self):
        super().__init__()
        icon_path = os.path.join(self.PATH, "assets", "sports-scores-symbolic.svg")
        icon = Gtk.Image.new_from_file(icon_path)
        self.live_score_holder = ActionHolder(
            plugin_base=self,
            action_core=LiveSportsScore,
            action_id_suffix="LiveScore",
            action_name="Live Sports Score",
            icon=icon,
            min_app_version="1.5.0-beta.9",
            action_support={Input.Key: ActionInputSupport.SUPPORTED},
            description="Shows one selected team's current or next game. Short release toggles same-day G1/G2 when present; long press opens the live game page or team site.",
            requirements="Internet access to MLB Stats API and ESPN scoreboard/team feeds; college football, basketball, and baseball team lists can be filtered by conference.",
            settings_schema={
                "sport_id": {"type": "string", "default": "mlb"},
                "team_by_sport": {"type": "object", "default": {"mlb": "109"}},
                "conference_by_sport": {"type": "object", "default": {"ncaaf": "all", "ncaab": "all", "ncaabaseball": "all"}},
                "live_refresh_seconds": {"type": "integer", "default": 15},
                "idle_refresh_seconds": {"type": "integer", "default": 90},
            },
        )
        self.add_action_holder(self.live_score_holder)
        self.register(
            plugin_name="Sports Scores",
            github_repo="https://github.com/Mattdubs9699/SportsScores",
            plugin_version="0.3.8",
            app_version="1.5.0-beta.16",
        )
