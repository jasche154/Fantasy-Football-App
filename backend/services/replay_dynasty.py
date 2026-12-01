"""Replay League: the season as a dynasty league prices it.

A dynasty league keeps its players for good, so it prices them on that year's dynasty startup ADP
(SeasonData.dynasty_adp), not the one-season list. `for_league` is the one place a league's season passes
through on its way to the engine and the views.
"""
from services.replay_pool import SeasonData
from services.replay_state import Settings


def view(data: SeasonData) -> SeasonData:
    """`data` with every player's ADP his dynasty one. Placeholder: unchanged until the dynasty lists are read."""
    return data


def for_league(data: SeasonData, settings: Settings) -> SeasonData:
    """The season this league plays: the dynasty view for a dynasty league, `data` itself for any other."""
    return view(data) if settings.mode == "dynasty" else data
