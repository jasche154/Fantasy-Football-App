"""Replay League: what a CPU holds on to (services/replay_hold.py and its readers in replay_waiver_ai, replay_taxi and
replay_offseason). A dynasty CPU keeps a player out for the season, protects as deep as its rosters and only drops a
player for one worth as much to hold; a redraft league is untouched (its whole season's moves are pinned in
test_one_season_leagues_move_exactly_as_before). Real values: replay_values.knowledge of the fake season, dynasty-marked by replay_dynasty.view."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import (replay_dynasty, replay_game as rg, replay_hold as hold, replay_offseason as off,
                      replay_state as rs, replay_values as rv, replay_waiver_ai as ai)
from services.replay_news import Report
from services.replay_pool import SKILL, Injury
from tests import replay_fakes as fakes
from tests.test_replay_offseason import play_season

HURT, WEEK = 6, 9
DYNASTY = fakes.fake_settings(mode="dynasty", teams=10, bench=12, taxi=2)
REDRAFT = fakes.fake_settings(teams=10)
SEED = 4


def _hurt(data, player_ids):
    """`data` with these players on IR from HURT to the end, never back."""
    later = range(HURT, data.last_week + 1)
    tags = {(pid, w): Injury("IR") for pid in player_ids for w in later}
    gone = {(pid, w): None for pid in player_ids for w in later}
    hurt = fakes.patched(fakes.tagged(data, tags), projected=gone, actual=gone)
    return replace(hurt, returns=MappingProxyType({**hurt.returns, **{(pid, HURT): 0 for pid in player_ids}}))


def _stars(state, know, count: int = 3, each: int = 2) -> list[int]:
    """The `each` best skill players of each of the first `count` CPUs (two: one IR slot can't hold them both)."""
    cpus = [team for team in state.teams if not team.is_user][:count]
    return [p for team in cpus
            for p in sorted((p for p in team.roster if know.by_id[p].position in SKILL and p != fakes.NEVER_PLAYED_ID),
                            key=lambda p: -know.by_id[p].healthy_chart)[:each]]


def _know(data, settings, week):
    return rv.knowledge(data, rv.league_settings(settings), week, settings.end_week, SEED)


@pytest.fixture(scope="module")
def season():
    """A dynasty league on the fake season, three CPUs' two best players out for good from week HURT, played to the
    end (a one-season league's rules keep 3 of the 6: the IR slots)."""
    data = fakes.fake_season()
    first = rg.create_game(DYNASTY, replay_dynasty.view(data), SEED)
    drafted = rg.auto_draft(first, DYNASTY, replay_dynasty.view(data), SEED)
    stars = _stars(drafted, _know(replay_dynasty.view(data), DYNASTY, 1))
    hurt = replay_dynasty.view(_hurt(data, stars))
    return play_season(drafted, DYNASTY, hurt, SEED), hurt, stars


def test_a_dynasty_cpu_keeps_every_star_out_for_the_season(season):
    state, _, stars = season
    held = {pid for team in state.teams for pid in rs.held(team)}
    assert all(pid in held for pid in stars)
    dropped = {pid for event in state.events if event.kind in ("add", "claim", "drop") and "drop" in event.text
               for pid in event.player_ids[-1:]}
    assert not dropped & set(stars)


def test_dynasty_cpus_still_use_the_wire_and_fill_their_rosters(season):
    state, _, _ = season
    moves = [e for e in state.events if e.kind in ("add", "claim") and e.team_id != rs.user_team(state).id]
    assert len(moves) >= 20
    assert all(len(team.roster) >= DYNASTY.roster_size - 1 for team in state.teams if not team.is_user)


def test_out_for_the_season_is_the_first_drop_in_redraft_and_no_drop_in_dynasty():
    data = fakes.fake_season()
    state = fakes.drafted_state(REDRAFT)
    star = _stars(state, _know(data, REDRAFT, 1), 1, 1)[0]
    hurt = _hurt(data, [star])
    team = next(t for t in state.teams if star in t.roster)
    for league, expected in ((hurt, True), (replay_dynasty.view(hurt), False)):
        know = _know(league, REDRAFT, WEEK)
        roster = [know.by_id[pid] for pid in team.roster]
        spare = ai._spare(roster, know, hold.protected(know, REDRAFT))
        assert know.by_id[star].out and hold.season_over(know.by_id[star])
        assert (bool(spare) and spare[0].player_id == star) is expected
        assert (star in {v.player_id for v in spare}) is expected


def test_a_dynasty_league_protects_as_deep_as_its_rosters():
    know = _know(replay_dynasty.view(fakes.fake_season()), DYNASTY, WEEK)
    plain = _know(fakes.fake_season(), DYNASTY, WEEK)
    deep = replace(DYNASTY, teams=12, bench=15)
    assert hold.protected_count(plain, deep) == 100
    assert hold.protected_count(know, deep) == 12 * (deep.roster_size - 2 - hold.CHURN_SPOTS)
    assert hold.protected_count(know, replace(deep, bench=1)) == 100         # never fewer than a one-season league
    assert len(hold.protected(know, DYNASTY)) == hold.protected_count(know, DYNASTY)


def test_a_dynasty_add_must_be_worth_as_much_to_hold():
    know = _know(replay_dynasty.view(fakes.fake_season()), DYNASTY, WEEK)
    plain = _know(fakes.fake_season(), DYNASTY, WEEK)
    ranked = sorted((v for v in know.values if v.position in SKILL), key=lambda v: -v.healthy_chart)
    better, worse = ranked[10], ranked[200]
    assert hold.holds_up(know, better, worse) and not hold.holds_up(know, worse, better)
    assert hold.holds_up(plain, plain.by_id[worse.player_id], plain.by_id[better.player_id])


def test_the_cut_down_keeps_a_star_on_preseason_ir():
    data = fakes.fake_season()
    know = _know(replay_dynasty.view(data), DYNASTY, 1)
    team = fakes.drafted_state(DYNASTY).teams[3]
    star = max(team.roster, key=lambda p: know.by_id[p].healthy_chart)
    hurt = replay_dynasty.view(fakes.tagged(data, {(star, 1): Injury("PUP")}))
    know = _know(hurt, DYNASTY, 0)
    extra = [v.player_id for v in know.values if v.position == "WR" and v.player_id not in team.roster][:3]
    over = replace(team, roster=(*team.roster, *extra))
    cuts = off._cut_order(over, DYNASTY, know)
    assert len(cuts) == 3 and star not in cuts and know.by_id[star].out
    assert max(know.by_id[p].healthy_chart for p in cuts) <= min(
        know.by_id[p].healthy_chart for p in over.roster if p not in cuts and know.by_id[p].position in SKILL)


@pytest.mark.parametrize("week", [3, 9])
def test_no_hindsight(week):
    data = replay_dynasty.view(fakes.fake_season())
    other = replay_dynasty.view(fakes.future_changed(fakes.fake_season(), week))
    mine, theirs = _know(data, DYNASTY, week), _know(other, DYNASTY, week)
    assert hold.protected(mine, DYNASTY) == hold.protected(theirs, DYNASTY)
    assert {v.player_id: hold.worth(mine, v) for v in mine.values} == {v.player_id: hold.worth(theirs, v)
                                                                        for v in theirs.values}


@pytest.mark.parametrize("mode", ["redraft", "keeper"])
def test_one_season_leagues_move_exactly_as_before(mode):
    """A whole 10-team season (draft, waivers, free agency, IR, trades) on a fixed seed: the event log and the final
    rosters hash to what the code before the dynasty hold rules and the depth-aware position caps produced, re-pinned
    once on purpose when the one-season chart's form began reading workload (replay_form) and the latest projection
    weight went to 0.25 (replay_role), and again when a game without a touch became zero workload (replay_form): a
    deliberate change of every league's values, not of the hold rules. It hashes moves, which read charts rounded to
    0.1, so a float's last digit could flip one only through a rounding edge or a tie; checked against Python 3.12+'s
    compensated float sums (emulated with math.fsum) and a one-ulp exp / log: the same hash. Ties of model scores
    are compared at replay_chart.TIE_DIGITS for that reason."""
    import hashlib
    data, settings = fakes.fake_season(), fakes.fake_settings(mode=mode, teams=10)
    state = play_season(rg.create_game(settings, data, 5), settings, data, 5)
    text = "\n".join(f"{e.week}|{e.kind}|{e.team_id}|{e.text}|{e.player_ids}" for e in state.events)
    rosters = "|".join(f"{t.id}:{sorted(rs.held(t))}" for t in state.teams)
    assert hashlib.sha256((text + rosters).encode()).hexdigest()[:16] == "bfa1ae457c608ee4"


# ---------------- the dynasty branches of replay_waiver_ai, one by one ----------------

def _setup():
    """(dynasty Knowledge at WEEK, a CPU team, its roster values) on the drafted fake league."""
    know = _know(replay_dynasty.view(fakes.fake_season()), DYNASTY, WEEK)
    team = next(t for t in fakes.drafted_state(DYNASTY).teams if not t.is_user)
    return know, team


def _with(know, *changed):
    """`know` with these values in place of the ones of the same ids (a dynasty flag of `dynasty` when given)."""
    by_id = {**know.by_id, **{v.player_id: v for v in changed}}
    return replace(know, by_id=MappingProxyType(by_id), values=tuple(by_id[v.player_id] for v in know.values))


def _ctx(know):
    return replace(ai._context(know, DYNASTY), protected=frozenset())         # nobody protected: the rule alone


def _bench(know, team, position=None) -> list:
    starting = rv.starters(know, team.roster, DYNASTY)
    return [know.by_id[p] for p in team.roster if p not in starting and know.by_id[p].position in SKILL
            and (position is None or know.by_id[p].position == position)]


def _out(value, back, healthy, chart):
    tag = Injury("IR")
    news = Report(since=HURT, back=back, text="out")
    return replace(value, out=True, injury=tag, news=news, projection=0.0, last_projection=0.0,
                   healthy_chart=healthy, chart=chart, healthy_value=0.0)


def test_cover_fills_an_empty_slot_with_a_free_agent_worth_less_to_hold():
    know, team = _setup()
    ends = [replace(know.by_id[p], out=True, projection=0.0, injury=Injury("O"))
            for p in team.roster if know.by_id[p].position == "TE"]
    taken = {p for t in fakes.drafted_state(DYNASTY).teams for p in t.roster}
    free = replace(next(v for v in know.values if v.position == "TE" and v.player_id not in taken and v.projection > 0),
                   healthy_chart=0.1, chart=0.1)
    know = _with(know, *ends, free)
    roster = [know.by_id[p] for p in team.roster]
    assert "TE" in rv.idle_slots(know, team.roster, DYNASTY)

    move = ai._cover(roster, [free], _ctx(know))

    assert move is not None and move[0] == free.player_id and move[1] is not None
    assert not hold.holds_up(know, free, know.by_id[move[1]])        # the lineup comes first: not worth it to hold


def test_the_ir_slot_goes_to_the_out_player_worth_most_to_hold_in_dynasty_only():
    know, team = _setup()
    first, second = _bench(know, team)[:2]
    back_soon = _out(first, WEEK + 2, healthy=80.0, chart=70.0)          # the one-season pick: he is back this year
    lost = _out(second, None, healthy=150.0, chart=60.0)                 # out for the season, worth more next year
    know = _with(know, back_soon, lost)
    group = [know.by_id[p] for p in team.roster]

    assert ai._stash_pick(group, _ctx(know)).player_id == lost.player_id
    assert ai._stash_pick(group, _ctx(replace(know, dynasty=False))).player_id == back_soon.player_id

    state = fakes.drafted_state(DYNASTY)
    holding = replace(team, roster=tuple(p for p in team.roster if p != back_soon.player_id), ir=(back_soon.player_id,))
    state = replace(rs.with_team(state, holding), week=WEEK)
    swapped = rs.team(ai._restash(state, _ctx(know), holding), team.id)
    kept = rs.team(ai._restash(state, _ctx(replace(know, dynasty=False)), holding), team.id)
    assert swapped.ir == (lost.player_id,) and kept.ir == (back_soon.player_id,)


def test_a_dynasty_cpu_keeps_an_out_player_worth_holding_who_is_not_back_this_season():
    know, team = _setup()
    gone = _out(_bench(know, team)[0], None, healthy=ai.KEEP_OUT_CHART + 10, chart=1.0)
    know = _with(know, gone)
    roster = [know.by_id[p] for p in team.roster]

    assert gone.player_id not in {v.player_id for v in ai._spare(roster, know, frozenset())}
    assert ai._spare(roster, replace(know, dynasty=False), frozenset())[0].player_id == gone.player_id


def test_close_by_chart_keeps_a_dynasty_order():
    know, team = _setup()
    low, high = (replace(v, healthy_value=10.0) for v in _bench(know, team)[:2])
    low, high = replace(low, healthy_chart=100.0), replace(high, healthy_value=12.0, healthy_chart=10.0)

    assert ai._close_by_chart([low, high], know) == [low, high]
    assert ai._close_by_chart([low, high], replace(know, dynasty=False)) == [high, low]


def test_an_upgrade_weighs_what_a_dynasty_drop_is_worth_to_hold():
    know, team = _setup()
    position = next(p for p in ("WR", "RB") if len(_bench(know, team, p)) >= 1)
    held = replace(_bench(know, team, position)[0], chart=0.0, healthy_value=0.0, healthy_chart=300.0)
    taken = {p for t in fakes.drafted_state(DYNASTY).teams for p in t.roster}
    free = replace(next(v for v in know.values if v.position == position and v.player_id not in taken
                        and not v.out), chart=200.0, healthy_chart=200.0)
    know = _with(know, held, free)
    roster = [know.by_id[p] for p in team.roster]

    others = frozenset(p for p in team.roster if p != held.player_id)       # he is the only one it can spare

    one_season = ai._upgrade(roster, [free], replace(_ctx(replace(know, dynasty=False)), protected=others))
    dynasty = ai._upgrade(roster, [free], replace(_ctx(know), protected=others))

    assert one_season == (free.player_id, held.player_id)                 # 200 clears 1.5 x his chart of 0
    assert dynasty is None                                                 # not 1.5 x the 300 he is worth to hold
