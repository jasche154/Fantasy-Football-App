"""Replay League: the screens between seasons of a dynasty or keeper league (shapes at the top of replay_views.py).

GET  .../keepers    {limit, cost: free | round, results: [PlayerRow + {cost_round: int | null, kept: bool}]}
      the user's players (phase "keepers"), most valuable first, as known before the new season (week 0).
      cost_round: the round keeping him costs ("round" leagues; null under "free", where a team's keepers take its
      first rounds in the order chosen). kept: he was kept into the season just played (his cost steps up a round).
GET  .../history    {results: [{season, champion: TeamRef | null, place, wins, losses, ties, points_for}]}
      the user's line in each finished season, newest first.
"""
from services import replay_offseason
from services.replay_views import Game, player_row, team_ref


def keepers(game: Game) -> dict:
    state, settings = game.state, game.settings
    if state.phase != "keepers":
        raise ValueError("Keepers are chosen between seasons of a keeper league.")
    know = game.know
    costs = dict(replay_offseason.keeper_options(state, settings, know)[game.user.id])
    held = sorted(costs, key=lambda pid: (-know.by_id[pid].chart, pid))
    return {"limit": settings.keepers, "cost": settings.keeper_cost,
            "results": [{**player_row(game, know, pid), "cost_round": costs[pid], "kept": pid in state.kept}
                        for pid in held]}


def history(game: Game) -> dict:
    teams = {team.id: team for team in game.state.teams}
    rows = []
    for season in reversed(game.state.history):
        mine = next((row for row in season.standings if row.team_id == game.user.id), None)
        if mine is None:
            continue
        champion = teams.get(season.champion)
        rows.append({"season": season.season, "champion": team_ref(game, champion) if champion else None,
                     "place": mine.place, "wins": mine.wins, "losses": mine.losses, "ties": mine.ties,
                     "points_for": mine.points_for})
    return {"results": rows}
