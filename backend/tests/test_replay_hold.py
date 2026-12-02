"""Replay League: what a CPU holds on to (services/replay_hold.py and its readers in replay_waiver_ai, replay_taxi and
replay_offseason). A dynasty CPU keeps a player out for the season, protects as deep as its rosters and only drops a
player for one worth as much to hold; a redraft league is untouched (its whole season's moves are pinned in
test_one_season_leagues_move_exactly_as_before). Real values: replay_values.knowledge of the fake season, dynasty-marked by replay_dynasty.view."""
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import (replay_dynasty, replay_game as rg, replay_hold as hold, replay_offseason as off,
                      replay_state as rs, replay_values as rv, replay_waiver_ai as ai)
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
    rosters hash to what the code before the dynasty hold rules and the depth-aware position caps produced."""
    import hashlib
    data, settings = fakes.fake_season(), fakes.fake_settings(mode=mode, teams=10)
    state = play_season(rg.create_game(settings, data, 5), settings, data, 5)
    text = "\n".join(f"{e.week}|{e.kind}|{e.team_id}|{e.text}|{e.player_ids}" for e in state.events)
    rosters = "|".join(f"{t.id}:{sorted(rs.held(t))}" for t in state.teams)
    assert hashlib.sha256((text + rosters).encode()).hexdigest()[:16] == "3097da924167213f"
