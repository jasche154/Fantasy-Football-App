"""Replay League: no buying a dynasty CPU's injured star cheap and selling him healthy for more than his discount.

A dynasty league's injury discount (replay_dynasty_value.injured) is this season's share only, so an out-for-the-season
star still costs most of his value. The chain, on real values (replay_values.knowledge of a dynasty-marked fake season):
the user buys a CPU's best player, out for the season since week HURT, at week BUY, as cheaply as that CPU takes
(packages of the user's players, as test_replay_rebuild_chains pays); then sells him healthy, as dearly as another CPU
pays at week HEALTHY (his value before the injury stands in for next season's healthy one: a fake season has no next
year's market). The round trip may gain the discount he really carried (healthy / injured chart) and one CPU's
round-trip ceiling (test_replay_styles.TRIP_CEILING) on top, never a multiple. The reverse: a CPU never pays the user
more for an injured player than his (discounted) chart, let alone his healthy value. Measured at the shipped
SEASON_SHARE on the fake league's TE5 (chart 444 healthy, 377 at week 9 out for the season): the discount carried
is x1.176, the round trip gains x1.153 (paid 436, sold for 502), inside the ceiling of x1.176 x 1.02; the best a
CPU pays for him hurt is 171."""
import itertools
from dataclasses import replace
from types import MappingProxyType

import pytest

from services import replay_dynasty, replay_dynasty_age, replay_state as rs, replay_values as rv
from services.replay_pool import SKILL, Injury
from tests import replay_fakes as fakes
from tests.test_replay_rebuild_chains import DYNASTY, SLACK, _accepted, _payments, _worth
from tests.test_replay_styles import TRIP_CEILING
from tests.test_replay_trades import USER, with_persona

HURT, BUY, HEALTHY = 6, 9, 5
STAR_CHART = 450.0             # a starter the user's packages can reach (a 1000-point star has no equal package)
SEED = 0


def young(position: str, age: int | None) -> bool:
    """An age multiple of at least 1: an older player out for the season is priced 0 by any CPU (replay_styles.spent),
    so no chain runs through him."""
    return replay_dynasty_age.multiplier(position, age) >= 1


def _season():
    """The fake season, dynasty-marked, and the CPU star who is out for good from week HURT."""
    data = fakes.fake_season()
    state = fakes.drafted_state(DYNASTY)
    know = rv.knowledge(replay_dynasty.view(data), rv.league_settings(DYNASTY), HEALTHY, DYNASTY.end_week, SEED)
    star, seller = min(((pid, team.id) for team in state.teams if not team.is_user for pid in team.roster
                        if know.by_id[pid].position in SKILL and not know.by_id[pid].out and pid != fakes.NEVER_PLAYED_ID
                        and young(know.by_id[pid].position, data.age.get(pid))),
                       key=lambda found: (abs(know.by_id[found[0]].healthy_chart - STAR_CHART), found[0]))
    later = range(HURT, data.last_week + 1)
    hurt = fakes.patched(fakes.tagged(data, {(star, w): Injury("IR") for w in later}),
                         projected={(star, w): None for w in later}, actual={(star, w): None for w in later})
    hurt = replay_dynasty.view(replace(hurt, returns=MappingProxyType({**hurt.returns, (star, HURT): 0})))
    return state, hurt, star, seller


def _know(data, week: int) -> rv.Knowledge:
    return rv.knowledge(data, rv.league_settings(DYNASTY), week, DYNASTY.end_week, SEED)


def _buyer(state, seller: int) -> int:
    return next(team.id for team in state.teams if not team.is_user and team.id != seller)


@pytest.fixture(scope="module")
def chain():
    state, data, star, seller = _season()
    buyer = _buyer(state, seller)
    state = with_persona(with_persona(state, seller, "balanced"), buyer, "balanced")
    injured, healthy = _know(data, BUY), _know(data, HEALTHY)
    at_buy = replace(state, week=BUY)
    paid = [_worth(at_buy, injured, g) for g in _payments(at_buy, injured, USER, injured.by_id[star].chart, ())
            if _accepted(at_buy, injured, seller, g, (star,))]
    user = rs.user_team(state)
    kept = sorted(user.roster, key=lambda p: (injured.by_id[p].position in SKILL, injured.by_id[p].chart))[1:]
    held = replace(rs.team(state, seller), roster=tuple(p for p in rs.team(state, seller).roster if p != star))
    owned = rs.with_team(rs.with_team(state, held), replace(user, roster=(*kept, star)))
    at_sale = replace(owned, week=HEALTHY)
    got = [_worth(at_sale, healthy, h) for h in _payments(at_sale, healthy, buyer, healthy.by_id[star].chart, ())
           if _accepted(at_sale, healthy, buyer, (star,), h)]
    hurt_sale = replace(owned, week=BUY)
    theirs = sorted((p for p in rs.team(hurt_sale, buyer).roster if injured.by_id[p].position in SKILL),
                    key=lambda p: -injured.by_id[p].chart)[:8]
    back = [_worth(hurt_sale, injured, h) for h in [*((p,) for p in theirs), *itertools.combinations(theirs, 2)]
            if _accepted(hurt_sale, injured, buyer, (star,), h)]                  # any package, however small
    return injured.by_id[star], healthy.by_id[star], paid, got, back


def test_the_star_is_out_for_the_season_and_keeps_most_of_his_dynasty_value(chain):
    injured, healthy, *_ = chain
    assert injured.out and injured.news is not None and injured.news.back is None
    assert 0.6 * healthy.healthy_chart < injured.chart < healthy.healthy_chart


def test_buying_him_hurt_and_selling_him_healthy_gains_only_the_discount_he_carried(chain):
    injured, healthy, paid, got, _ = chain
    assert paid and got
    carried = healthy.chart / injured.chart                     # what the market itself expects him to regain
    gained = max(got) / min(paid)
    assert gained <= carried * (1 + TRIP_CEILING["balanced"]) + SLACK, (carried, gained)


def test_a_cpu_never_pays_more_for_an_injured_player_than_his_healthy_value(chain):
    injured, _, _, _, back = chain
    # The rule is his injured chart, not a share of it: what the best accepted package comes to depends on which
    # packages the buyer's roster can make (171 of 377 with one star, 401 of 435 with another).
    assert back and max(back) <= injured.chart * (1 + SLACK) <= injured.healthy_chart
