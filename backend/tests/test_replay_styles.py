"""Replay League: the newer CPU trade styles (fan, stasher, haggler, contender, dealer, tilted), the "high on"
mark-up, the need bonus and why a CPU says no (services/replay_personas.py, replay_styles.py, replay_fans.py,
replay_trade_value.py, replay_trades.py).

Leagues come from test_replay_trades (fakes.drafted_state() on its plain chart; the user is team 1).
"""
import itertools
from collections import Counter
from dataclasses import replace

import pytest

from services import (
    replay_counter, replay_fans as fans, replay_mood, replay_personas as rp, replay_state as rs,
    replay_styles as st, replay_trade_ai as ai, replay_trade_value as tv, replay_trades as rt, replay_values as rv,
)
from services.replay_news import Report
from services.replay_slots import own_slots
from services.replay_pool import SKILL
from tests.test_replay_trades import (
    FAIR, NEEDS_RB, SETTINGS, USER, league, lock_free_agents, star, values,
)

CPU = NEEDS_RB                  # CPU 9: short at RB (replay_styles.position_needs agrees)


def with_team(state: rs.State, team_id: int, **fields) -> rs.State:
    return rs.with_team(state, replace(rs.team(state, team_id), **fields))


def results(state: rs.State, team_id: int, won: list[bool]) -> rs.State:
    """`state` with one fake regular-season result per entry: team_id wins or loses; everyone else splits."""
    ids = [t.id for t in state.teams]
    others = [t for t in ids if t != team_id]
    played = []
    for week, win in enumerate(won, start=1):
        pairs = ((team_id, others[0]), *zip(others[1::2], others[2::2]))
        scores = {t: 100.0 for t in ids} | {team_id: 120.0 if win else 80.0}
        played.append(rs.WeekResult(week, pairs, scores, {}, {}))
    return replace(state, results=tuple(played))


def chart(know, pid: int) -> float:
    return know.by_id[pid].chart


# ---------------- assignment ----------------

@pytest.mark.parametrize("cpus", [1, 2, 3, 7, 11, 15])
def test_assignment_keeps_a_shark_and_a_panicky_and_no_style_on_more_than_two_cpus(cpus):
    ids = list(range(2, 2 + cpus))
    seen = Counter()
    for seed in range(40):
        picked = rp.assign(seed, ids)
        counts = Counter(picked.values())
        assert set(picked) == set(ids) and max(counts.values()) <= rp.MAX_PER_STYLE
        if cpus >= 2:
            assert counts["shark"] >= 1 and counts["panicky"] >= 1
        seen.update(counts)
    assert rp.assign(3, ids) == rp.assign(3, ids)
    if cpus >= 7:
        assert set(seen) == set(rp.PERSONAS)          # every style turns up


def test_old_saves_keep_their_styles_and_load_without_the_new_fields():
    state = league()[0]
    text = rs.to_json(state).replace(',"fan_of":null', "")
    offer = rs.Offer(1, 1, USER, CPU, (1,), (2,), "declined")
    old = rs.state_from_json(rs.to_json(replace(state, offers=(offer,))).replace(',"reply":null', "")
                             .replace(',"kind":""', ""))

    assert '"fan_of"' not in text and rs.state_from_json(text).teams == state.teams
    assert old.offers[0].kind == "" and old.offers[0].reply is None and [t.persona for t in old.teams] == [t.persona for t in state.teams]


# ---------------- fan ----------------

def test_the_rival_table_covers_every_team_and_oak_is_lv():
    assert len(fans.RIVALS) == 32 and set(fans.RIVALS.values()) <= set(fans.RIVALS)
    assert all(fans.nickname(code) != code for code in fans.RIVALS)
    kc = rs.Team(2, "x", False, (), 0.0, {}, persona="fan", fan_of="KC")
    assert fans.banned(kc, "OAK") and fans.banned(kc, "LV") and not fans.banned(kc, "KC")
    assert not fans.banned(replace(kc, fan_of=None), "LV")


def test_a_fans_tendency_names_his_team_and_its_rival():
    assert rp.tendency("fan", rp.TENDENCY_WEEKS, "CHI") == "Bears fan. Wants no Packers."
    assert rp.tendency("fan", rp.TENDENCY_WEEKS, "LA") == "Rams fan. Wants no 49ers."
    assert rp.tendency("fan", rp.TENDENCY_WEEKS - 1, "CHI") is None


def test_a_new_fan_gets_a_seeded_favourite_and_nobody_else_does():
    from services import replay_draft
    seed = next(s for s in range(200) if "fan" in rp.assign(s, [t for t in range(1, 13) if t != 1]).values())
    teams = replay_draft.new_game(SETTINGS, seed).teams

    assert all((t.fan_of in fans.RIVALS) == (t.persona == "fan") for t in teams)
    assert replay_draft.new_game(SETTINGS, seed).teams == teams


def test_a_fan_values_his_teams_players_ten_percent_more_his_own_and_the_ones_he_buys():
    know = values(p1=star(400.0, team="CHI"), p2=star(400.0, team="DET"))
    mind = replace(st.plain("fan"), fan_of="CHI")

    assert st.price(know, mind, 1) == pytest.approx(440.0) and st.price(know, mind, 1, own=True) == pytest.approx(440.0)
    assert st.price(know, mind, 2) == pytest.approx(400.0)
    assert tv.tally(know, mind, [2], [1], [], 0.0, 1.0, True).score > tv.tally(know, "balanced", [2], [1], [], 0.0, 1.0,
                                                                               True).score


@pytest.fixture
def fan_of_rival(monkeypatch):
    """fan_of_rival(team code) -> a favourite whose rival is that team (one added to the table when no real
    team hates it)."""
    def pick(team_code: str) -> str:
        found = next((fav for fav, hated in fans.RIVALS.items() if hated == fans.club(team_code)), None)
        if found is None:
            monkeypatch.setattr(fans, "RIVALS", {**fans.RIVALS, "TST": fans.club(team_code)})
            found = "TST"
        return found
    return pick


def test_a_fan_turns_down_any_trade_that_brings_him_a_rivals_player(fan_of_rival):
    state, know = league()
    to_team, give, get = FAIR
    favourite = fan_of_rival(know.by_id[give[0]].team)
    fan = with_team(state, to_team, persona="fan", fan_of=favourite)

    assert rt.evaluate(state, SETTINGS, know, USER, to_team, give, get).accepted
    verdict = rt.evaluate(fan, SETTINGS, know, USER, to_team, give, get, explain=True)
    assert not verdict.accepted and (verdict.decline, verdict.decline_player) == ("decline_rival", give[0])
    assert any(fans.nickname(fans.RIVALS[favourite]) in reason for reason in verdict.reasons)


def test_a_fan_never_proposes_or_is_offered_a_rivals_player(fan_of_rival):
    state, know = league()
    user = rs.user_team(state)
    hated = fans.club(know.by_id[user.roster[0]].team)
    fan = rs.team(with_team(state, CPU, persona="fan", fan_of=fan_of_rival(hated)), CPU)
    state = rs.with_team(state, fan)
    other = rs.team(state, 5)

    for sender, receiver, side in ((user, fan, 0), (other, fan, 0), (fan, other, 1)):
        for deal in ai._candidates(state, SETTINGS, know, sender, receiver):
            assert not any(fans.club(know.by_id[pid].team) == hated for pid in deal[side])


def test_a_fan_never_drafts_a_rivals_player_while_anyone_else_fits(fan_of_rival):
    from services import replay_draft, replay_game as rg
    from tests import replay_fakes as fakes
    data, seed = fakes.fake_season(), 3
    base = replay_draft.new_game(SETTINGS, seed)
    plain = rg.auto_draft(with_team(base, CPU, persona="fan"), SETTINGS, data, seed)
    known = data.as_of(0)
    drafted = Counter(fans.club(known.team_at(pid, 0)) for pid in rs.team(plain, CPU).roster)
    hated = next(code for code, _ in drafted.most_common() if code in fans.RIVALS.values())

    banned = rg.auto_draft(with_team(base, CPU, persona="fan", fan_of=fan_of_rival(hated)), SETTINGS, data, seed)

    assert drafted[hated] >= 1
    assert all(fans.club(known.team_at(pid, 0)) != hated for pid in rs.team(banned, CPU).roster)


def test_a_fan_covers_a_slot_with_a_rivals_player_only_when_nobody_else_can_play_it(fan_of_rival):
    from services import replay_cover
    state, know = league()
    team = rs.team(state, CPU)
    qbs = [pid for pid in team.roster if know.by_id[pid].position == "QB"]
    state = with_team(state, CPU, roster=tuple(pid for pid in team.roster if pid not in qbs))
    first = replay_cover._cover_move(state, SETTINGS, know, CPU)[0]
    hated = know.by_id[first].team
    state = with_team(state, CPU, persona="fan", fan_of=fan_of_rival(hated))

    second = replay_cover._cover_move(state, SETTINGS, know, CPU)[0]
    others = [v.player_id for v in know.values if v.position == "QB" and v.team != hated
              and v.player_id not in rs.rostered(state)]
    forced = replay_cover._cover_move(replace(state, locked=tuple(others)), SETTINGS, know, CPU)[0]

    assert know.by_id[second].team != hated and second != first
    assert know.by_id[forced].team == hated


def test_a_fan_never_claims_or_adds_a_rivals_player(fan_of_rival):
    from services import replay_waiver_ai as wai
    from tests.test_replay_trades import chart_knowledge
    state, know = replace(league()[0], phase="waivers", week=6), chart_knowledge(6)
    claims = wai.cpu_claims(state, SETTINGS, know, 0)
    team_id, made = next(iter(claims.items()))
    hated = fans.club(know.by_id[made[0].add].team)
    state = with_team(state, team_id, persona="fan", fan_of=fan_of_rival(hated))

    assert all(fans.club(know.by_id[c.add].team) != hated for c in wai.cpu_claims(state, SETTINGS, know, 0).get(team_id, []))
    after = wai.cpu_free_agency(replace(state, phase="open"), SETTINGS, know, 0)
    added = set(rs.team(after, team_id).roster) - set(rs.team(state, team_id).roster)
    assert all(fans.club(know.by_id[pid].team) != hated for pid in added)


# ---------------- stasher ----------------

def test_a_stasher_takes_off_half_the_markets_injury_discount_for_a_player_with_a_return_date():
    back = Report(5, 9, "Out; expected back in week 9.")
    hurt = values(p1=star(300.0, healthy_chart=700.0, out=True, news=back))
    gone = values(p1=star(300.0, healthy_chart=700.0, out=True, news=replace(back, back=None)))

    assert rp.private_value(hurt.by_id[1], "stasher") == pytest.approx(300 + 0.5 * 400)
    assert rp.private_value(hurt.by_id[1], "balanced") == pytest.approx(300.0)
    assert rp.private_value(gone.by_id[1], "stasher") == pytest.approx(300.0)       # no return date: the chart


def test_a_stasher_pays_more_than_anyone_for_a_hurt_star_and_looks_at_them_first():
    back = Report(5, 9, "Out; expected back in week 9.")
    know = values(p1=star(300.0, healthy_chart=700.0, out=True, news=back), p2=star(360.0))
    scores = {p: tv.tally(know, p, [2], [1], [], 0.0, 1.0, True).score for p in rp.PERSONAS}

    assert max(scores, key=scores.get) == "stasher" and scores["stasher"] > 0 > scores["balanced"]
    assert ai._order(know.by_id[1], "stash") < ai._order(know.by_id[2], "stash")


# ---------------- haggler ----------------

def test_a_hagglers_opening_offer_gives_less_and_his_counter_his_normal_edge():
    assert rp.offer_edge("haggler") == (-0.15, -0.10)
    assert rp.offer_edge("haggler", counter=True) == rp.HAGGLE_COUNTER_EDGE == (0.05, 0.07)
    assert rp.offer_edge("balanced", counter=True) == rp.offer_edge("balanced")
    assert ai.generous(rp.offer_edge("haggler"), 100.0, 88.0) and not ai.generous(rp.offer_edge("haggler"), 100.0, 106.0)


def _haggler_league():
    """A league where the haggler (CPU 9) has an opening offer for one of the user's players, and that offer."""
    state, know = league()
    state = with_team(state, CPU, persona="haggler")
    user, haggler = rs.user_team(state), rs.team(state, CPU)
    deal = ai._best_deal(state, SETTINGS, know, user, haggler, want=True)
    assert deal is not None
    return rt.record_offer(state, CPU, USER, deal[1], deal[0], "pending"), know


def test_a_haggler_always_counters_a_declined_opening_offer_and_the_counter_stands_when_accepted():
    state, know = _haggler_league()
    opening = state.offers[-1]
    declined = rt.respond(state, SETTINGS, know, opening.id, accept=False)

    countered = replay_counter.haggle_counter(declined, SETTINGS, know,
                                              next(o for o in declined.offers if o.id == opening.id))
    counter = countered.offers[-1]
    verdict = rt.evaluate(countered, SETTINGS, know, USER, CPU, counter.get, counter.give, offered=True, counter=True)

    wanted = max(opening.get, key=lambda pid: chart(know, pid))
    assert counter.counter_to == opening.id and counter.status == "pending" and wanted in counter.get
    assert ai.generous(rp.HAGGLE_COUNTER_EDGE, verdict.value_give, verdict.value_get)
    assert rt.respond(countered, SETTINGS, know, counter.id, accept=True).offers[-1].status == "accepted"
    assert replay_counter.haggle_counter(countered, SETTINGS, know, countered.offers[-2]) is countered   # once


def test_nobody_but_a_haggler_counters_a_declined_offer_of_his_own():
    state, know = _haggler_league()
    opening = state.offers[-1]
    calm = with_team(rt.respond(state, SETTINGS, know, opening.id, accept=False), CPU, persona="balanced")

    assert replay_counter.haggle_counter(calm, SETTINGS, know, calm.offers[-1]) is calm


# ---------------- contender ----------------

def test_a_contender_contends_in_a_playoff_spot_from_league_week_four():
    state = league()[0]

    assert not st.contending(results(state, CPU, [True, True]), SETTINGS, CPU)
    assert st.contending(results(state, CPU, [True, True, True]), SETTINGS, CPU)
    assert not st.contending(results(state, CPU, [False, False, False]), SETTINGS, CPU)


def test_a_contending_contender_pays_more_for_starters_and_less_for_depth():
    state, know = league()
    state = with_team(results(state, CPU, [True] * 3), CPU, persona="contender")
    team = rs.team(state, CPU)
    starters = rv.starters(know, team.roster, SETTINGS)
    starter = next(pid for pid in team.roster if pid in starters and know.by_id[pid].position in SKILL)
    bench = next(pid for pid in team.roster if pid not in starters and know.by_id[pid].position in SKILL)
    mind = st.mind_for(state, SETTINGS, know, team, sends=(starter, bench))
    calm_state = with_team(state, CPU, persona="balanced")
    calm = st.mind_for(calm_state, SETTINGS, know, rs.team(calm_state, CPU), sends=(starter, bench))

    assert mind.contending and not calm.contending
    assert st.price(know, mind, starter) == pytest.approx(st.price(know, calm, starter) * (1 + st.CONTEND_START))
    assert st.price(know, mind, bench) == pytest.approx(st.price(know, calm, bench) * (1 - st.CONTEND_BENCH))


# ---------------- dealer ----------------

def test_a_dealer_offers_most_weeks_counters_often_and_looks_at_two_for_two_first():
    state, know = league()
    state = with_team(state, CPU, persona="dealer")
    deals = ai._candidates(state, SETTINGS, know, rs.team(state, 5), rs.team(state, CPU))

    assert rp.offer_rate("dealer") == 0.5 and rp.counter_rate("dealer") >= 0.9
    assert deals and len(deals[0][0]) == len(deals[0][1]) == 2


def test_a_dealer_makes_extra_cpu_attempts_with_himself_in_every_pair(monkeypatch):
    state, know = league()
    state = with_team(state, CPU, persona="dealer")
    asked = []
    monkeypatch.setattr(ai, "_cpu_attempt", lambda s, settings, k, dice, with_team=None: asked.append(with_team) or s)
    monkeypatch.setattr(ai, "_user_offer", lambda s, *rest: s)
    for seed in range(20):
        ai.cpu_trades(state, SETTINGS, know, seed)

    assert asked.count(CPU) >= 5 and set(asked) == {None, CPU}


# ---------------- tilted ----------------

def test_a_tilted_manager_prices_like_panicky_offers_more_and_gives_more_after_two_straight_losses():
    state = with_team(league()[0], CPU, persona="tilted")
    team = rs.team(state, CPU)

    assert rp.now(results(state, CPU, [False]), team) == "tilted"
    assert rp.now(results(state, CPU, [True, False, False]), team) == "panicky"
    assert rp.offer_rate("tilted", 1) == rp.OFFER_RATE["tilted"] < rp.offer_rate("tilted", 2) == rp.TILT_OFFER_RATE
    assert [rp.offer_edge("tilted", n) for n in (0, 2, 3, 4, 9)] == [
        rp.OFFER_EDGE["tilted"], (0.08, 0.10), (0.10, 0.13), (0.12, 0.15), (0.12, 0.15)]
    assert rp.edge(results(state, CPU, [False] * 3), team) == (0.10, 0.13)
    assert rp.private_value(replace(league()[1].values[0], form_chart=-100.0), "tilted") == league()[1].values[0].chart


# ---------------- attachment ----------------

def test_high_on_a_player_asks_eight_percent_at_the_threshold_and_fifteen_for_a_strong_feeling():
    def mark(strength: float) -> float:
        know = values(p1=star(500.0, form_chart=strength * 500.0))
        return st.markup(know, st.plain("balanced"), 1)

    assert mark(0.05) == 0.0
    assert mark(replay_mood.HIGH) == pytest.approx(st.ATTACH_LOW)
    assert mark(0.16) == pytest.approx((st.ATTACH_LOW + st.ATTACH_HIGH) / 2)
    assert mark(0.5) == pytest.approx(st.ATTACH_HIGH)


def test_the_mark_up_raises_what_he_asks_from_any_buyer_and_the_feeling_and_price_agree():
    know = values(p1=star(500.0, form_chart=0.2 * 500.0), p2=star(500.0))
    for to_user in (True, False):
        loved = tv.tally(know, "balanced", [1], [2], [], 0.0, 1.0, to_user)
        assert loved.sent == pytest.approx(500.0 * (1 + st.markup(know, st.plain("balanced"), 1)))
        plain = tv.tally(know, "balanced", [1], [2], [], 0.0, 1.0, to_user, attach=False)
        assert loved.score < plain.score and plain.sent == pytest.approx(500.0)
    # a contender's bench price is lower, but he never asks under the chart for a player he is high on
    mind = replace(st.plain("contender"), contending=True)
    assert st.price(know, mind, 1, own=True) >= 500.0 * (1 + st.ATTACH_LOW)
    worried = values(p1=star(500.0, form_chart=-0.3 * 500.0, team="CHI"))
    assert st.price(worried, replace(st.plain("fan"), fan_of="GB"), 1, own=True) <= 500.0
    assert st.price(worried, replace(st.plain("fan"), fan_of="CHI"), 1, own=True) > 500.0     # never worried about his own club


# ---------------- need bonus ----------------

def test_needs_and_deep_come_from_the_lineup_against_the_leagues_starters():
    state, know = league()
    needs = st.position_needs(state, SETTINGS, know)

    assert "RB" in needs[CPU][0]
    for team in state.teams:
        need, deep = needs[team.id]
        assert not need & deep
        for position in need:
            slots = SETTINGS.starters[position]
            mine = st._healthy(know, team.roster, position)
            assert len(mine) < slots or mine[slots - 1] < st.NEED_SHARE * max(
                st._healthy(know, t.roster, position)[slots - 1] for t in state.teams)


def test_the_need_bonus_pays_on_the_net_gain_at_a_needed_position_from_a_new_starter_only():
    know = values(p1=star(400.0, position="RB"), p2=star(400.0, position="WR"), p3=star(400.0, position="TE"),
                  p4=star(380.0, position="RB"))
    mind = replace(st.plain("balanced"), needs=frozenset({"RB"}), deep=frozenset({"WR"}), filling=frozenset({1}))

    def need(sends, kept, gain=0.0, who=mind):
        return tv.tally(know, who, sends, kept, [], gain, 1.0, True)

    assert need([3], [1]).need == pytest.approx(0.05 * 400)
    assert need([2], [1]).need == pytest.approx(0.10 * 400)                 # paid only from depth
    assert need([4], [1]).need == pytest.approx(0.05 * 20)                  # a back for a back: the net gain only
    assert need([1], [2]).need == 0.0
    assert need([3], [1], who=replace(mind, filling=frozenset())).need == 0.0       # he would not start
    gained = need([2], [1], gain=10.0)
    assert gained.lineup > 0 and tv.LINEUP_WEIGHT * gained.lineup + gained.need == pytest.approx(st.NEED_CAP * 400)


def test_a_team_short_at_a_position_earns_nothing_for_swapping_a_starter_there_for_a_lesser_one():
    """Team 3 needs RB: its starting back for another team's slightly lesser back made it weaker yet paid a bonus."""
    state, know = league()
    needy = next(t for t in state.teams if not t.is_user and "RB" in st.position_needs(state, SETTINGS, know)[t.id][0])
    backs = sorted((p for p in needy.roster if know.by_id[p].position == "RB"), key=lambda p: -chart(know, p))
    other = next(t for t in state.teams if not t.is_user and t.id != needy.id)
    lesser = max((p for p in other.roster if know.by_id[p].position == "RB" and chart(know, p) < chart(know, backs[0])),
                 key=lambda p: chart(know, p))
    side = rt._side(state, SETTINGS, know, needy, other, (backs[0],), (lesser,), (), rt.free_agents(state, know))

    assert side.tally.need == 0.0


def test_a_superflex_slot_counts_as_a_qb_slot_for_needs():
    from tests import replay_fakes as fakes
    superflex = fakes.fake_settings(starters={"QB": 1, "RB": 2, "WR": 2, "TE": 1, "FLEX": 1, "SUPERFLEX": 1,
                                              "K": 1, "DST": 1})
    state, know = league(settings=superflex)

    assert own_slots("QB", superflex.starters) == 2 and own_slots("RB", superflex.starters) == 2
    one_qb = [t.id for t in state.teams if len(st._healthy(know, t.roster, "QB")) < 2]
    needs = st.position_needs(state, superflex, know)
    assert one_qb and all("QB" in needs[tid][0] for tid in one_qb)


def test_the_needs_cache_is_read_only_and_cleared_with_the_season_caches():
    from services import replay_pool
    state, know = league()
    needs = st.position_needs(state, SETTINGS, know)

    with pytest.raises(TypeError):
        needs[CPU] = (frozenset(), frozenset())            # type: ignore[index]
    assert st.position_needs(state, SETTINGS, know) is needs
    replay_pool.clear_cache()
    assert st.position_needs(state, SETTINGS, know) is not needs


# ---------------- why a CPU says no ----------------

def test_a_cpu_with_no_lineup_room_says_so():
    from tests.test_replay_trades import DEEP_AT_WR, P
    only_te, back = P("TE", 25), P("RB", 10)
    state, know = league(changes={only_te: star(500.0), back: star(900.0, star=1.0)})
    locked = lock_free_agents(state, know, "TE")

    verdict = rt.evaluate(locked, SETTINGS, know, USER, DEEP_AT_WR, [back], [only_te], explain=True)
    assert not verdict.accepted and verdict.decline == "decline_room"


def test_a_lowball_gets_a_value_reply_naming_the_player_asked_for():
    """His worst player for their best: it also costs them a starter, but that is not why they say no."""
    state, know = league()
    cpu, user = rs.team(state, CPU), rs.user_team(state)
    best = max(cpu.roster, key=lambda pid: chart(know, pid))
    worst = min((pid for pid in user.roster if know.by_id[pid].position in SKILL), key=lambda pid: chart(know, pid))

    verdict = rt.evaluate(state, SETTINGS, know, USER, CPU, [worst], [best], explain=True)
    assert not verdict.accepted and (verdict.decline, verdict.decline_player) == ("decline_value", best)
    assert not chart(know, worst) > (1 - 0.15) * chart(know, best)          # a real lowball


def _close_deal(state, know):
    """A 1-for-1 the CPU accepts with less than 5% to spare: (user's player, its player)."""
    user, cpu = rs.user_team(state), rs.team(state, CPU)
    for mine in (pid for pid in user.roster if know.by_id[pid].position in SKILL):
        for theirs in (pid for pid in cpu.roster if know.by_id[pid].position in SKILL):
            verdict = rt.evaluate(state, SETTINGS, know, USER, CPU, [mine], [theirs])
            if verdict.accepted and 0 < verdict.score < 0.05 * chart(know, theirs):
                return mine, theirs
    raise AssertionError("no close deal in the fake league")


def test_a_cpu_high_on_the_player_asked_for_turns_down_what_it_would_take_without_the_mark_up():
    state, know = league()
    mine, theirs = _close_deal(state, know)
    loved = {theirs: {"form_chart": 0.3 * chart(know, theirs)}}
    state, know = league(changes=loved)

    verdict = rt.evaluate(state, SETTINGS, know, USER, CPU, [mine], [theirs], explain=True)
    assert replay_mood.feeling(know.by_id[theirs], "balanced").kind == "high"
    assert not verdict.accepted and (verdict.decline, verdict.decline_player) == ("decline_attached", theirs)


def test_decline_need_only_when_the_lineup_loss_alone_sank_the_deal():
    """Over every 1-for-1 the user offers CPU 9 that it turns down while losing lineup value, the reply is
    decline_need exactly when the lineup loss sank it (`lineup_led`: without it the deal passes, or it is bigger
    than the value gap left), else a value reply."""
    state, know = league()
    cpu, user = rs.team(state, CPU), rs.user_team(state)
    seen = set()
    for mine in (pid for pid in user.roster if know.by_id[pid].position in SKILL):
        for theirs in (pid for pid in cpu.roster if know.by_id[pid].position in SKILL):
            side = rt._side(state, SETTINGS, know, cpu, user, (theirs,), (mine,), (), rt.free_agents(state, know))
            if side.tally.score >= 0 or side.tally.lineup >= 0 or not side.market_ok or side.drops is None \
                    or side.cover is None or any(st.markup(know, side.mind, p) for p in side.sends):
                continue
            kind = rt._decline(SETTINGS, know, side)[0]
            rest = side.rescore(gain_per_week=0.0).score
            led = rest >= 0 or -side.tally.lineup > -rest
            assert (kind == "decline_need") == led and kind in ("decline_need", "decline_close", "decline_value")
            seen.add("decline_need" if led else "value")
    assert seen == {"decline_need", "value"}


def _stub_side(kind_flips: str, **more):
    """A CPU Side whose rescore passes only when `kind_flips` is the term taken away."""
    from services import replay_trade_reasons as reasons
    state, know = league()
    cpu, user = rs.team(state, CPU), rs.user_team(state)
    theirs = next(p for p in cpu.roster if know.by_id[p].position == "WR")
    mine = next(p for p in user.roster if know.by_id[p].position == "WR")
    failing = tv.Tally(100.0, 90.0, 0.0, 0.0, more.pop("lineup", 0.0), more.pop("score", -5.0))

    def rescore(**changed):
        flipped = {"attach": changed.get("attach") is False, "lineup": changed.get("gain_per_week") == 0.0,
                   "deep": "persona" in changed, "none": False}[kind_flips]
        return replace(failing, score=5.0 if flipped else more_rest)

    more_rest = more.pop("rest", -5.0)

    mind = replace(st.plain("balanced"), **more)
    side = reasons.Side(cpu, (theirs,), (mine,), (), cpu.roster, (mine,), (), 0.0, failing, True, mind, rescore)
    return know, side, theirs, mine


def test_each_decline_reason_is_the_term_whose_removal_flips_the_answer(monkeypatch):
    know, side, theirs, mine = _stub_side("deep", deep=frozenset({"WR"}))
    assert rt._decline(SETTINGS, know, side) == ("decline_need", None, "WR")          # only got a deep position
    know, side, theirs, mine = _stub_side("lineup", lineup=-20.0)
    assert rt._decline(SETTINGS, know, side)[0] == "decline_need"                     # lost a starter
    know, side, theirs, mine = _stub_side("deep")                                     # not deep there: no flip tried
    assert rt._decline(SETTINGS, know, side) == ("decline_close", theirs, None)       # 5 short of 90: close
    monkeypatch.setattr(st, "markup", lambda know, mind, pid: 0.1 if pid == theirs else 0.0)
    know, side, theirs, mine = _stub_side("attach")
    assert rt._decline(SETTINGS, know, side) == ("decline_attached", theirs, None)
    know, side, theirs, mine = _stub_side("lineup", lineup=-20.0)                     # high on him, but the
    assert rt._decline(SETTINGS, know, side)[0] == "decline_need"                     # mark-up alone doesn't flip it


@pytest.mark.parametrize("score, kind", [(-13.4, "decline_close"), (-13.6, "decline_value")])
def test_a_value_reply_says_close_up_to_fifteen_percent_short_and_a_lowball_beyond(score, kind):
    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("deep", score=score, rest=score)
    assert reasons.CLOSE_SHARE * side.tally.received == pytest.approx(13.5)
    assert rt._decline(SETTINGS, know, side) == (kind, theirs, None)


def test_a_lineup_loss_bigger_than_the_value_gap_left_is_why_and_the_sentence_leads_with_it():
    """Kamara for Josh Allen to a shark: he'd get more than he gives, but loses 78 of lineup value; without that
    loss he'd still be 5 short (his margin), so the loss is the cause, not the value."""
    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("none", lineup=-78.0, score=-83.4, rest=-5.4)
    other = rs.user_team(league()[0])

    assert reasons.lineup_led(side) and rt._decline(SETTINGS, know, side)[0] == "decline_need"
    sentence = reasons._value_reason(side, other, know, 1.03)
    assert sentence.startswith(f"{rt.LINEUP_REASON} (worth 78")                    # the real reason first
    small = replace(side, tally=replace(side.tally, lineup=-3.0))
    assert not reasons.lineup_led(small) and "weaken" not in reasons._value_reason(small, other, know, 1.03).split(".")[0]


def _rule_case(rule: str):
    """CPU 9 asked for its best skill player for the user's best, blocked by `rule`."""
    from tests.test_replay_trades import lock_free_agents as lock
    state, know = league()
    cpu, user = rs.team(state, CPU), rs.user_team(state)
    theirs = max((p for p in cpu.roster if know.by_id[p].position in SKILL), key=lambda p: chart(know, p))
    mine = max((p for p in user.roster if know.by_id[p].position in SKILL), key=lambda p: chart(know, p))
    give = (mine,)
    if rule == "traded":
        state = replace(state, traded={theirs: state.week})
    elif rule == "cap":
        for _ in range(rs.MAX_TRADES_PER_WEEK):
            state = rt.record_offer(state, CPU, 5, (), (), "accepted")
    elif rule == "ir":
        healthy = next(p for p in cpu.roster if p != theirs and know.by_id[p].position in SKILL)
        state = with_team(state, CPU, roster=tuple(p for p in cpu.roster if p != healthy), ir=(healthy,))
    elif rule == "lineup":
        qbs = tuple(p for p in user.roster if know.by_id[p].position == "QB")
        state, give = lock(state, know, "QB"), qbs
    return state, know, give, (theirs,)


@pytest.mark.parametrize("rule", ["traded", "cap", "ir", "lineup"])
def test_a_league_rule_that_blocks_the_deal_is_the_reply_before_any_persona_reason(rule, fan_of_rival):
    from services import replay_chat
    state, know, give, get = _rule_case(rule)
    hated = fans.club(know.by_id[give[0]].team)
    state = with_team(state, CPU, persona="fan", fan_of=fan_of_rival(hated))     # a rival player in the deal too

    verdict = rt.evaluate(state, SETTINGS, know, USER, CPU, give, get, explain=True)
    assert not verdict.accepted and verdict.decline == f"decline_rule_{rule}"
    after = rt.record_offer(state, USER, CPU, give, get, "declined")
    replied = replay_chat.decline_reply(after, know, 1, after.offers[-1].id, verdict)
    assert replied.offers[-1].reply


def test_every_declined_proposal_gets_a_reply_reason():
    state, know = league()
    user = rs.user_team(state)
    mine = [p for p in user.roster if know.by_id[p].position in SKILL][:4]
    declined = 0
    for cpu in (t for t in state.teams if not t.is_user):
        for theirs in [p for p in cpu.roster if know.by_id[p].position in SKILL][:4]:
            for give in mine:
                verdict = rt.evaluate(state, SETTINGS, know, USER, cpu.id, (give,), (theirs,), explain=True)
                if not verdict.accepted:
                    declined += 1
                    assert verdict.decline in rt.DECLINE_KINDS, (give, theirs, verdict.reasons)
    assert declined > 50


def test_the_reply_is_stored_on_the_declined_offer_and_kept_out_of_the_feed(fan_of_rival):
    from services import replay_chat
    state, know = league()
    to_team, give, get = FAIR
    fan = with_team(state, to_team, persona="fan", fan_of=fan_of_rival(know.by_id[give[0]].team))
    after, verdict = rt.propose(fan, SETTINGS, know, to_team, give, get)
    replied = replay_chat.decline_reply(after, know, 1, after.offers[-1].id, verdict)

    assert replied.offers[-1].reply == replied.chat[-1].text
    assert replied.chat[-1].kind == "decline_rival" and not replay_chat.chat_for(replied)
    assert replay_chat.decline_reply(replied, know, 1, replied.offers[-1].id, verdict) == replied     # once


# ---------------- the round trip ----------------

def _best_single(state, know, mine: int) -> int | None:
    cpu = rs.team(state, CPU)
    for theirs in sorted((p for p in cpu.roster if know.by_id[p].position in SKILL), key=lambda p: -chart(know, p)):
        if rt.evaluate(state, SETTINGS, know, USER, CPU, (mine,), (theirs,)).accepted:
            return theirs
    return None


def _setup(persona: str, mine: int):
    """CPU 9 in `persona` at its most generous: a fan of the user's player's team, a contender in a playoff spot,
    tilted after three losses, a stasher buying the user's player out with a return date, at half his chart."""
    changes = {}
    if persona == "stasher":
        base = league()[1].by_id[mine]
        changes = {mine: {"out": True, "availability": 0.5, "news": Report(1, 4, "Out; back in week 4."),
                          "healthy_chart": base.healthy_chart, "chart": 0.5 * base.healthy_chart}}
    state, know = league(changes=changes)
    state = with_team(state, CPU, persona=persona, fan_of=fans.club(know.by_id[mine].team) if persona == "fan" else None)
    if persona in ("contender", "tilted"):
        state = results(state, CPU, [persona == "contender"] * 3)
    return state, know


# The best round trip found per style (.scratch/trip2.py: 3 user players, first deals up to 2-for-2, buying back
# up to 2 players): every style ends at or below where the user started except the stasher (+1.2%: half the
# injury discount, by design); the fan -3.6%, the rest -14.6%. Asserted with 2 points to spare.
TRIP_CEILING = {persona: 0.02 for persona in rp.PERSONAS} | {"stasher": 0.032}


def _packages(ids: list[int]) -> list[tuple[int, ...]]:
    return [(p,) for p in ids] + list(itertools.combinations(ids[:4], 2))


def _verdict(state, know, give, get) -> rt.Verdict | None:
    """The CPU's verdict, or None for a deal that needs the user to name a drop (left out)."""
    try:
        return rt.evaluate(state, SETTINGS, know, USER, CPU, give, get)
    except ValueError:
        return None


@pytest.mark.parametrize("persona", rp.PERSONAS)
def test_no_round_trip_with_one_cpu_leaves_the_user_ahead_by_more_than_the_measured_ceiling(persona):
    """The user sends `give` (1 or 2 players) for `get` (1 or 2), then sends `get` back for the best 1 or 2 players
    the CPU takes for it: his chart value never ends more than TRIP_CEILING above where it started."""
    user, trips = rs.user_team(league()[0]), 0
    for mine in sorted((p for p in user.roster if league()[1].by_id[p].position in SKILL),
                       key=lambda p: -chart(league()[1], p))[:2]:
        state, know = _setup(persona, mine)
        partner = sorted((p for p in rs.user_team(state).roster if know.by_id[p].position in SKILL and p != mine),
                         key=lambda p: -chart(know, p))[:1]
        theirs = sorted((p for p in rs.team(state, CPU).roster if know.by_id[p].position in SKILL),
                        key=lambda p: -chart(know, p))[:5]
        for give in [(mine,), (mine, *partner)]:
            for get in _packages(theirs):
                verdict = _verdict(state, know, give, get)
                if verdict is None or not verdict.accepted:
                    continue
                swapped = replace(rt._apply(state, SETTINGS, know, USER, CPU, give, get, verdict), traded={})
                left = sorted((p for p in rs.team(swapped, CPU).roster if know.by_id[p].position in SKILL),
                              key=lambda p: -chart(know, p))[:5]
                backs = [b for b in _packages(left) if (found := _verdict(swapped, know, get, b)) and found.accepted]
                end = max((sum(chart(know, p) for p in b) for b in backs), default=sum(chart(know, p) for p in get))
                start = sum(chart(know, p) for p in give)
                assert end - start <= TRIP_CEILING[persona] * start + 0.5, (persona, give, get, backs)
                trips += 1
    assert trips >= 2


def test_a_stasher_pays_most_for_a_hurt_star_inside_the_guard_and_never_sells_him_back_cheaper():
    """Chart 300, healthy 800, back in a few weeks: the stasher gives well over what a balanced CPU gives, never
    past the market guard, and the user can't buy him back for less than he was paid: not the same week or the
    next (re-trade lock), nor later for anything worth less than he got."""
    state, know = league()
    user = rs.user_team(state)
    star_id = max((p for p in user.roster if know.by_id[p].position in SKILL), key=lambda p: chart(know, p))
    hurt = {star_id: {"out": True, "availability": 0.375, "chart": 300.0, "healthy_chart": 800.0,
                      "news": Report(1, 5, "Out; back in week 5.")}}
    state, know = league(changes=hurt)

    def best_for(persona):
        return _best_single(with_team(state, CPU, persona=persona), know, star_id)

    stash, plain = best_for("stasher"), best_for("balanced")
    paid = chart(know, stash)
    assert plain is None or paid > chart(know, plain)
    assert tv.MARKET_GUARD * paid <= 300.0                       # inside the guard: he gets back 80% of what he gives

    stasher = with_team(state, CPU, persona="stasher")
    sold = rt._apply(stasher, SETTINGS, know, USER, CPU, (star_id,), (stash,),
                     rt.evaluate(stasher, SETTINGS, know, USER, CPU, (star_id,), (stash,)))
    mine = [p for p in rs.user_team(sold).roster if know.by_id[p].position in SKILL]
    for week in (sold.week, sold.week + 1):
        locked = rt.evaluate(replace(sold, week=week), SETTINGS, replace(know, week=week), USER, CPU, (stash,), (star_id,))
        assert not locked.accepted and any("Traded in the last" in r for r in locked.reasons)
    later = replace(sold, traded={})
    cheaper = [p for p in mine if chart(know, p) < paid]
    assert not any(rt.evaluate(later, SETTINGS, know, USER, CPU, (p,), (star_id,)).accepted for p in cheaper)


# ---------------- no hindsight ----------------

@pytest.mark.parametrize("week", [3, 8])
def test_needs_prices_and_decline_reasons_never_see_the_future(week):
    from tests import replay_fakes as fakes
    from tests.test_replay_trades import chart_knowledge
    data = fakes.fake_season()
    state = with_team(replace(league()[0], week=week), CPU, persona="contender")
    state = results(state, CPU, [True] * (week - 1))
    know, shaken = chart_knowledge(week, data=data), chart_knowledge(week, data=fakes.future_changed(data, week))
    user, cpu = rs.user_team(state), rs.team(state, CPU)
    mine = [pid for pid in user.roster if know.by_id[pid].position in SKILL][:3]
    theirs = [pid for pid in cpu.roster if know.by_id[pid].position in SKILL][:3]

    assert st.position_needs(state, SETTINGS, know) == st.position_needs(state, SETTINGS, shaken)
    assert st.mind_for(state, SETTINGS, know, cpu, theirs[:1], mine[:1]) == st.mind_for(
        state, SETTINGS, shaken, cpu, theirs[:1], mine[:1])
    for give in mine:
        for get in theirs:
            assert rt.evaluate(state, SETTINGS, know, USER, CPU, [give], [get]) == rt.evaluate(
                state, SETTINGS, shaken, USER, CPU, [give], [get])


# ---------------- a CPU's own offer stands when the user accepts it ----------------

def _offers_built_like_the_game(persona: str, settings, week: int, monkeypatch) -> tuple[rs.State, object, list]:
    """CPU 9 in `persona` (every other CPU steady, or balanced when it is steady): its want-offer, a shop offer for
    each of its three best skill players, its counter to a declined proposal and, for a haggler, his counter to his
    declined opening offer, each recorded the way the game records it. Returns (state, know, offers)."""
    other = "balanced" if persona == "steady" else "steady"
    state, know = league(week=week, settings=settings)
    for team in state.teams:
        if not team.is_user:
            state = with_team(state, team.id, persona=persona if team.id == CPU else other)
    monkeypatch.setattr(rp, "offer_rate", lambda style, losses=0: 1.0 if style == persona else 0.0)
    monkeypatch.setattr(replay_counter.replay_personas, "counter_rate", lambda style: 1.0)
    built = []
    wanted = ai._user_offer(state, settings, know, rs.rng(week, "offer", week))
    built += [o for o in wanted.offers if o.status == "pending" and o.from_team == CPU]
    if persona == "haggler" and built:
        declined = rt.respond(wanted, settings, know, built[0].id, accept=False)
        hagg = replay_counter.haggle_counter(declined, settings, know, next(o for o in declined.offers if o.id == built[0].id))
        built += [o for o in hagg.offers if o.kind == "haggle"]
    best = sorted((p for p in rs.team(state, CPU).roster if know.by_id[p].position in SKILL), key=lambda p: -chart(know, p))
    monkeypatch.setattr(rp, "offer_rate", lambda style, losses=0: 0.0)
    for pid in best[:3]:
        shopped = replace(state, shops=(rs.Shop(CPU, pid, week, 0.1, opened=week),))
        built += [o for o in ai._user_offer(shopped, settings, know, rs.rng(week, "offer", week)).offers if o.kind == "shop"]
    user = rs.user_team(state)
    for theirs in best[:4]:                       # a little short of fair for one of his best: he may counter
        near = [p for p in user.roster if know.by_id[p].position in SKILL and chart(know, p) < 0.97 * chart(know, theirs)]
        if not near:
            continue
        after, verdict = rt.propose(state, settings, know, CPU, (max(near, key=lambda p: chart(know, p)),), (theirs,))
        if verdict.accepted:
            continue
        countered = replay_counter.counter_offer(after, settings, know, after.offers[-1], week)
        built += [o for o in countered.offers if o.kind == "counter"]
        if len(countered.offers) > len(after.offers):
            break
    return state, know, built


@pytest.mark.parametrize("difficulty", ["normal", "hard"])
@pytest.mark.parametrize("persona", rp.PERSONAS)
def test_every_kind_of_cpu_offer_stands_when_accepted_and_its_preview_says_so(persona, difficulty, monkeypatch):
    """A haggler's shop offer was built at the plain bar but re-checked at his lowball edge on accept, so it could
    expire; his counter's preview judged it at the lowball edge too. The accept check never is stricter now."""
    from tests import replay_fakes as fakes
    settings = fakes.fake_settings(difficulty=difficulty)
    kinds = Counter()
    for week in (1, 3, 5):
        state, know, built = _offers_built_like_the_game(persona, settings, week, monkeypatch)
        for offer in built:
            owned = replace(state, offers=(*state.offers, offer), next_id=offer.id + 1)
            if offer.kind == "shop":                    # answered the week it is made, while his shop is open
                shopped = next(pid for pid in offer.give if rs.team(state, CPU).roster.count(pid))
                owned = replace(owned, shops=(rs.Shop(CPU, shopped, week, 0.1, opened=week),))
            if offer.kind == "haggle":                  # its opening offer must be in the state it answers
                owned = replace(owned, offers=(*state.offers, replace(offer, id=offer.counter_to, kind="want",
                                                                      status="declined", counter_to=None), offer))
            assert rt.accept_verdict(owned, settings, know, offer).accepted, (persona, difficulty, week, offer)
            assert rt.respond(owned, settings, know, offer.id, accept=True).offers[-1].status == "accepted"
            kinds[offer.kind] += 1
    assert kinds["shop"] and kinds["counter"], kinds
    if persona == "haggler":
        assert kinds["haggle"], kinds


def test_the_trade_screen_shows_a_hagglers_counter_as_accepted_and_accepting_it_works():
    """Its preview used to judge it at his opening lowball edge, so Accept stayed disabled."""
    from services import replay_game as rg, replay_views as views, replay_views_league as league_views
    from tests.test_replay_views import DATA, SETTINGS as VIEW_SETTINGS, SEED, at
    def countered(haggler: int):
        """A haggler's want-offer to the user, declined: (state, his counter) if he makes one at his normal edge."""
        state = at(3)
        state = rs.with_team(state, replace(rs.team(state, haggler), persona="haggler"))
        know = rg.knowledge(state, VIEW_SETTINGS, DATA, seed=SEED)
        deal = ai._best_deal(state, VIEW_SETTINGS, know, rs.user_team(state), rs.team(state, haggler), want=True)
        if deal is None:
            return None
        state = rt.record_offer(state, haggler, rs.user_team(state).id, deal[1], deal[0], "pending", kind="want")
        declined = rg.respond_offer(state, VIEW_SETTINGS, DATA, state.offers[-1].id, False, seed=SEED)
        counter = next((o for o in declined.offers if o.kind == "haggle"), None)
        return (declined, counter) if counter is not None else None

    cpus = [team.id for team in at(3).teams if not team.is_user]
    declined, counter = next(found for haggler in cpus if (found := countered(haggler)))   # whichever CPU counters

    shown = league_views.trades(views.Game(1, "t", VIEW_SETTINGS, declined, DATA, None, SEED))
    row = next(o for o in shown["offers"] if o["id"] == counter.id)
    assert row["verdict"]["accepted"] is True
    done = rg.respond_offer(declined, VIEW_SETTINGS, DATA, counter.id, True, seed=SEED)
    assert next(o for o in done.offers if o.id == counter.id).status == "accepted"


def test_only_a_users_proposal_works_out_why_a_cpu_said_no():
    """The CPU trade search evaluates hundreds of deals it never explains."""
    state, know = league()
    cpu, user = rs.team(state, CPU), rs.user_team(state)
    best = max(cpu.roster, key=lambda pid: chart(know, pid))
    worst = min((pid for pid in user.roster if know.by_id[pid].position in SKILL), key=lambda pid: chart(know, pid))

    assert rt.evaluate(state, SETTINGS, know, USER, CPU, [worst], [best]).decline is None
    assert rt.propose(state, SETTINGS, know, CPU, [worst], [best])[1].decline == "decline_value"


def test_without_the_mark_up_a_deal_is_priced_as_if_he_were_not_high_on_anyone():
    """attach=False takes the mark-up out everywhere: what he sends, the depth threshold, his own cuts and the
    lineup cap; so it prices the deal exactly as for the same players with no feeling."""
    loved = values(p1=star(500.0, form_chart=0.3 * 500.0), p2=star(450.0), p3=star(300.0, form_chart=0.3 * 300.0))
    plain = values(p1=star(500.0), p2=star(450.0), p3=star(300.0))

    def score(know, attach=True):
        return tv.tally(know, "balanced", [1], [2], [3], 5.0, 1.0, True, attach=attach)

    assert score(loved).score < score(plain).score
    assert score(loved, attach=False) == score(plain)


def test_a_fans_lineup_cover_skips_his_rivals_free_agents_unless_nobody_else_can_play(fan_of_rival):
    from services import replay_trade_rosters as rosters
    state, know = league()
    team = rs.team(state, CPU)
    roster = tuple(p for p in team.roster if know.by_id[p].position != "QB")
    pool = rt.free_agents(state, know)
    first = rosters.cover(know, SETTINGS, roster, pool)[0]
    fan = replace(team, persona="fan", fan_of=fan_of_rival(know.by_id[first].team))
    hated = fans.club(know.by_id[first].team)

    second = rosters.cover(know, SETTINGS, roster, pool, team=fan)[0]
    only_rivals = [p for p in pool if know.by_id[p].position != "QB" or fans.club(know.by_id[p].team) == hated]
    forced = rosters.cover(know, SETTINGS, roster, only_rivals, team=fan)[0]

    assert know.by_id[first].position == "QB" and fans.club(know.by_id[second].team) != hated
    assert fans.club(know.by_id[forced].team) == hated


# ---------------- edge cases ----------------

def test_the_need_bonus_with_nothing_sent_is_the_plain_rate():
    know = values(p1=star(400.0, position="RB"))
    mind = replace(st.plain("balanced"), needs=frozenset({"RB"}), deep=frozenset({"WR"}), filling=frozenset({1}))
    assert st.need_bonus(know, mind, (), {1: 400.0}, {}) == pytest.approx(st.NEED_BONUS * 400)


def _games(team_id: int, games: list[tuple[str, bool]]) -> list[rs.WeekResult]:
    """One result per entry, (outcome "W" | "L" | "T" | "bye", playoff week?), for team_id against team 2."""
    played = []
    for week, (outcome, playoff) in enumerate(games, start=1):
        if outcome == "bye":
            played.append(rs.WeekResult(week, ((2, 3),), {2: 100.0, 3: 90.0}, {}, {}, playoff))
            continue
        mine = {"W": 120.0, "L": 80.0, "T": 100.0}[outcome]
        played.append(rs.WeekResult(week, ((team_id, 2),), {team_id: mine, 2: 100.0}, {}, {}, playoff))
    return played


@pytest.mark.parametrize("games, streak", [
    ([("W", False), ("L", False), ("bye", False), ("L", False), ("L", True)], -3),    # a bye is skipped; playoffs count
    ([("L", False), ("L", False), ("T", False), ("L", False)], -1),                     # a tie ends a run
    ([("L", False), ("W", False), ("W", False)], 2),
    ([], 0),
])
def test_a_streak_skips_byes_counts_playoff_games_and_ends_at_a_tie(games, streak):
    """What drives the tilted style: losses in a row."""
    state = replace(league()[0], results=tuple(_games(CPU, games)))

    assert rs.streak(state, CPU) == streak and rs.losses_in_a_row(state, CPU) == max(0, -streak)


def test_a_haggler_does_not_counter_a_stale_offer_a_counter_or_one_for_a_player_who_left():
    state, know = _haggler_league()
    opening = state.offers[-1]
    declined = rt.respond(state, SETTINGS, know, opening.id, accept=False)
    offer = next(o for o in declined.offers if o.id == opening.id)
    user = rs.user_team(declined)
    gone = rs.with_team(declined, replace(user, roster=tuple(p for p in user.roster if p not in offer.get)))

    assert replay_counter.haggle_counter(declined, SETTINGS, know, offer) is not declined          # the normal case
    assert replay_counter.haggle_counter(replace(declined, week=declined.week + 1), SETTINGS, know, offer).offers == \
        declined.offers                                                                           # made last week
    countered = replace(offer, counter_to=99)
    assert replay_counter.haggle_counter(declined, SETTINGS, know, countered) is declined          # a counter itself
    assert replay_counter.haggle_counter(gone, SETTINGS, know, offer) is gone                     # his player left


def test_a_fan_adds_his_rivals_quarterback_only_when_no_other_can_fill_the_slot(fan_of_rival):
    from services import replay_waiver_ai as wai
    state, know = league()
    team = rs.team(state, CPU)
    without = tuple(p for p in team.roster if know.by_id[p].position != "QB")
    state = with_team(state, CPU, roster=without)
    free_qbs = [v for v in know.values if v.position == "QB" and v.player_id not in rs.rostered(state)]
    hated = fans.club(max(free_qbs, key=lambda v: v.chart).team)
    others = tuple(v.player_id for v in free_qbs if fans.club(v.team) != hated)
    state = with_team(replace(state, phase="open", locked=others), CPU, roster=without, persona="fan",
                      fan_of=fan_of_rival(hated))

    after = wai.cpu_free_agency(state, SETTINGS, know, 0)
    qbs = [p for p in rs.team(after, CPU).roster if know.by_id[p].position == "QB"]
    assert qbs and all(fans.club(know.by_id[p].team) == hated for p in qbs)


def test_a_fan_drafts_his_rivals_player_only_when_nobody_else_fits(fan_of_rival):
    from services import replay_draft as rd
    from tests import replay_fakes as fakes
    data = fakes.fake_season()
    known = data.as_of(0)
    state = rd.new_game(SETTINGS, 1)
    qbs = [p for p in known.players.values() if p.position == "QB"]          # with an ADP or not
    hated = fans.club(known.team_at(next(p for p in qbs if p.adp is not None).player_id, 0))
    fan = replace(rs.team(state, CPU), persona="fan", fan_of=fan_of_rival(hated))
    state = rs.with_team(state, fan)
    rivals = [p.player_id for p in qbs if fans.club(known.team_at(p.player_id, 0)) == hated]

    def taken_but(keep: list[int]) -> rs.State:
        stash = tuple(p.player_id for p in qbs if p.player_id not in keep)
        return rs.with_team(state, replace(rs.team(state, 2), roster=stash))

    one_other = next(p.player_id for p in qbs if p.player_id not in rivals)
    picked, _ = rd._candidates(taken_but(rivals + [one_other]), known, ["QB"], 1, 1, fan)
    forced, _ = rd._candidates(taken_but(rivals), known, ["QB"], 1, 1, fan)
    assert [p.player_id for p in picked] == [one_other]
    assert forced and all(p.player_id in rivals for p in forced)


@pytest.mark.parametrize("floor_decides", [True, False])
def test_the_out_player_floor_is_named_only_when_it_changed_the_answer(floor_decides):
    """Oracle 2023: every declined deal with an out player said "won't let X go for less than 50%", even when
    the floor was not what blocked it."""
    from types import MappingProxyType

    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("none")
    know = replace(know, by_id=MappingProxyType({**know.by_id, theirs: replace(know.by_id[theirs], out=True)}))

    def rescore(**changed):
        return replace(side.tally, score=5.0 if floor_decides and changed.get("floor") is False else -5.0)

    sentence = reasons._value_reason(replace(side, rescore=rescore), rs.user_team(league()[0]), know, 1.03)

    assert ("won't let" in sentence) == floor_decides


def test_a_deal_the_chart_calls_fair_is_never_declined_as_nowhere_near():
    know, side, theirs, mine = _stub_side("none", score=-500.0, rest=-500.0)

    assert rt._decline(SETTINGS, know, side)[0] == "decline_value"
    assert rt._decline(SETTINGS, know, side, fair=True)[0] == "decline_close"


def test_deep_at_a_position_is_said_only_when_he_holds_more_there_than_he_starts():
    """Tester: "I'm deep at TE" when George Kittle was their only tight end."""
    know, side, theirs, mine = _stub_side("deep", deep=frozenset({"WR"}))
    starting = own_slots("WR", SETTINGS.starters)
    receivers = [pid for pid in side.team.roster if know.by_id[pid].position == "WR"]
    thin = replace(side, team=replace(side.team, roster=tuple(
        pid for pid in side.team.roster if pid not in receivers[starting:])))

    assert rt._decline(SETTINGS, know, side)[0] == "decline_need"
    assert rt._decline(SETTINGS, know, thin)[0] != "decline_need"


def test_a_value_decline_names_its_own_cuts_and_the_players_it_is_high_on(monkeypatch):
    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("none")
    own = next(pid for pid in side.team.roster if pid != theirs)
    monkeypatch.setattr(st, "markup", lambda know, mind, pid: 0.1 if pid == theirs else 0.0)
    cutting = replace(side, drops=(own,), tally=replace(side.tally, received=-13.0, cut=60.0))

    sentence = reasons._value_reason(cutting, rs.user_team(league()[0]), know, 1.03)

    assert f"They would have to cut {know.by_id[own].name} to make room, worth 60 to them." in sentence
    assert f"They are high on {know.by_id[theirs].name}: they count him" in sentence
    assert "get 47 back" in sentence and "-" not in sentence                 # never a negative "get back"


def _adds_up(sentence: str) -> tuple[int, int]:
    """(gives + lineup + cuts + share on top - credit - gets, the shortfall the sentence says it leaves by its count)."""
    import re
    gives = int(re.search(r"would give (\d+)", sentence).group(1))
    gets = int(re.search(r"and get (\d+) back", sentence).group(1))
    on_top = sum(int(n) for n in re.findall(r"\((\d+)\)", sentence))
    credit = sum(int(n) for n in re.findall(r"so (\d+) comes off", sentence))
    cuts = sum(int(n) for n in re.findall(r"worth (\d+) to them", sentence))
    left = re.search(r"leaves them (\d+) short", sentence) or re.search(r"need about (\d+) more", sentence)
    return gives + on_top + cuts - credit - gets, int(left.group(1))


def test_an_expired_own_offer_still_adds_up_with_its_edge_as_a_credit():
    """Reviewer: below a bar of 1 the share on top was negative, never printed, and the parts overshot N."""
    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("none")
    own = replace(side, tally=tv.Tally(400.0, 300.0, 0.0, 0.0, 0.0, -60.0, 0.0, 0.0, -40.0))   # gives 400, gets 300

    sentence = reasons._value_reason(own, rs.user_team(league()[0]), know, 0.9)

    total, left = _adds_up(sentence)
    assert "comes off what they need" in sentence and abs(total - left) <= 2 and left == 60


def test_a_market_guard_shortfall_names_both_numbers():
    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("none")
    guarded = replace(side, market_ok=False, tally=tv.Tally(100.0, 98.0, 0.0, 0.0, 0.0, -5.0, 0.0, 0.0, 3.0))

    sentence = reasons._value_reason(guarded, rs.user_team(league()[0]), know, 1.03)

    total, left = _adds_up(sentence)
    assert abs(total - left) <= 2 and left == 5
    assert "won't take back less than 80%" in sentence and "They need about" in sentence


def test_a_value_decline_names_the_chart_numbers_when_its_own_count_differs():
    """Testers: a pick showing 107 was counted as 142 in the reply (35 for the roster spot), a player 340 as 381.
    The sentence gives the chart's numbers beside the CPU's and what makes the difference, and still adds up."""
    from services import replay_trade_reasons as reasons
    know, side, theirs, mine = _stub_side("none")
    sent, got = know.by_id[theirs].chart, know.by_id[mine].chart
    spot = replace(side, kept=(), tally=tv.Tally(sent, 0.0, 0.0, tv.SPOT_VALUE, 0.0, -(sent - tv.SPOT_VALUE - 107.0),
                                                  0.0, 0.0, 0.0), picks_in=(107.0,))
    spot = replace(spot, tally=replace(spot.tally, received=107.0))

    sentence = reasons._value_reason(spot, rs.user_team(league()[0]), know, 1.0)

    assert f"On the trade chart: {sent:.0f} given, 107 received" in sentence
    assert f"{tv.SPOT_VALUE:.0f} for the roster spot it frees" in sentence
    assert f"get {107 + tv.SPOT_VALUE:.0f} back by their count" in sentence
    total, left = _adds_up(sentence)
    assert abs(total - left) <= 2
    plain = reasons._value_reason(replace(side, tally=tv.Tally(sent, got, 0.0, 0.0, 0.0, -5.0)),
                                  rs.user_team(league()[0]), know, 1.0)
    assert "On the trade chart" not in plain                    # the same numbers as the rows: nothing to explain
