"""Replay League dynasty prices (services/replay_dynasty.py) and the season fields they read in a simulated season
(sim_setup.dynasty_fields). Pure: the fake season."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import replay_chart, replay_dynasty, replay_offseason, replay_superflex, replay_values as rv, sim_setup
from services.replay_pool import SKILL, PoolPlayer, SeasonData
from services.sim_next_year import ROOKIE_ID_BASE
from tests import replay_fakes as fakes

BASE = fakes.fake_season()
BY_ADP = sorted((p.adp, pid) for pid, p in BASE.players.items() if p.adp is not None and p.position in SKILL)
LISTED = [pid for _, pid in BY_ADP[-10:]][::-1]           # the ten latest skill picks, listed first by dynasty drafters
UNPRICED = 19_999                                          # a stash: in the pool, no ADP, no projection, no game
DYNASTY = {**{pid: float(n) for n, pid in enumerate(LISTED, start=1)}, UNPRICED: 11.0}
DATA = replace(BASE, dynasty_adp=MappingProxyType(DYNASTY), players=MappingProxyType(
    {**BASE.players, UNPRICED: PoolPlayer(UNPRICED, "Stash Rookie", "WR")}))


def test_listed_players_take_their_pick_and_the_rest_follow_in_redraft_order():
    view = replay_dynasty.view(DATA)
    players = view.players

    assert [players[pid].adp for pid in LISTED] == [float(n) for n in range(1, 11)]
    assert players[UNPRICED].adp == 11.0 and all(players[pid].adp_stdev is None for pid in DYNASTY)
    rest = [pid for _, pid in BY_ADP if pid not in DYNASTY]
    assert [players[pid].adp for pid in rest] == [11.0 + n for n in range(1, len(rest) + 1)]
    for pid, p in BASE.players.items():
        if p.position in ("K", "DST") or (p.adp is None and pid not in DYNASTY):
            assert players[pid] == p                        # kickers and defenses keep their (floored) redraft pick


def test_only_the_adp_moves():
    view = replay_dynasty.view(DATA)

    assert view.expert_ranks is DATA.expert_ranks and view.projected is DATA.projected
    assert view.dynasty_adp is DATA.dynasty_adp and view.season == DATA.season


def test_the_dynasty_eval_scores_a_season_only_on_games_played_and_never_below_zero():
    from services import replay_chart_eval_dynasty as evaluation

    league = rv.league_settings(fakes.fake_settings())
    found = evaluation.points_over_replacement(BASE, league, 17)
    report = evaluation.score(DATA, [], league, 17)

    assert min(found.values()) == 0.0 < max(found.values())
    assert set(found) <= {pid for pid, _ in BASE.actual}           # a season he never played is no entry (0)
    assert report["seasons_used"] == [fakes.SEASON] and report["players"] > 100
    assert set(report) >= {"redraft", "dynasty", "redraft_list", "dynasty_list"}
    assert evaluation.summarize([report])["dynasty"]["all"] == report["dynasty"]["all"]


def test_the_chart_reads_the_one_season_list_not_the_dynasty_board():
    view = replay_dynasty.view(DATA)
    league = rv.league_settings(fakes.fake_settings())
    first_rb = min(DYNASTY[pid] for pid in LISTED if BASE.players[pid].position == "RB")

    assert replay_chart.slot_curve(view)["RB"][0] == first_rb != replay_chart.slot_curve(DATA)["RB"][0]
    assert replay_dynasty.redraft(view).players == DATA.players and replay_dynasty.redraft(view).dynasty
    plain = {v.player_id: v.chart for v in rv.knowledge(DATA, league, 1, 17).values}
    priced = {v.player_id: v.chart for v in rv.knowledge(view, league, 1, 17).values}
    assert all(priced[pid] == plain[pid] for pid in plain if pid not in BASE.age and pid not in BASE.rookie_pick)


def test_carried_players_leave_the_chart_on_the_one_season_list():
    """A copy of the view with a carried player added used to lose its redraft season: the chart then read the
    dynasty board as the one-season list (age paid for twice)."""
    view = replay_dynasty.view(DATA)
    carried = replay_offseason.with_carried(view, ((29_999, "Carried Over", "WR"),))
    moved = LISTED[0]

    assert carried.players[moved].adp == view.players[moved].adp == 1.0            # the board still drives the draft
    for cut, whole in ((carried, view), (carried.as_of(1), view.as_of(1))):
        back = replay_dynasty.redraft(cut)
        assert back.dynasty and back.players[moved].adp == DATA.players[moved].adp
        assert {pid: p.adp for pid, p in back.players.items() if pid != 29_999} == {
            pid: p.adp for pid, p in replay_dynasty.redraft(whole).players.items()}


def test_one_view_per_season_and_its_as_of_copies_are_the_seasons_own():
    view = replay_dynasty.view(DATA)

    assert replay_dynasty.view(DATA) is view
    assert replay_dynasty.view(DATA.as_of(3)) is view.as_of(3)
    assert UNPRICED in view.as_of(0).players and UNPRICED not in DATA.as_of(0).players   # on the startup board
    assert view.as_of(0).dynasty_adp == DYNASTY                    # preseason facts: kept whole


def test_without_a_dynasty_list_a_dynasty_league_gets_the_season_marked_and_others_the_season_itself():
    marked = replay_dynasty.view(BASE)
    assert marked.dynasty and not BASE.dynasty and marked.players is BASE.players
    assert replay_dynasty.redraft(marked) is marked and replay_dynasty.view(BASE.as_of(3)) is marked.as_of(3)
    for mode in ("redraft", "keeper"):
        assert replay_dynasty.for_league(DATA, fakes.fake_settings(mode=mode)) is DATA
    assert replay_dynasty.for_league(DATA, fakes.fake_settings(mode="dynasty")) is replay_dynasty.view(DATA)


def test_a_superflex_season_gets_the_board_as_its_one_qb_list_and_its_qbs_placed_by_the_two_qb_list():
    two_qb = {pid: replace(p, adp=p.adp * 0.5) if p.position == "QB" and p.adp else p for pid, p in DATA.players.items()}
    data = replace(DATA, adp_format="2qb", players=MappingProxyType(two_qb),
                   scoring_adp=MappingProxyType({pid: p.adp for pid, p in DATA.players.items() if p.adp is not None}))

    view = replay_dynasty.view(data)
    board = replay_superflex.view(view)

    assert view.players is data.players                             # the 2-QB list stays where it is
    assert dict(view.scoring_adp) == {pid: p.adp for pid, p in replay_dynasty.view(DATA).players.items()
                                      if p.adp is not None}
    for pid in LISTED:
        if BASE.players[pid].position != "QB":
            assert board.players[pid].adp == DYNASTY[pid]            # non-QBs: their dynasty picks
    qbs = sorted((p.adp, pid) for pid, p in data.players.items() if p.position == "QB" and p.adp is not None)
    placed = [board.players[pid].adp for _, pid in qbs]
    assert placed == sorted(placed)                                 # QBs in the 2-QB list's order


# ---------------- a season simulated whole ----------------

def _season(players: dict[int, float | None], **fields) -> SeasonData:
    pool = {pid: PoolPlayer(pid, f"P{pid}", "WR", adp) for pid, adp in players.items()}
    return replace(BASE, players=MappingProxyType(pool), **fields)


@pytest.mark.parametrize("two_qb", [False, True])
def test_a_simulated_future_season_ages_everyone_and_ranks_its_rookies_by_the_market(two_qb):
    rookie_a, rookie_b, rookie_c = ROOKIE_ID_BASE + 2027_001, ROOKIE_ID_BASE + 2027_002, ROOKIE_ID_BASE + 2027_003
    last = _season({1: 5.0, 2: 9.0}, experience=MappingProxyType({1: 0, 2: 6}),
                   dynasty_adp=MappingProxyType({1: 3.0}), rookie_adp=MappingProxyType({1: 1.0}))
    base = _season({1: 4.0, 2: 30.0, 3: None, rookie_a: 40.0, rookie_b: 20.0, rookie_c: None},
                   adp_format="2qb" if two_qb else "ppr")

    found = sim_setup.dynasty_fields(base, last)

    assert dict(found.experience) == {1: 1, 2: 7, rookie_a: 0, rookie_b: 0, rookie_c: 0}
    assert dict(found.rookie_adp) == {rookie_b: 1.0, rookie_a: 2.0} and found.dynasty_adp == {}
    assert replay_dynasty.view(found).players is found.players     # no list: the redraft board
