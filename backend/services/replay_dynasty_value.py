"""Replay League: what a dynasty league pays on top of the one-season chart, for age and for draft capital.

Only a season marked `dynasty` (replay_dynasty.view, so only `Settings.mode == "dynasty"` leagues) is moved;
replay_chart.base_charts reads both every week, before the injury freeze and news, so the healthy chart, the frozen
value of a hurt player and the preseason `pre_chart` all carry them:

- `lifted`: his one-season value as the dynasty market pays for his age: replay_dynasty_age.saturated by `factor`
  (replay_dynasty_age.multiplier(position, age)), the multiple far below the top of the scale, less near it and never
  past it, so no two players meet at CHART_MAX. Preseason fact (the age on September 1), so the same all season.
- `floor`: a player in his first two seasons with a place on his rookie season's rookie-draft list
  (SeasonData.rookie_pick) is worth at least what the market pays for that rookie pick (replay_picks.curve, the
  curve draft picks are traded on), fading linearly to nothing over FLOOR_GAMES of his NFL games (his games
  before this season, a preseason fact, plus this season's played so far, point in time).

The floor is the pick's own price, so drafting a rookie with a pick and trading the two back and forth gains
nothing: the rookie is never priced below the pick the market spends on him.
"""
from collections import Counter

from services import replay_dynasty_age
from services.replay_pool import SeasonData

# Hand-set, a deliberate exception to "fitted, not hand-set": the user asked that a fresh high pick be worth his
# draft slot "in his first two seasons", so draft capital fades over two seasons of games (17 a season). No market
# prices how fast a rookie's draft capital wears off separately from what he did, so there is nothing to fit on.
FLOOR_GAMES = 34


def factor(data: SeasonData, player_id: int, position: str) -> float:
    """The age multiple on his one-season chart; 1.0 outside a dynasty league or for an unknown age."""
    return replay_dynasty_age.multiplier(position, data.age.get(player_id)) if data.dynasty else 1.0


def lifted(data: SeasonData, player_id: int, position: str, share: float) -> float:
    """`share` (his one-season value over the top of the scale) as a dynasty league pays for his age; `share` itself
    outside one."""
    return replay_dynasty_age.saturated(share, factor(data, player_id, position)) if data.dynasty else share


def floors(data: SeasonData, preseason: bool = False, superflex: bool = False) -> dict[int, float]:
    """{player: the least he is worth for his draft capital} (module docstring) for the players a rookie list placed
    in their first two seasons; empty outside a dynasty league. `preseason`: before any of this season's games
    (pre_chart); otherwise his games in `data` (as of the week valued) count too. `superflex`: a league that starts
    two QBs, where a rookie QB's draft capital is the place its own rookie draft gives him
    (replay_rookie_draft.superflex_places: Burrow 4th, Tua 7th, Herbert 10th in 2020, not 11th, 15th and 19th on
    the 1-QB list), so the pick spent on him there is never worth more than he is. shortcut: a second-year QB keeps
    his 1-QB place (his class is not this season's), upgrade with the class's places if second-year QBs matter."""
    if not data.dynasty or not data.rookie_pick:
        return {}
    from services import replay_picks, replay_picks_fit     # they import replay_chart, which imports this module
    from services.replay_rookie_draft import superflex_places

    played = Counter(pid for pid, _ in data.actual if pid in data.rookie_pick) if not preseason else Counter()
    curve = replay_picks.curve()
    # the draft-time cut: the class the rookie draft ranked, so a rookie who joins the pool later moves no place
    places = superflex_places(data.as_of(0)) if superflex else {}
    return {pid: replay_picks_fit.at(curve, min(place, places.get(pid, place)))
            * max(0.0, 1 - (before + played[pid]) / FLOOR_GAMES)
            for pid, (place, before) in data.rookie_pick.items()}


# Hand-set within a real-market check, a deliberate exception to "fitted, not hand-set": the share of a dynasty value
# that rides on this season, for a player the dynasty market prices like a one-season league (age multiple 1.0); an
# age multiple m makes it SEASON_SHARE / m (an old player's value is mostly this season, a young one's mostly later).
# Check (dynasty startup lists 2019-25 against the year before, each player against healthy players of his position
# within a year of his age): the 7 who opened a season on IR/PUP and missed 6+ weeks kept 0.56 of their value (log
# standard error 0.36), the 5 who missed it all 0.70; mostly 26-28 year-old backs and receivers (m about 0.8-0.9), for
# whom 0.30 / m takes 33-37%. Real dynasty markets mark a season-ending August injury down by about 15-40%.
SEASON_SHARE = 0.30


def season_share(data: SeasonData, player_id: int, position: str, left: float) -> float:
    """0-1: the share of his dynasty value this season still carries, `left` the share of his team's games still to
    play (module docstring of SEASON_SHARE)."""
    return min(1.0, SEASON_SHARE / max(factor(data, player_id, position), SEASON_SHARE)) * min(1.0, max(0.0, left))


def injured(data: SeasonData, player_id: int, position: str, healthy: float, value: float, left: float) -> float:
    """His chart through an injury: `value` (the one-season rules: discount, return factor, news) outside a dynasty
    league; in one only this season's share of `healthy` (his value before the injury) takes the one-season
    loss, so a player out for the season keeps every later season."""
    if not data.dynasty or healthy <= 0:
        return value
    return healthy * (1 - season_share(data, player_id, position, left) * (1 - min(1.0, value / healthy)))
