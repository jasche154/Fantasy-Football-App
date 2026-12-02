"""Replay League dynasty values anchored on the August dynasty market (services/replay_dynasty_anchor.py): the value is
anchor^(1 - w) x exp(running mean of log live)^w, for dynasty leagues only. Pure: the fake season with a dynasty list
and ages set here; "live" is the same build `unanchored`."""
import json
import math
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

import pytest

from services import replay_dynasty, replay_dynasty_anchor as anchor, replay_picks, replay_picks_fit, replay_slots
from services import replay_values as rv
from services.replay_chart import CHART_MAX, pick_value
from services.replay_pool import Injury
from tests import replay_fakes as fakes

BASE = fakes.fake_season()
SETTINGS = fakes.fake_settings()
LEAGUE = rv.league_settings(SETTINGS)
SUPERFLEX = rv.league_settings(fakes.fake_settings(starters=replay_slots.PRESETS["superflex"]))
END = 17
LISTED, UNLISTED = fakes.player_id("WR", 20), fakes.player_id("WR", 21)
DEEP_QB = fakes.player_id("QB", 28)                     # a backup on the one-season list
OTHERS = [fakes.player_id(pos, n) for n in range(1, 16) for pos in ("RB", "WR")]


def _listed(data=BASE, extra=None):
    picks = {pid: float(n) for n, pid in enumerate(OTHERS, start=1)}
    picks.update({LISTED: 12.0, **(extra or {})})
    ages = {pid: 25 for pid in (*OTHERS, LISTED, UNLISTED, DEEP_QB)}
    return replay_dynasty.view(replace(data, dynasty_adp=MappingProxyType(picks), age=MappingProxyType(ages)))


def _by_id(data, week, league=LEAGUE):
    return rv.knowledge(data, league, week, END).by_id


def _live(data, week, league=LEAGUE):
    with anchor.unanchored():
        return {pid: (v.healthy_chart, v.chart) for pid, v in _by_id(data, week, league).items()}


def test_the_fit_is_in_range_and_held_out_refits_without_the_season():
    for position in ("QB", "RB", "WR", "TE"):
        weights = [anchor.weight(position, week, 17) for week in range(0, 19)]
        assert all(0.0 <= w <= 1.0 for w in weights)
        assert weights[0] == weights[1]                          # before any game: the start weight
    assert 0.0 < anchor.smoothing() < 1.0
    full = anchor.weight("WR", 9, 18)
    with anchor.held_out(2021):
        assert 0.0 <= anchor.weight("WR", 9, 18) <= 1.0 and anchor.weight("WR", 9, 18) != full
    assert anchor.weight("WR", 9, 18) == full
    with anchor.unanchored():
        assert anchor.weight("WR", 9, 18) == 1.0 and anchor.smoothing() == 1.0


def test_a_listed_player_starts_at_his_dynasty_pick_blended_with_the_live_value():
    data = _listed()
    live = _live(data, 1)[LISTED][0]
    w = anchor.weight("WR", 1, data.last_week)
    expected = math.exp((1 - w) * math.log(pick_value(12.0)) + w * math.log(live))

    value = _by_id(data, 1)[LISTED]
    assert value.healthy_chart == pytest.approx(expected, rel=0.01)
    assert value.pre_chart == pytest.approx(pick_value(12.0), abs=0.1)      # the anchor: his August price


def test_an_unlisted_player_is_anchored_on_his_preseason_value_and_an_unpriced_one_keeps_the_live_value():
    data = _listed()
    value = _by_id(data, 1)[UNLISTED]
    live = _live(data, 1)[UNLISTED][0]
    w = anchor.weight("WR", 1, data.last_week)
    assert value.healthy_chart == pytest.approx(math.exp((1 - w) * math.log(value.pre_chart) + w * math.log(live)),
                                                rel=0.01)
    unpriced = [pid for pid, v in _by_id(data, 9).items() if v.pre_chart == 0.0 and v.healthy_chart > 0]
    assert unpriced
    live9 = _live(data, 9)
    assert all(_by_id(data, 9)[pid].healthy_chart == live9[pid][0] for pid in unpriced)


def test_the_value_moves_less_from_week_to_week_than_the_live_value():
    data = _listed()
    ids = [*OTHERS, LISTED]

    def moves(get):
        found = []
        for week in range(2, 15):
            a, b = get(week - 1), get(week)
            found += [abs(math.log(b[pid] / a[pid])) for pid in ids if a.get(pid, 0) > 0 and b.get(pid, 0) > 0]
        return sorted(found)

    anchored = moves(lambda week: {pid: v.healthy_chart for pid, v in _by_id(data, week).items()})
    live = moves(lambda week: {pid: v[0] for pid, v in _live(data, week).items()})
    assert sum(anchored) < 0.6 * sum(live)
    assert anchored[int(0.95 * len(anchored))] < live[int(0.95 * len(live))]


def test_the_running_mean_carries_last_weeks_and_is_point_in_time():
    data = _listed()
    previous = rv.previous(data.as_of(6), LEAGUE, 6, END, 0)
    assert previous == rv._base(data.as_of(5), LEAGUE, 5, END, 0).means and LISTED in previous
    assert rv.previous(data.as_of(1), LEAGUE, 1, END, 0) == {}
    assert rv.previous(BASE.as_of(6), LEAGUE, 6, END, 0) == {}          # not a dynasty league


def test_a_cold_build_late_in_the_season_fills_the_running_mean_forward_not_by_deep_recursion(monkeypatch):
    data = _listed()
    rv.clear_cache()
    built, depth, deepest = rv._base, [0], [0]

    def counted(*args, **kwargs):
        depth[0] += 1
        deepest[0] = max(deepest[0], depth[0])
        try:
            return built(*args, **kwargs)
        finally:
            depth[0] -= 1

    with monkeypatch.context() as patched:
        patched.setattr(rv, "_base", counted)
        late = rv.knowledge(data, LEAGUE, END, END).by_id[LISTED].healthy_chart
    assert deepest[0] <= 3          # this week's build, an earlier week's, its cache hit on the week before (not 17 deep)
    rv.clear_cache()
    assert rv.knowledge(data, LEAGUE, END, END).by_id[LISTED].healthy_chart == late     # the same values either way


@pytest.mark.parametrize("week", [1, 6, 11])
def test_no_hindsight(week):
    data = _listed()
    changed = _listed(fakes.future_changed(BASE, week))
    mine, theirs = _by_id(data, week), _by_id(changed, week)
    assert {pid: (v.chart, v.healthy_chart, v.pre_chart) for pid, v in mine.items()} == {
        pid: (v.chart, v.healthy_chart, v.pre_chart) for pid, v in theirs.items()}


def test_a_young_player_out_for_the_season_from_august_keeps_most_of_his_dynasty_price():
    tags = {(LISTED, w): Injury("IR") for w in range(1, BASE.last_week + 1)}
    gone = {(LISTED, w): None for w in range(1, BASE.last_week + 1)}
    hurt = fakes.patched(fakes.tagged(BASE, tags), projected=gone, actual=gone)
    hurt = replace(hurt, returns=MappingProxyType({**hurt.returns, (LISTED, 1): 0}),      # and off the redraft list
                   players=MappingProxyType({**hurt.players, LISTED: replace(hurt.players[LISTED], adp=None)}))
    data = _listed(hurt)
    for week in (1, 9):
        value = _by_id(data, week)[LISTED]
        assert value.out and value.chart >= 0.5 * pick_value(12.0)


def test_a_rookie_qb_the_dynasty_list_ranks_first_is_a_first_round_asset_in_superflex():
    data = _listed(extra={DEEP_QB: 40.0})
    sf, one = _by_id(data, 1, SUPERFLEX)[DEEP_QB], _by_id(data, 1)[DEEP_QB]
    first_round = replay_picks_fit.at(replay_picks.curve(), 12.0)

    assert anchor.anchors(replay_dynasty.redraft(data), True)[DEEP_QB] > pick_value(40.0)    # the QB1 slot
    assert sf.pre_chart > one.pre_chart and sf.chart >= first_round


def test_values_stay_below_the_top_of_the_scale_without_ties_there():
    data = _listed(extra={OTHERS[0]: 1.0, OTHERS[1]: 1.0001})
    for week in (0, 1, 5):
        tops = [v.healthy_chart for v in _by_id(data, week).values() if v.healthy_chart >= CHART_MAX - 1]
        assert all(t <= CHART_MAX for t in tops) and len(set(tops)) == len(tops)


TABLE_PATH = Path(__file__).parent / "data" / "replay_one_season_charts.json"
FIELDS = ("chart", "healthy_chart", "pre_chart", "form_chart", "shock_chart")
STEP = 0.1 + 1e-6          # one step of the chart's own 0.1 rounding: a float's last digit may move a value across one


def one_season_table() -> dict[str, dict[str, list[float]]]:
    """{"<lineup>/<teams>/<week>": {player: [FIELDS]}} for a redraft season, regular and superflex, 12 and 10 teams,
    five weeks (`python -m tests.test_replay_dynasty_anchor` rewrites the checked-in table)."""
    found = {}
    for name, starters in (("regular", None), ("superflex", replay_slots.PRESETS["superflex"])):
        for teams in (12, 10):
            settings = fakes.fake_settings(teams=teams, **({"starters": starters} if starters else {}))
            league = rv.league_settings(settings)
            for week in (0, 1, 5, 9, 14):
                know = rv.knowledge(BASE, league, week, settings.end_week, 3)
                found[f"{name}/{teams}/{week}"] = {str(v.player_id): [getattr(v, f) for f in FIELDS] for v in know.values}
    return found


def test_one_season_charts_are_exactly_as_before():
    """Every chart field of a redraft season matches the checked-in table to one 0.1 rounding step. It holds what the
    code produced when the form began reading workload (replay_form) and the latest projection weight went to 0.25
    (replay_role); the anchor itself changed none of it. Not a hash: Python 3.12+ sums floats with compensation,
    which moves a value that sits on a rounding edge by 0.1 (a hash of the same values failed on Windows / 3.13)."""
    expected = json.loads(TABLE_PATH.read_text(encoding="utf-8"))
    found = one_season_table()
    assert found.keys() == expected.keys()
    for key, players in expected.items():
        assert found[key].keys() == players.keys(), key
        off = [(key, pid, FIELDS[n], mine, theirs) for pid, values in players.items()
               for n, (mine, theirs) in enumerate(zip(found[key][pid], values, strict=True)) if abs(mine - theirs) > STEP]
        assert not off, off[:5]


if __name__ == "__main__":       # rewrite the table after a deliberate change of one-season values
    TABLE_PATH.write_text(json.dumps(one_season_table(), separators=(",", ":")), encoding="utf-8")
