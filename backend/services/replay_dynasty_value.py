"""Replay League: what a dynasty league pays on top of the one-season chart, for age and for draft capital.

Only a season marked `dynasty` (replay_dynasty.view, so only `Settings.mode == "dynasty"` leagues) is moved;
replay_chart.base_charts reads both every week, before the injury freeze and news, so the healthy chart, the frozen
value of a hurt player and the preseason `pre_chart` all carry them:

- `factor`: replay_dynasty_age.multiplier(position, age), the market's price of his age. Preseason fact (the age
  on September 1), so the same all season.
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


def floors(data: SeasonData, preseason: bool = False) -> dict[int, float]:
    """{player: the least he is worth for his draft capital} (module docstring) for the players a rookie list placed
    in their first two seasons; empty outside a dynasty league. `preseason`: before any of this season's games
    (pre_chart); otherwise his games in `data` (as of the week valued) count too."""
    if not data.dynasty or not data.rookie_pick:
        return {}
    from services import replay_picks, replay_picks_fit     # they import replay_chart, which imports this module

    played = Counter(pid for pid, _ in data.actual if pid in data.rookie_pick) if not preseason else Counter()
    curve = replay_picks.curve()
    return {pid: replay_picks_fit.at(curve, place) * max(0.0, 1 - (before + played[pid]) / FLOOR_GAMES)
            for pid, (place, before) in data.rookie_pick.items()}
