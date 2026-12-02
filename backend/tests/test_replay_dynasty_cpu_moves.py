"""Replay League: dynasty CPU moves the play-testers questioned (services/replay_waiver_ai.py, replay_styles.py,
replay_taxi.py): no IR swap without a reason that lasts, no price for an old player out for the season, no hold of a
worthless out veteran for being a starter once, and a backup QB kept off the taxi squad. Each test asserts the
one-season answer beside the dynasty one where the rule is dynasty-only. Real values: replay_values.knowledge of the
fake season, dynasty-marked by replay_dynasty.view (helpers from test_replay_hold)."""
from dataclasses import replace

from services import (replay_personas as rp, replay_state as rs, replay_styles as st, replay_taxi as taxi,
                      replay_waiver_ai as ai)
from services.replay_news import Report
from services.replay_pool import Injury
from tests import replay_fakes as fakes
from tests.test_replay_hold import DYNASTY, HURT, WEEK, _bench, _ctx, _out, _setup, _with


def _on_ir(team, player_id):
    return replace(team, roster=tuple(p for p in team.roster if p != player_id), ir=(player_id,))


def test_a_short_injury_to_a_better_player_does_not_evict_a_season_long_one_from_ir():
    know, team = _setup()
    first, second = _bench(know, team)[:2]
    season_long = _out(first, None, healthy=60.0, chart=50.0)           # out for the season, worth little
    short = _out(second, WEEK + 2, healthy=150.0, chart=140.0)          # back in two weeks, worth more
    know = _with(know, season_long, short)
    holding = _on_ir(team, season_long.player_id)
    state = replace(rs.with_team(fakes.drafted_state(DYNASTY), holding), week=WEEK)

    dynasty = rs.team(ai._restash(state, _ctx(know), holding), team.id)
    one_season = rs.team(ai._restash(state, _ctx(replace(know, dynasty=False)), holding), team.id)

    assert dynasty.ir == (season_long.player_id,)                       # nothing lasts about the short one's claim
    assert one_season.ir == (short.player_id,)                          # one season: the slot's player is lost


def test_a_dynasty_ir_swap_needs_the_newcomer_out_clearly_longer():
    know, team = _setup()
    first, second = _bench(know, team)[:2]
    for back, swaps in ((WEEK + 3, False), (WEEK + 5, True)):
        held = _out(first, WEEK + 2, healthy=60.0, chart=55.0)
        newcomer = _out(second, back, healthy=150.0, chart=140.0)
        known = _with(know, held, newcomer)
        holding = _on_ir(team, held.player_id)
        state = replace(rs.with_team(fakes.drafted_state(DYNASTY), holding), week=WEEK)
        after = rs.team(ai._restash(state, _ctx(known), holding), team.id)
        assert (after.ir == (newcomer.player_id,)) is swaps, back


def _old_and_out(know, player_id, age):
    value = replace(know.by_id[player_id], out=True, injury=Injury("IR"), projection=0.0,
                    news=Report(since=HURT, back=None, text="Out for the season"))
    return replace(_with(know, value), age={**know.age, player_id: age})


def test_no_cpu_pays_for_an_old_player_out_for_the_season_in_a_dynasty_league():
    know, team = _setup()
    back = next(p for p in team.roster if know.by_id[p].position == "RB")
    old, young = _old_and_out(know, back, 31), _old_and_out(know, back, 22)
    for persona in ("contender", "balanced", "gambler"):
        mind = replace(st.plain(persona), contending=persona == "contender")
        assert st.spent(old, back) and st.price(old, mind, back) == 0.0
        assert st.price(old, mind, back, own=True) > 0                    # his own: he still holds him
        assert not st.spent(young, back) and st.price(young, mind, back) > 0
        plain = replace(old, dynasty=False)                               # a one-season league: unchanged
        assert not st.spent(plain, back)
        assert st.price(plain, mind, back) == rp.private_value(plain.by_id[back], mind.pricing, mind.hype) * (
            1 - st.CONTEND_BENCH if mind.contending else 1)


def test_a_dynasty_cpu_lets_a_worthless_veteran_go_once_he_is_out_for_the_season():
    know, team = _setup()
    value = _bench(know, team)[0]
    gone = replace(_out(value, None, healthy=3.0, chart=1.0), last_projection=know.replacement[value.position] + 5)
    back = replace(gone, news=Report(since=HURT, back=WEEK + 2, text="out"))
    for player, spare in ((gone, True), (back, False)):
        known = _with(know, player)
        roster = [known.by_id[p] for p in team.roster]
        assert (player.player_id in {v.player_id for v in ai._spare(roster, known, frozenset())}) is spare
        one_season = ai._spare(roster, replace(known, dynasty=False), frozenset())
        assert (player.player_id in {v.player_id for v in one_season}) is (player is gone)


def test_a_cpu_keeps_its_last_backup_qb_off_the_taxi_squad():
    know, team = _setup()
    qbs = sorted((p for p in team.roster if know.by_id[p].position == "QB"), key=lambda p: -know.by_id[p].projection)
    others = [p for p in team.roster if know.by_id[p].position != "QB"]
    free_qbs = [v.player_id for v in know.values if v.position == "QB" and v.player_id not in team.roster
                and not v.out and v.projection > 0]
    starter, rookie, veteran = qbs[0], free_qbs[0], free_qbs[1]
    know = replace(_with(know, replace(know.by_id[rookie], healthy_chart=0.5, chart=0.5, projection=0.1)),
                   experience={**dict.fromkeys(know.by_id, 5), rookie: 0})
    two = replace(team, roster=(*others, starter, rookie))
    three = replace(team, roster=(*others, starter, veteran, rookie))

    assert rookie not in {v.player_id for v in taxi._bench(DYNASTY, know, two)}       # his only backup QB
    assert rookie in {v.player_id for v in taxi._bench(DYNASTY, know, three)}         # one more backup: fine


def _swapped(held_news: Report, new_news: Report) -> bool:
    """Does a dynasty CPU give its IR slot (held: worth less) to a bench player worth more, given their reports?"""
    know, team = _setup()
    first, second = _bench(know, team)[:2]
    held = replace(_out(first, None, healthy=60.0, chart=55.0), news=held_news)
    newcomer = replace(_out(second, None, healthy=150.0, chart=140.0), news=new_news)
    know = _with(know, held, newcomer)
    holding = _on_ir(team, held.player_id)
    state = replace(rs.with_team(fakes.drafted_state(DYNASTY), holding), week=WEEK)
    return rs.team(ai._restash(state, _ctx(know), holding), team.id).ir == (newcomer.player_id,)


PAST_SEASON = Report(since=HURT, back=None, text="No timetable yet", vague=True)    # replay_news: a guess past the end
SEASON = Report(since=HURT, back=None, text="Out for the season")


def test_a_vague_report_with_no_return_week_counts_as_out_past_the_season():
    soon, later = Report(since=HURT, back=WEEK + 2, text="out"), Report(since=HURT, back=WEEK + 4, text="out")
    assert not _swapped(PAST_SEASON, later)            # the slot's player is out longer: he keeps it
    assert not _swapped(SEASON, later)
    assert _swapped(soon, PAST_SEASON)                 # the newcomer is out past the season: he takes it
    assert _swapped(soon, SEASON)
