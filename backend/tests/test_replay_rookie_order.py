"""A rookie without a rookie-list place (services/replay_rookie_order.py, replay_dynasty_lists.stand_ins): the fit
(isotonic in the NFL pick, read between knots, a held-out refit, the leave-season-out evaluation), the stand-ins a
season build gives, the rookie pool's order (list ADP and stand-in place on one scale, then undrafted), what the draft room shows of it,
and no hindsight."""
import json
from dataclasses import replace
from types import MappingProxyType

import pytest
from sqlalchemy import select

import tests.replay_fakes as fakes
from database.models import Player
from services import (
    replay_dynasty_lists, replay_pool, replay_rookie_draft as rrd, replay_rookie_order as order, replay_state as rs, replay_views as views,
    sim_draft_picks,
)
from tests.test_replay_dynasty_league import DYNASTY, game
from tests.test_replay_offseason import SECOND, rolled

CELLS = {"QB": {"2019": [[1, 3.0], [10, 20.0], [40, 30.0]], "2020": [[2, 5.0], [12, 16.0]]},
         "RB": {"2019": [[20, 2.0], [60, 12.0], [90, 8.0]], "2020": [[30, 4.0]]}}


@pytest.fixture
def fitted(monkeypatch, tmp_path):
    path = tmp_path / "replay_rookie_order.json"
    path.write_text(json.dumps({"cells": CELLS}), encoding="utf-8")
    monkeypatch.setattr(order, "FIT_PATH", path)
    order._file.cache_clear()
    order._curves.cache_clear()
    yield
    order._file.cache_clear()
    order._curves.cache_clear()


def test_the_curve_never_falls_with_the_pick_and_is_read_between_knots(fitted):
    rb = order.fitted()["RB"]

    assert [place for _, place in rb] == sorted(place for _, place in rb)      # 12 then 8 pooled into 10
    assert rb == [(20.0, 2.0), (30.0, 4.0), (75.0, 10.0)]
    assert order.place("RB", 25) == 3.0 and order.place("RB", 1) == 2.0 and order.place("RB", 250) == 10.0
    assert order.place("TE", 5) is None                                         # no curve: no stand-in
    with order.held_out(2020):
        assert order.fitted()["QB"] == [(1.0, 3.0), (10.0, 20.0), (40.0, 30.0)]
    assert order.fitted()["QB"] != [(1.0, 3.0), (10.0, 20.0), (40.0, 30.0)]


def test_the_evaluation_scores_each_held_out_class_against_its_list():
    rows = {1: ("QB", 1, 2.0, 120.0, 10.0), 2: ("RB", 30, 1.0, 50.0, 12.0), 3: ("WR", 5, 3.0, 60.0, 11.0),
            4: ("RB", 90, 4.0, None, 3.0)}
    points = [("QB", 1, 2.0), ("RB", 30, 1.0), ("WR", 5, 3.0), ("RB", 90, 4.0)]
    seasons = [(2019, rows, points), (2020, rows, points)]

    report = order.evaluate(seasons)

    assert set(report) == {2019, 2020} and report[2019]["players"] == 4
    assert report[2019]["fit"] == 1.0                                          # the other class has the same order
    assert report[2019]["nfl"] < 1.0 and report[2019]["redraft"] < 1.0


def test_season_points_put_a_drafted_rookie_the_list_leaves_out_after_it():
    data = replace(SECOND, rookie_adp=MappingProxyType(dict(list(SECOND.rookie_adp.items())[:3])))
    rookies = [pid for pid, years in data.experience.items() if years == 0]
    picks = {pid: n for n, pid in enumerate(rookies, start=1)}

    points = order.season_points(data, picks)

    listed = {p.pick: p.place for p in points if picks_of(picks, p.pick) in data.rookie_adp}
    assert sorted(listed.values()) == [1.0, 2.0, 3.0]
    assert {p.place for p in points if picks_of(picks, p.pick) not in data.rookie_adp} == {4.0}
    assert order.season_points(replace(data, rookie_adp=MappingProxyType({})), picks) == []


def picks_of(picks: dict[int, int], pick: int) -> int:
    return next(pid for pid, n in picks.items() if n == pick)


def test_a_season_build_gives_each_drafted_rookie_his_stand_in(session, fitted, monkeypatch):
    rows = session.execute(select(Player.id, Player.gsis_id, Player.position).where(
        Player.gsis_id.is_not(None), Player.position.in_(("QB", "RB")))).all()[:3]
    assert len(rows) == 3
    monkeypatch.setattr(sim_draft_picks, "cached_draft_order", lambda season: {rows[0][1]: 1, rows[1][1]: 25})
    monkeypatch.setattr(replay_dynasty_lists, "cached_draft_order", sim_draft_picks.cached_draft_order)
    experience = {rows[0][0]: 0, rows[1][0]: 0, rows[2][0]: 0}               # the third went undrafted
    players = {pid: replay_pool.PoolPlayer(pid, "x", position) for pid, _, position in rows}

    found = replay_dynasty_lists.stand_ins(session, 2019, experience, players)

    expected = {rows[0][0]: (round(order.place(rows[0][2], 1), 2), 1), rows[1][0]: (round(order.place(rows[1][2], 25), 2), 25)}
    assert found == expected


def unlisted(data, listed: int, stand_ins: dict[int, tuple[float, int]]):
    """`data` with only its first `listed` rookies on the rookie list and the given stand-ins."""
    keep = dict(sorted(data.rookie_adp.items(), key=lambda item: item[1])[:listed])
    return replace(data, rookie_adp=MappingProxyType(keep), rookie_stand_in=MappingProxyType(stand_ins))


def test_the_pool_reads_list_adp_and_stand_in_places_on_one_scale_then_the_undrafted():
    new, drafting = rolled(DYNASTY)
    rookies = sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get)
    first, second, undrafted, early, *late = rookies
    between = (SECOND.rookie_adp[first] + SECOND.rookie_adp[second]) / 2    # a high pick the list leaves out
    assert SECOND.rookie_adp[first] < between < SECOND.rookie_adp[second] and late
    stand_ins = {early: (between, 9), **{pid: (500.0 + n, 100 + n) for n, pid in enumerate(late)}}
    data = unlisted(SECOND, 2, stand_ins)

    pool = [p.player_id for p in rrd.rookie_pool(drafting, data.as_of(0))]
    whole_class = [p.player_id for p in rrd.rookie_pool(drafting, unlisted(SECOND, 0, stand_ins).as_of(0))]

    taken = rs.rostered(drafting)
    assert pool == [pid for pid in (first, early, second, *late, undrafted) if pid not in taken]
    by_stand_in = [pid for pid in (early, *late) if pid not in taken]
    off_list = [undrafted]
    # a class with no list: the stand-ins first, the rookies with neither (undrafted) after them
    assert whole_class[:len(by_stand_in)] == by_stand_in
    assert set(whole_class[len(by_stand_in):]) == {pid for pid in (*rookies[:2], off_list[0]) if pid not in taken}


def test_a_stand_in_place_is_read_as_an_adp_on_the_list_not_compared_with_it_raw():
    """A list's ADPs are average picks: its third rookie may go at pick 55. A drafted rookie the list leaves out
    (place = its length + 1) must land behind that tail, and a high pick it leaves out between the places he fits."""
    new, drafting = rolled(DYNASTY)
    free = [pid for pid in sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get) if pid not in rs.rostered(drafting)]
    first, second, third, early, late, tied = free[:6]
    listed = {first: 2.0, second: 30.0, third: 55.0}
    stand_ins = {early: (2.5, 12), late: (4.0, 200), tied: (4.0, 150)}
    data = replace(SECOND, rookie_adp=MappingProxyType(listed), rookie_stand_in=MappingProxyType(stand_ins)).as_of(0)

    pool = [p.player_id for p in rrd.rookie_pool(drafting, data)]

    assert [rrd.board_adp(data, pid) for pid in (early, late, tied)] == [42.5, 56.0, 56.0]
    assert pool[:6] == [first, second, early, third, tied, late]      # a tie goes to the earlier NFL pick
    assert rrd._as_adp((), 7.5) == 7.5                                # a class with no list: the place itself


def test_the_draft_room_shows_the_order_and_the_adp_the_cpus_draft_by():
    new, drafting = rolled(DYNASTY)
    rookies = sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get)
    stand_ins = {pid: (40.0 + n, 100 + n) for n, pid in enumerate(rookies[2:])}
    data = unlisted(SECOND, 2, stand_ins)

    board = views.draft(game(new, drafting, data), limit=200)["results"]
    by_adp = views.draft(game(new, drafting, data), limit=200, sort="adp", direction="desc")["results"]

    pool = [p.player_id for p in rrd.rookie_pool(drafting, data.as_of(0))]
    assert [row["player"]["id"] for row in board] == pool
    # Rank: the place in the class the draft started with, so the picks already made renumber nobody
    place = {p.player_id: n for n, p in enumerate(rrd.rookie_pool(drafting, data.as_of(0), whole=True), start=1)}
    assert [row["pre_rank"] for row in board] == [place[pid] for pid in pool]
    assert len(place) == len(pool) + len(drafting.picks)
    assert [row["adp"] for row in board] == [rrd.board_adp(data.as_of(0), pid) for pid in pool]
    assert [row["adp"] for row in board] == sorted(row["adp"] for row in board)          # the column is the order
    assert all(row["round"] == -(-int(row["adp"]) // new.teams) or row["round"] is None for row in board)
    assert [row["player"]["id"] for row in by_adp] == pool[::-1]


def test_the_pool_and_a_cpu_pick_ignore_the_future():
    new, drafting = rolled(DYNASTY)
    rookies = sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get)
    data = unlisted(SECOND, 0, {pid: (float(n), n) for n, pid in enumerate(reversed(rookies), start=1)})
    changed = fakes.future_changed(data, after_week=1)
    team = rs.team(drafting, rs.user_team(drafting).id % new.teams + 1)

    assert rrd.rookie_pool(drafting, data.as_of(0)) == rrd.rookie_pool(drafting, changed.as_of(0))
    assert (rrd.cpu_pick(drafting, new, data.as_of(0), 5, team, 1)
            == rrd.cpu_pick(drafting, new, changed.as_of(0), 5, team, 1))


def test_a_superflex_rookie_draft_moves_a_drafted_qb_up_by_his_nfl_pick_and_the_room_shows_that_order():
    """No superflex rookie list exists: a drafted rookie QB goes at sqrt(1-QB place x his rank by NFL pick)."""
    new, drafting = rolled(DYNASTY)
    rookies = sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get)
    taken = rs.rostered(drafting)
    qb = [pid for pid in rookies if pid not in taken][8]                 # deep on the 1-QB board
    picks = {pid: (1.0, 10 + n) for n, pid in enumerate(rookies)} | {qb: (1.0, 1)}    # ... the NFL's first pick
    data = replace(SECOND, players=MappingProxyType({**SECOND.players, qb: replace(SECOND.players[qb], position="QB")}),
                   rookie_stand_in=MappingProxyType(picks))
    known = data.as_of(0)

    one_qb = [p.player_id for p in rrd.rookie_pool(drafting, known)]
    superflex = [p.player_id for p in rrd.rookie_pool(drafting, known, superflex=True)]

    whole = [p.player_id for p in sorted((p for p in known.players.values() if known.experience.get(p.player_id) == 0),
                                         key=lambda p: rrd._key(known, p, False))]       # the class, taken or not
    place = whole.index(qb) + 1
    assert rrd.board_adp(known, qb, True) == round(rrd._as_adp(rrd._list_adps(known), place ** 0.5), 2)
    assert superflex.index(qb) < one_qb.index(qb)
    assert [pid for pid in superflex if pid != qb] == [pid for pid in one_qb if pid != qb]   # nobody else moves
    league = replace(new, starters={**new.starters, "SUPERFLEX": 1})
    board = views.draft(game(league, drafting, data), limit=200)["results"]
    assert [row["player"]["id"] for row in board] == superflex
    assert [row["adp"] for row in board] == sorted(row["adp"] for row in board)              # the column is the order


def test_a_superflex_rookie_qb_never_goes_later_than_his_one_qb_place():
    new, drafting = rolled(DYNASTY)
    rookies = sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get)
    qb = rookies[1]                                                       # early on the 1-QB board ...
    picks = {pid: (1.0, 10 + n) for n, pid in enumerate(rookies)} | {qb: (1.0, 999)}  # ... the class's last NFL pick
    data = replace(SECOND, players=MappingProxyType({**SECOND.players, qb: replace(SECOND.players[qb], position="QB")}),
                   rookie_stand_in=MappingProxyType(picks))
    known = data.as_of(0)

    whole = sorted((p for p in known.players.values() if known.experience.get(p.player_id) == 0),
                   key=lambda p: rrd._key(known, p, False))
    place = [p.player_id for p in whole].index(qb) + 1

    assert rrd._superflex_places(known)[qb] == place
    assert rrd.board_adp(known, qb, True) == round(rrd._as_adp(rrd._list_adps(known), place), 2)


def test_a_rookie_kicker_or_defense_sorts_after_every_skill_rookie():
    new, drafting = rolled(DYNASTY)
    taken = rs.rostered(drafting)
    kicker, defense, skill = [pid for pid in sorted(SECOND.rookie_adp, key=SECOND.rookie_adp.get) if pid not in taken][:3]
    players = {**SECOND.players, kicker: replace(SECOND.players[kicker], position="K", adp=1.0),
               defense: replace(SECOND.players[defense], position="DST", adp=2.0),
               skill: replace(SECOND.players[skill], adp=None)}                 # no list, no stand-in, no redraft ADP
    unlisted = {kicker, defense, skill}
    data = replace(SECOND, players=MappingProxyType(players), rookie_stand_in=MappingProxyType({}),
                   rookie_adp=MappingProxyType({pid: adp for pid, adp in SECOND.rookie_adp.items() if pid not in unlisted}))

    pool = [p.player_id for p in rrd.rookie_pool(drafting, data.as_of(0))]

    assert pool[-2:] == [kicker, defense] and pool.index(skill) < pool.index(kicker)
