"""Replay League dynasty prices (services/replay_dynasty.py) and the season fields they read in a simulated season
(sim_setup.dynasty_fields). Pure: the fake season."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import replay_chart, replay_dynasty, replay_dynasty_age, replay_offseason, replay_superflex, replay_values as rv, sim_setup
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


def test_listed_players_take_their_pick_and_the_rest_stand_in_where_the_market_puts_their_age():
    young, old = (pid for _, pid in BY_ADP[:2])                     # two the list leaves out: 21 and 33
    aged = replace(DATA, age=MappingProxyType({young: 21, old: 33}))
    players = replay_dynasty.view(aged).players

    assert [players[pid].adp for pid in LISTED] == [float(n) for n in range(1, 11)]
    assert players[UNPRICED].adp == 11.0 and all(players[pid].adp_stdev is None for pid in DYNASTY)
    rest = [pid for _, pid in BY_ADP if pid not in DYNASTY and pid not in (young, old)]
    assert [players[pid].adp for pid in rest] == [round(BASE.players[pid].adp, 1) for pid in rest]   # no age: as is
    for pid, age in ((young, 21), (old, 33)):
        multiple = replay_dynasty_age.multiplier(BASE.players[pid].position, age)
        assert (players[pid].adp < BASE.players[pid].adp) == (multiple > 1)        # a young one earlier, an old later
        assert players[pid].adp == replay_dynasty.stand_in(BASE.players[pid], age)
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
    assert all(priced[pid] == plain[pid] for pid in plain if pid not in BASE.age and pid not in BASE.rookie_pick
               and BASE.players[pid].position not in replay_chart.KDST)
    kdst = [pid for pid in plain if BASE.players[pid].position in replay_chart.KDST]
    assert all(priced[pid] <= replay_chart.pick_value(replay_chart.DYNASTY_KDST_FIRST_PICK) < plain[pid] for pid in kdst
               if plain[pid] >= replay_chart.pick_value(replay_chart.DYNASTY_KDST_FIRST_PICK))  # next to nothing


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


def _superflex(dynasty: dict[int, float]) -> SeasonData:
    """DATA on a 2-QB list (each QB at half his 1-QB pick) with `dynasty` as its dynasty list."""
    two_qb = {pid: replace(p, adp=p.adp * 0.5) if p.position == "QB" and p.adp else p for pid, p in DATA.players.items()}
    return replace(DATA, adp_format="2qb", players=MappingProxyType(two_qb), dynasty_adp=MappingProxyType(dynasty),
                   scoring_adp=MappingProxyType({pid: p.adp for pid, p in DATA.players.items() if p.adp is not None}))


def test_a_superflex_season_gets_the_board_as_its_one_qb_list_and_its_qbs_placed_by_the_two_qb_list():
    data = _superflex(DYNASTY)

    view = replay_dynasty.view(data)
    board = replay_superflex.view(view)

    assert replay_dynasty.redraft(view).players is data.players     # the chart's 2-QB list stays where it is
    assert dict(view.scoring_adp) == {pid: p.adp for pid, p in replay_dynasty.view(DATA).players.items()
                                      if p.adp is not None}
    for pid in LISTED:
        if BASE.players[pid].position != "QB":
            assert board.players[pid].adp == DYNASTY[pid]            # non-QBs: their dynasty picks
    qbs = sorted((view.scoring_adp[pid], pid) for pid, p in data.players.items()
                 if p.position == "QB" and p.adp is not None)
    placed = [board.players[pid].adp for _, pid in qbs]
    assert placed == sorted(placed)                                 # QBs in the dynasty board's order
    before = replay_superflex.view(replace(view, players=data.players)).players        # the 2-QB order, same slots
    assert sorted(placed) == sorted(before[pid].adp for _, pid in qbs)


def test_a_superflex_dynasty_board_orders_its_qbs_as_the_anchor_does_and_leaves_the_rest_alone():
    from services import replay_dynasty_anchor

    qbs = [pid for _, pid in sorted((p.adp, pid) for pid, p in BASE.players.items()
                                    if p.position == "QB" and p.adp is not None)][:6]
    listed_qbs = {pid: 20.0 + n for n, pid in enumerate(reversed(qbs))}     # the dynasty market reverses the 2-QB order
    data = _superflex({**DYNASTY, **listed_qbs})

    view = replay_dynasty.view(data)
    board = replay_superflex.view(view).players
    raw = replay_dynasty.redraft(view)
    listed = {pid: pick for pid, pick in data.dynasty_adp.items() if raw.players[pid].position in SKILL}
    anchor = replay_dynasty_anchor.superflex_picks(raw, listed)

    on_board = sorted((pid for pid in anchor if board[pid].adp is not None), key=lambda pid: board[pid].adp)
    assert on_board == sorted(anchor, key=anchor.get) == list(reversed(qbs))
    others = {pid: p.adp for pid, p in board.items() if p.position != "QB"}
    assert others == {pid: view.scoring_adp.get(pid) for pid in others}     # non-QBs: the dynasty board as is
    assert others == {pid: p.adp for pid, p in replay_superflex.view(replace(view, players=data.players)).players.items()
                      if p.position != "QB"}                                 # what they were before the QB re-order


def test_a_superflex_dynasty_players_row_shows_the_draft_boards_adp():
    settings = fakes.fake_settings(mode="dynasty")
    settings = replace(settings, starters={**settings.starters, "SUPERFLEX": 1})
    data = replay_dynasty.for_league(_superflex(DYNASTY), settings)

    know = rv.knowledge(data, rv.league_settings(settings), 1, settings.end_week)
    board = replay_chart.superflex_view(data.as_of(1)).players

    qbs = [v for v in know.by_id.values() if v.position == "QB" and board[v.player_id].adp is not None]
    assert qbs and all(v.adp == board[v.player_id].adp for v in know.by_id.values())
    assert any(v.adp != data.players[v.player_id].adp for v in qbs)         # not the 2-QB redraft list's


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


@pytest.mark.parametrize("starters", [None, {"SUPERFLEX": 1}])
def test_a_dynasty_startup_room_ranks_by_the_order_the_cpus_draft_by(starters):
    from services import replay_draft, replay_views as views

    settings = fakes.fake_settings(mode="dynasty")
    if starters:
        settings = replace(settings, starters={**settings.starters, **starters})
    data = replay_dynasty.for_league(DATA, settings)
    state = replay_draft.new_game(settings, 3)
    room = views.draft(views.Game(1, "Dynasty", settings, state, data, "2026-01-01T00:00:00"), limit=60)["results"]

    cpu_view = replay_chart.superflex_view(data.as_of(0)) if starters else data.as_of(0)
    assert [row["player"]["id"] for row in room] == [p.player_id for p in replay_draft.available(state, cpu_view)][:60]
    assert [row["pre_rank"] for row in room] == list(range(1, 61))
    assert [row["adp"] for row in room] == sorted(row["adp"] for row in room)       # the ADP column is that order
    assert all(row["round"] == -(-int(row["adp"]) // settings.teams) for row in room if row["round"])


def test_the_draft_rooms_pos_rank_follows_its_rank_column():
    from services import replay_draft, replay_views as views

    for mode in ("redraft", "dynasty"):
        settings = fakes.fake_settings(mode=mode)
        state = replay_draft.new_game(settings, 3)
        room = views.draft(views.Game(1, "League", settings, state, replay_dynasty.for_league(DATA, settings),
                                      "2026-01-01T00:00:00"), limit=200)["results"]
        for position in ("QB", "RB", "WR", "TE"):
            shown = [row["pos_rank"] for row in room if row["player"]["position"] == position]
            assert shown == [f"{position}{n}" for n in range(1, len(shown) + 1)], mode


def test_a_keeper_drafts_pos_ranks_leave_out_the_players_kept_before_it():
    from services import replay_game as rg, replay_state as rs, replay_views as views
    from tests.test_replay_keepers import ROUND, SECOND, SEED, _in_keepers

    new, state = _in_keepers(ROUND)
    user = rs.user_team(state)
    drafting = rg.choose_keepers(state, new, SECOND, list(user.roster[:3]), seed=rs.season_seed(SEED, new, state))
    game = views.Game(1, "Keepers", new, drafting, SECOND, "2026-01-01T00:00:00")
    know = game.know_at(0)

    assert drafting.phase == "draft" and len(rs.rostered(drafting)) > len(drafting.picks)     # players are kept
    for position in ("QB", "RB", "WR", "TE"):
        left = views.draft(game, position=position, limit=200)
        picked = sum(know.by_id[pick.player_id].position == position for pick in drafting.picks)
        assert left["total"] == len(left["results"])
        # numbered on the players left and this draft's picks: a kept player takes no number (no "RB6" for the best)
        assert sorted(int(row["pos_rank"][2:]) for row in left["results"])[-1] == left["total"] + picked


@pytest.mark.parametrize("mode", ["redraft", "dynasty"])
def test_a_pick_renumbers_nobody_in_the_draft_room(mode):
    from services import replay_draft, replay_views as views

    settings = fakes.fake_settings(mode=mode)
    data = replay_dynasty.for_league(DATA, settings)

    def room(state):
        rows = views.draft(views.Game(1, "League", settings, state, data, "2026-01-01T00:00:00"), limit=200)["results"]
        return {row["player"]["id"]: (row["pre_rank"], row["pos_rank"]) for row in rows}

    state = replay_draft.new_game(settings, 3)
    before, taken = room(state), []
    for _ in range(5):
        taken.append(replay_draft.available(state, data, settings)[0].player_id)
        state = replay_draft.make_pick(state, settings, data, taken[-1], team_id=replay_draft.on_the_clock(state, settings))
    after = room(state)

    assert not set(taken) & set(after) and set(taken) <= set(before)
    stayed = [pid for pid in after if pid in before]
    assert len(stayed) > 100 and all(before[pid] == after[pid] for pid in stayed)      # QB5 stays QB5
