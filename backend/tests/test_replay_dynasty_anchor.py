"""Replay League dynasty values anchored on the August dynasty market (services/replay_dynasty_anchor.py): the value is
anchor^(1 - w) x exp(running mean of log live)^w, for dynasty leagues only. Pure: the fake season with a dynasty list
and ages set here; "live" is the same build `unanchored`."""
import json
import math
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

import pytest

from services import (replay_dynasty, replay_dynasty_anchor as anchor, replay_dynasty_value, replay_picks,
                      replay_picks_fit, replay_slots)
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
        assert weights[0] == 0.0                                 # the draft: the August market alone
        assert weights == sorted(weights) and weights[1] < weights[-1]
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


def test_a_listed_player_is_priced_at_his_dynasty_pick_at_the_draft():
    data = _listed()

    value = _by_id(data, 0)[LISTED]

    assert value.healthy_chart == pytest.approx(pick_value(12.0), abs=0.1)
    assert value.chart == pytest.approx(pick_value(12.0), abs=0.1)


def test_a_player_the_list_lacks_is_anchored_on_his_preseason_value_at_least_the_lists_last_pick():
    data = _listed()
    last = pick_value(max(data.dynasty_adp.values()))
    value = _by_id(data, 1)[UNLISTED]
    live = _live(data, 1)[UNLISTED][0]
    w = anchor.weight("WR", 1, data.last_week)

    assert value.pre_chart >= last
    assert value.healthy_chart == pytest.approx((1 - w) * value.pre_chart + w * live, rel=0.01)   # `mix`: a stand-in
    unlisted = [v for v in _by_id(data, 9).values() if v.position in ("QB", "RB", "WR", "TE")
                and v.player_id not in data.dynasty_adp]
    assert all(v.pre_chart >= last - 0.1 for v in unlisted)                 # an unpriced one too: no live value alone
    assert any(v.pre_chart == pytest.approx(last, abs=0.1) for v in unlisted)


def test_the_stand_in_rules():
    assert anchor.stand_in(30.0, 50.0, 10.0) == 50.0                       # floored: his rookie floor
    assert anchor.stand_in(3.0, 0.0, 10.0) == 10.0                         # ... at least the list's last pick
    assert anchor.stand_in(3.0, 0.0, 10.0, rule="present") == 3.0
    assert anchor.stand_in(3.0, 0.0, 10.0, rule="none") == 0.0
    assert anchor.stand_in(3.0, 0.0, 10.0, previous=200.0, rule="previous") == 200.0
    assert anchor.stand_in(3.0, 0.0, 10.0, previous=0.0, rule="previous") == 10.0
    assert anchor.stand_in(3.0, 0.0, 10.0, rule="mixed") == anchor.stand_in(3.0, 0.0, 10.0, rule="floored")


def test_a_stand_in_anchor_is_blended_in_chart_points_so_a_breakout_is_not_pinned():
    # Arrange: a player the list lacks, anchored at 12, whose live value has reached 850 by week 9
    low, live = 12.0, math.log(850.0)

    # Act
    w = anchor.weight("WR", 9, END)
    unlisted = sum(anchor.anchored(BASE, "WR", 9, low, 850.0, 0.0, live, listed=False)[:2])
    listed = sum(anchor.anchored(BASE, "WR", 9, low, 850.0, 0.0, live)[:2])

    # Assert: (1 - w) x 12 + w x 850 against the market blend 12^(1 - w) x 850^w, which a real price deserves
    assert 0 < w < 1 and anchor.STAND_IN == "mixed"
    assert unlisted == pytest.approx((1 - w) * low + w * 850.0) and unlisted >= w * 850.0
    assert listed == pytest.approx(low ** (1 - w) * 850.0 ** w) and listed < unlisted / 2
    assert anchor.mix(low, live, 0.0) == low                                # the draft: his anchor either way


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


def _out_preseason(data, pid, back):
    """`pid` on PUP from August until week `back` (no game or projection before it)."""
    gone = {(pid, w): None for w in range(1, back)}
    hurt = fakes.patched(fakes.tagged(data, {(pid, w): Injury("PUP") for w in range(1, back)}), projected=gone,
                         actual=gone)
    return replace(hurt, returns=MappingProxyType({**hurt.returns, (pid, 1): back}))


def test_a_listed_star_on_preseason_pup_is_priced_alike_at_the_draft_and_in_week_1():
    data = _listed(_out_preseason(BASE, LISTED, 5))

    draft, week1 = _by_id(data, 0)[LISTED], _by_id(data, 1)[LISTED]

    assert draft.healthy_chart == week1.healthy_chart == pytest.approx(pick_value(12.0), abs=0.1)
    assert abs(math.log(draft.chart / week1.chart)) < 0.15          # the vague report vs the dated one, nothing else


def test_a_preseason_injury_is_priced_once_for_a_player_the_list_lacks():
    pid = fakes.player_id("RB", 20)
    healthy = _by_id(_listed(), 0)[pid]

    hurt = _by_id(_listed(_out_preseason(BASE, pid, 9)), 0)[pid]

    assert pid not in _listed().dynasty_adp and healthy.pre_chart > 0
    # his anchor here is the list's last pick, a bound no injury lowered: it is not made "healthy", the rule takes
    # the injury once
    assert hurt.healthy_chart == pytest.approx(healthy.healthy_chart, rel=0.02)
    assert hurt.chart < hurt.healthy_chart


def test_a_kicker_keeps_his_preseason_price_as_anchor_and_the_listed_blend():
    data = _listed()
    kicker = fakes.player_id("K", 3)
    anchors = anchor.anchors(replay_dynasty.redraft(data), False)

    assert anchors and kicker not in anchors
    assert anchor.anchor_of(data, anchors, kicker, {}, {}, 7.0) == 7.0     # no list's-last-pick floor for a K / DST
    assert anchor.stand_in(7.0, 0.0, 0.0) == 7.0
    w = anchor.weight("K", 9, END)
    live = _live(data, 9)[kicker][0]
    value = _by_id(data, 9)[kicker]
    if 0 < value.pre_chart and 0 < live:                                    # geometric, as a listed price is
        assert value.healthy_chart <= max(value.pre_chart, live) + 0.1
        assert value.healthy_chart <= (1 - w) * value.pre_chart + w * live + 0.1


def test_the_stand_in_scores_are_none_not_a_crash_without_any_pair():
    from services import replay_dynasty_anchor_fit as fit

    assert fit._scores({}) == {"rmse_all": None, "spearman_all": None, "rmse_end": None, "spearman_end": None}


def test_only_a_preseason_price_that_held_the_injury_is_made_a_healthy_price():
    from services import replay_chart

    pid = fakes.player_id("RB", 20)
    hurt = _listed(_out_preseason(BASE, pid, 9))
    row = {"player_id": pid, "team": hurt.team_at(pid, 1), "position": "RB"}

    assert replay_chart._healthy_stand_in(hurt, row, 100.0, END) > 100.0       # his preseason ranks priced the PUP
    assert replay_chart._healthy_stand_in(_listed(), row, 100.0, END) == 100.0  # no preseason tag: as it is
    assert replay_chart._healthy_stand_in(hurt, row, 0.0, END) == 0.0           # no preseason price


def test_a_rookie_the_list_lacks_is_anchored_on_his_floor_and_does_not_fall_while_his_live_value_rises():
    """C.J. Stroud, 2023 superflex: anchored on a tiny preseason price, his value was only the fading rookie floor (228
    -> 194 over weeks 1-6 while his rank rose). Now the floor is in his anchor and in the live value it is blended with."""
    rookie = next(pid for pid, (place, before) in sorted(BASE.rookie_pick.items())
                  if before == 0 and BASE.players[pid].position == "WR" and pid not in OTHERS and place <= 12)
    rising = {(rookie, w): 12.0 + 1.5 * w for w in range(1, 13)}
    season = fakes.patched(BASE, actual=rising)
    season = replace(season, players=MappingProxyType({**season.players, rookie: replace(season.players[rookie], adp=None)}),
                     expert_ranks=MappingProxyType({k: v for k, v in season.expert_ranks.items() if k[0] != rookie}))
    data = _listed(season, extra={fakes.player_id("TE", 40): 216.0})       # a list as long as FFC's
    floor = replay_dynasty_value.floors(data, preseason=True)[rookie]

    values = {week: _by_id(data, week)[rookie] for week in range(0, 13)}
    means = {week: rv._base(data.as_of(week), LEAGUE, week, END, 0).means[rookie] for week in range(1, 13)}

    assert values[0].pre_chart == pytest.approx(floor, abs=0.1) and values[0].healthy_chart == values[0].pre_chart
    rising_weeks = [week for week in range(2, 13) if means[week] >= max(means[week - 1], math.log(floor))]
    assert len(rising_weeks) >= 4
    assert all(values[week].healthy_chart >= values[week - 1].healthy_chart - 0.1 for week in rising_weeks)


def test_a_rookie_qb_the_dynasty_list_ranks_first_is_a_first_round_asset_in_superflex():
    data = _listed(extra={DEEP_QB: 40.0})
    sf, one = _by_id(data, 1, SUPERFLEX)[DEEP_QB], _by_id(data, 1)[DEEP_QB]
    first_round = replay_picks_fit.at(replay_picks.curve(), 12.0)

    assert anchor.anchors(replay_dynasty.redraft(data), True)[DEEP_QB] > pick_value(40.0)    # the QB1 slot
    assert sf.pre_chart > one.pre_chart and sf.chart >= first_round


def test_values_stay_below_the_top_of_the_scale_without_ties_there():
    data = _listed(extra={OTHERS[0]: 1.0, OTHERS[1]: 1.0001})
    assert all(v.healthy_chart <= CHART_MAX for v in _by_id(data, 0).values())     # the draft: the list's own prices
    for week in (1, 5):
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
