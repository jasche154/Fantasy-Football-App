"""Replay League taxi squad (services/replay_taxi.py): eligibility, placing, activating, the block, trades,
the CPU rules, old saves, views and routes, on the fake league as a dynasty league with two taxi spots."""
import json
from collections.abc import Iterator
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api import replay_routes
from config import get_settings
from database.db import get_session
from database.models import Base
from services import (
    replay_game as rg, replay_ir, replay_season, replay_state as rs, replay_taxi as taxi, replay_trade_rosters,
    replay_trades, replay_values as rv, replay_views as views, replay_views_league as league_views,
    replay_waivers as waivers,
)
from services.replay_state import State
from tests import replay_fakes as fakes

SETTINGS = fakes.fake_settings(mode="dynasty", taxi=2)
WEEK, SEED = 3, 7
BASE = fakes.drafted_state(SETTINGS)
USER = rs.user_team(BASE)
CPU = next(t for t in BASE.teams if not t.is_user)


def _bench(team: rs.Team) -> list[int]:
    """The team's bench by chart, lowest first (the best lineup at week WEEK starts the others)."""
    know = fakes.fake_knowledge(WEEK, SETTINGS)
    starting = {pid for ids in rv.best_lineup(know, team.roster, SETTINGS).values() for pid in ids}
    return sorted((pid for pid in team.roster if pid not in starting), key=lambda pid: know.by_id[pid].chart)


ROOKIE, SOPH, VET = _bench(USER)[:3]                       # the user's: a rookie, a second-year player, a veteran
CPU_ROOKIES = tuple(_bench(CPU)[:2])                       # the CPU's lowest bench players are rookies
EXPERIENCE = {ROOKIE: 0, SOPH: 1, VET: 2, **dict.fromkeys(CPU_ROOKIES, 0)}
DATA = replace(fakes.fake_season(), experience=EXPERIENCE)


def league(phase: str = "open", week: int = WEEK) -> State:
    return replace(BASE, phase=phase, week=week)


def know(week: int = WEEK, data=None):
    return fakes.fake_knowledge(week, SETTINGS, data or DATA)


def name(player_id: int) -> str:
    return know().by_id[player_id].name


def with_taxi(state: State, team_id: int, *player_ids: int) -> State:
    """The team with these players moved straight from its roster to its taxi squad (no checks)."""
    team = rs.team(state, team_id)
    return rs.with_team(state, replace(team, roster=tuple(p for p in team.roster if p not in player_ids),
                                       taxi=(*team.taxi, *player_ids)))


def check_invariants(state: State, settings: rs.Settings = SETTINGS) -> None:
    held = [pid for t in state.teams for pid in rs.held(t)]
    assert len(held) == len(set(held))
    assert all(len(t.taxi) <= settings.taxi and not set(t.taxi) & {*t.roster, *t.ir} for t in state.teams)


# ---------------- eligibility ----------------

def test_rookies_and_second_year_players_are_eligible_and_nobody_else():
    k = know()
    assert [taxi.eligible(k, pid) for pid in (ROOKIE, SOPH, VET)] == [True, True, False]
    assert not taxi.eligible(k, next(p for p in USER.roster if p not in EXPERIENCE))   # unlisted: a veteran
    assert not taxi.eligible(know(WEEK, replace(DATA, experience={})), ROOKIE)          # a season without the facts
    assert not taxi.eligible(k, 999_999)


def test_eligibility_is_a_preseason_fact_the_draft_already_knows():
    assert taxi.eligible(know(0), ROOKIE) and know(0).experience == know(12).experience


# ---------------- place ----------------

def test_place_moves_him_from_the_roster_to_the_taxi_squad():
    state = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE)
    team = rs.team(state, USER.id)

    assert ROOKIE in team.taxi and ROOKIE not in team.roster and ROOKIE in rs.held(team)
    assert ROOKIE in rs.rostered(state) and ROOKIE not in rs.counted(team)
    assert len(team.roster) == SETTINGS.roster_size - 1
    assert (state.events[-1].kind, state.events[-1].text) == ("taxi", f"You moved {name(ROOKIE)} to the taxi squad")
    check_invariants(state)


@pytest.mark.parametrize("phase", ["draft", "complete"])
def test_taxi_moves_only_happen_during_the_season(phase):
    with pytest.raises(ValueError, match="^Players can only be moved to or from the taxi squad during the season.$"):
        taxi.place(league(phase), SETTINGS, know(), USER.id, ROOKIE)


def test_the_waiver_phase_and_a_cutdown_allow_taxi_moves():
    for phase in ("waivers", "cutdown"):
        assert ROOKIE in rs.team(taxi.place(league(phase), SETTINGS, know(), USER.id, ROOKIE), USER.id).taxi


def test_place_refusals():
    state, k = league(), know()
    placed = taxi.place(state, SETTINGS, k, USER.id, ROOKIE)
    stranger = CPU.roster[0]
    cases = [
        (lambda: taxi.place(state, SETTINGS, k, USER.id, VET),
         f"{name(VET)} can't go on the taxi squad: only a rookie or a second-year player can."),
        (lambda: taxi.place(state, SETTINGS, k, USER.id, stranger), f"{name(stranger)} is not on You's roster."),
        (lambda: taxi.place(placed, SETTINGS, k, USER.id, ROOKIE), f"{name(ROOKIE)} is already on the taxi squad."),
        (lambda: taxi.place(state, SETTINGS, k, USER.id, 999_999), "That player is not in this season's player pool."),
        (lambda: taxi.place(placed, replace(SETTINGS, taxi=1), k, USER.id, SOPH),
         f"You's taxi squad is full (1): swap {name(SOPH)} with a taxi player, or activate or drop one first."),
        (lambda: taxi.place(state, fakes.fake_settings(), k, USER.id, ROOKIE), "This league has no taxi squad."),
    ]
    for call, sentence in cases:
        with pytest.raises(ValueError) as caught:
            call()
        assert str(caught.value) == sentence


# ---------------- swap ----------------

def full_taxi(phase: str = "open") -> State:
    """The user's one taxi spot holds ROOKIE and the active roster is full."""
    state = with_taxi(league(phase), USER.id, ROOKIE)
    team = rs.team(state, USER.id)
    extra = next(v.player_id for v in know().values if v.player_id not in rs.rostered(state))
    return rs.with_team(state, replace(team, roster=(*team.roster, extra)))


def test_a_swap_trades_places_in_one_move_and_drops_nobody():
    state = full_taxi()
    swapped = taxi.place(state, replace(SETTINGS, taxi=1), know(), USER.id, SOPH, swap=ROOKIE)
    team, before = rs.team(swapped, USER.id), rs.team(state, USER.id)

    assert team.taxi == (SOPH,) and ROOKIE in team.roster and SOPH not in team.roster
    assert len(team.roster) == len(before.roster) == SETTINGS.roster_size and swapped.locked == state.locked
    assert len(swapped.events) == len(state.events) + 1
    assert (swapped.events[-1].kind, swapped.events[-1].text, swapped.events[-1].player_ids) == (
        "taxi", f"You moved {name(SOPH)} to the taxi squad and activated {name(ROOKIE)}", (SOPH, ROOKIE))
    check_invariants(swapped, replace(SETTINGS, taxi=1))


def test_swap_refusals_and_a_squad_with_room_still_takes_a_plain_place():
    state, k, one = full_taxi(), know(), replace(SETTINGS, taxi=1)
    with pytest.raises(ValueError, match=f"^{name(VET)} can't go on the taxi squad: only a rookie"):
        taxi.place(state, one, k, USER.id, VET, swap=ROOKIE)
    with pytest.raises(ValueError, match=f"^{name(SOPH)} can't swap with {name(VET)}: he isn't on You's taxi squad.$"):
        taxi.place(state, one, k, USER.id, SOPH, swap=VET)
    roomy = taxi.place(state, SETTINGS, k, USER.id, SOPH)                    # two spots: no swap needed
    assert rs.team(roomy, USER.id).taxi == (ROOKIE, SOPH)


def test_a_swap_works_in_the_cutdown():
    swapped = taxi.place(full_taxi("cutdown"), replace(SETTINGS, taxi=1), know(), USER.id, SOPH, swap=ROOKIE)
    assert rs.team(swapped, USER.id).taxi == (SOPH,)


# ---------------- activate ----------------

def test_activate_with_room_brings_him_back():
    placed = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE)
    back = taxi.activate(placed, SETTINGS, know(), USER.id, ROOKIE)
    team = rs.team(back, USER.id)

    assert ROOKIE in team.roster and team.taxi == () and len(team.roster) == SETTINGS.roster_size
    assert back.events[-1].text == f"You activated {name(ROOKIE)} from the taxi squad"
    check_invariants(back)


def test_a_full_roster_needs_a_drop_and_the_move_is_one_event():
    full = with_taxi(league(), USER.id, ROOKIE)
    team = rs.team(full, USER.id)
    extra = next(v.player_id for v in know().values if v.player_id not in rs.rostered(full))
    full = rs.with_team(full, replace(team, roster=(*team.roster, extra)))
    with pytest.raises(ValueError, match=r"^The roster is full \(15 players\): pick a player to drop"):
        taxi.activate(full, SETTINGS, know(), USER.id, ROOKIE)

    dropped = taxi.activate(full, SETTINGS, know(), USER.id, ROOKIE, drop=VET)
    assert ROOKIE in rs.team(dropped, USER.id).roster and VET in dropped.locked
    assert [e.kind for e in dropped.events] == ["taxi"]
    assert dropped.events[-1].player_ids == (ROOKIE, VET)
    check_invariants(dropped)


def test_activate_refusals():
    placed = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE)
    with pytest.raises(ValueError, match=f"^{name(SOPH)} is not on You's taxi squad.$"):
        taxi.activate(placed, SETTINGS, know(), USER.id, SOPH)
    with pytest.raises(ValueError, match="isn't on the active roster"):
        taxi.activate(placed, SETTINGS, know(), USER.id, ROOKIE, drop=CPU.roster[0])


# ---------------- the block ----------------

def stale_league() -> State:
    """A new season made the user's taxi veteran a third-year player (put there before it turned)."""
    return with_taxi(league(), USER.id, VET)


def test_a_team_with_an_ineligible_taxi_player_is_blocked_like_ir():
    state, k = stale_league(), know()
    sentence = (f"Activate {name(VET)} from the taxi squad to add, claim or trade: he is no longer a rookie or "
                "second-year player (or drop him).")

    assert taxi.ineligible(state, k, USER.id) == (VET,)
    assert taxi.blocked_reason(state, k, USER.id) == replay_ir.blocked_reason(state, k, USER.id) == sentence
    with pytest.raises(ValueError, match="^Activate"):
        taxi.require_unblocked(state, k, USER.id)
    free = next(v.player_id for v in k.values if v.player_id not in rs.rostered(state) and not v.out)
    with pytest.raises(ValueError, match="^Activate"):
        waivers.add_drop(state, SETTINGS, k, USER.id, free)
    with pytest.raises(ValueError, match="^Activate"):
        replay_trades.propose(state, SETTINGS, k, CPU.id, (SOPH,), (CPU.roster[-1],))
    assert taxi.blocked_reason(taxi.place(league(), SETTINGS, k, USER.id, ROOKIE), k, USER.id) is None


def test_a_blocked_cpu_and_two_stale_players_read_as_sentences():
    k = know()
    cpu = with_taxi(league(), CPU.id, CPU.roster[0])
    assert taxi.blocked_reason(cpu, k, CPU.id) == (
        f"{CPU.name} can't add, claim or trade for players while {name(CPU.roster[0])} is on the taxi squad past his "
        "second season: activate or drop him first.")
    two = with_taxi(league(), USER.id, VET, USER.roster[0])
    assert taxi.blocked_reason(two, k, USER.id).endswith("they are no longer rookies or second-year players (or drop them).")


def test_a_cpu_blocked_by_both_declines_with_the_ir_reason_and_by_taxi_alone_with_the_taxi_one():
    k = know()
    stale = with_taxi(league(), CPU.id, CPU.roster[0])
    cpu = rs.team(stale, CPU.id)
    healthy = next(pid for pid in cpu.roster if not replay_ir.eligible(k, pid))
    both = rs.with_team(stale, replace(cpu, roster=tuple(p for p in cpu.roster if p != healthy), ir=(healthy,)))

    def kind(state: State) -> str:
        give, get = (SOPH,), (rs.team(state, CPU.id).roster[-1],)
        return replay_trades.evaluate(state, SETTINGS, k, USER.id, CPU.id, give, get, explain=True).decline

    assert (kind(both), kind(stale)) == ("decline_rule_ir", "decline_rule_taxi")


def test_activating_or_dropping_him_ends_the_block():
    state, k = stale_league(), know()
    activated = taxi.activate(state, SETTINGS, k, USER.id, VET)
    dropped = rs.release(state, SETTINGS, USER.id, VET, name(VET))

    assert taxi.blocked_reason(activated, k, USER.id) is None and VET in rs.team(activated, USER.id).roster
    assert taxi.blocked_reason(dropped, k, USER.id) is None and VET in dropped.locked
    assert VET not in rs.held(rs.team(dropped, USER.id))


# ---------------- roster size and lineups ----------------

def test_a_taxi_player_frees_a_roster_spot_and_never_starts():
    state, k = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE), know()
    free = next(v.player_id for v in k.values if v.player_id not in rs.rostered(state) and not v.out
                and v.position == "WR")
    added = waivers.add_drop(state, SETTINGS, k, USER.id, free)            # no drop needed
    team = rs.team(added, USER.id)

    assert len(team.roster) == SETTINGS.roster_size and ROOKIE in team.taxi
    starters = replay_season.starters_for(added, SETTINGS, k, USER.id)
    assert ROOKIE not in {pid for ids in starters.values() for pid in ids}
    with pytest.raises(ValueError, match=f"^{name(ROOKIE)} is on the taxi squad: activate him before starting him.$"):
        replay_season.set_lineup(added, SETTINGS, k, {"FLEX": [ROOKIE]})


# ---------------- trades ----------------

def test_a_traded_taxi_player_lands_on_an_open_taxi_spot_else_the_roster():
    user = replace(USER, roster=tuple(p for p in USER.roster if p != ROOKIE), taxi=(ROOKIE,))
    got = CPU.roster[-1]
    assert replay_trade_rosters.taxi_landing(CPU, user, (got,), (ROOKIE,), 2) == (ROOKIE,)
    assert ROOKIE not in replay_trade_rosters.landing(CPU, user, (got,), (ROOKIE,), taxi_slots=2)[0]
    full = replace(CPU, taxi=(1, 2))
    assert replay_trade_rosters.taxi_landing(full, user, (got,), (ROOKIE,), 2) == (1, 2)
    assert ROOKIE in replay_trade_rosters.landing(full, user, (got,), (ROOKIE,), taxi_slots=2)[0]
    assert replay_trade_rosters.taxi_landing(user, CPU, (ROOKIE,), (got,), 2) == ()   # a roster player: the roster
    assert replay_trade_rosters.landing(CPU, user, (got,), (ROOKIE,)) == (
        (*(p for p in CPU.roster if p != got), ROOKIE), ())                          # no taxi squad: as before


def test_a_trade_moves_a_taxi_player_onto_the_partners_taxi_squad():
    state, k = with_taxi(league(), USER.id, ROOKIE), know()
    get = (CPU.roster[-1],)
    verdict = replay_trades.evaluate(state, SETTINGS, k, USER.id, CPU.id, (ROOKIE,), get)
    done = replay_trades._apply(state, SETTINGS, k, USER.id, CPU.id, (ROOKIE,), get, verdict)
    user, cpu = rs.team(done, USER.id), rs.team(done, CPU.id)

    assert ROOKIE in cpu.taxi and ROOKIE not in rs.held(user) and user.taxi == ()
    assert get[0] in user.roster and verdict.their_drops == ()
    check_invariants(done)


# ---------------- the CPUs ----------------

def test_a_full_cpu_stashes_its_least_valuable_eligible_bench_player():
    state, k = league(), know()
    after = taxi.cpu_taxi(state, SETTINGS, k)
    cpu = rs.team(after, CPU.id)

    assert cpu.taxi == (CPU_ROOKIES[0],) and len(cpu.roster) == SETTINGS.roster_size - 1
    assert rs.team(after, USER.id) == rs.team(state, USER.id)                    # never the user's team
    assert taxi.cpu_taxi(after, SETTINGS, k) == after                            # a second call changes nothing
    assert taxi.cpu_taxi(state, replace(SETTINGS, taxi=0, mode="redraft"), k) is state
    check_invariants(after)


def test_a_full_cpu_taxi_squad_swaps_a_better_player_up_and_settles():
    star = max(CPU.roster, key=lambda pid: know().by_id[pid].chart)
    data = replace(DATA, experience={**EXPERIENCE, star: 1})
    k, one = know(WEEK, data), replace(SETTINGS, taxi=1)
    state = with_taxi(league(), CPU.id, star)
    after = taxi.cpu_taxi(state, one, k)
    cpu = rs.team(after, CPU.id)

    assert cpu.taxi == (CPU_ROOKIES[0],) and star in cpu.roster          # the least valuable bench rookie went down
    assert len(cpu.roster) == len(rs.team(state, CPU.id).roster) and after.locked == state.locked
    assert taxi.cpu_taxi(after, one, k) == after                         # a second call changes nothing
    check_invariants(after, one)


def test_start_week_fills_the_spot_the_taxi_squad_freed():
    week = rg.start_week(league(), SETTINGS, DATA, SEED)
    cpu = rs.team(week, CPU.id)
    assert CPU_ROOKIES[0] in cpu.taxi and len(cpu.roster) == SETTINGS.roster_size
    check_invariants(week)


def test_a_cpu_activates_an_ineligible_taxi_player():
    veteran = next(p for p in CPU.roster if p not in EXPERIENCE)
    k = know()
    roomy = with_taxi(league(), CPU.id, veteran)                     # one spot open on the roster
    activated = taxi.cpu_taxi(roomy, SETTINGS, k)
    assert veteran in rs.team(activated, CPU.id).roster and taxi.ineligible(activated, k, CPU.id) == ()

    team = rs.team(roomy, CPU.id)
    filler = next(v.player_id for v in k.values if v.player_id not in rs.rostered(roomy) and v.position == "WR")
    full = rs.with_team(roomy, replace(team, roster=(*team.roster, filler)))
    after = taxi.cpu_taxi(full, SETTINGS, k)
    cpu = rs.team(after, CPU.id)
    assert taxi.ineligible(after, k, CPU.id) == () and len(cpu.roster) <= SETTINGS.roster_size
    assert len(after.locked) == 1                                    # the least valuable player went
    check_invariants(after)


# ---------------- old saves and settings ----------------

def test_old_saves_load_without_taxi_fields():
    settings = json.loads(rs.to_json(fakes.fake_settings()))
    settings.pop("taxi")
    state = json.loads(rs.to_json(BASE))
    for team in state["teams"]:
        team.pop("taxi")
    assert rs.settings_from_json(json.dumps(settings)).taxi == 0
    assert all(t.taxi == () for t in rs.state_from_json(json.dumps(state)).teams)
    moved = with_taxi(BASE, USER.id, ROOKIE)
    assert rs.state_from_json(rs.to_json(moved)) == moved


@pytest.mark.parametrize("overrides, sentence", [
    ({"taxi": 6, "mode": "dynasty"}, "A taxi squad has 0 to 5 spots."),
    ({"taxi": 1}, "Only a dynasty league has a taxi squad."),
    ({"taxi": 2, "mode": "keeper"}, "Only a dynasty league has a taxi squad."),
])
def test_taxi_settings_are_validated(overrides, sentence):
    with pytest.raises(ValueError, match=f"^{sentence}$"):
        fakes.fake_settings(**overrides)


# ---------------- views ----------------

def game(state: State, data=None) -> views.Game:
    return views.Game(1, "Taxi league", SETTINGS, state, data or DATA, "2026-01-01T00:00:00", SEED)


def test_team_view_lists_the_taxi_squad_and_who_could_join_it():
    state = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE)
    roster = views.team(game(state))

    assert [(r["slot"], r["starting"], r["player"]["id"]) for r in roster["taxi"]] == [("TAXI", False, ROOKIE)]
    assert roster["taxi_eligible"] == [pid for pid in rs.team(state, USER.id).roster if pid == SOPH]
    assert ROOKIE not in {r["player"]["id"] for r in roster["results"]}
    past = views.team(game(replace(state, week=WEEK + 1)), week=WEEK)
    assert past["taxi"] == [] and past["taxi_eligible"] == []


def test_summary_shows_the_setting_and_the_block():
    stale = views.summary(game(stale_league()))
    assert stale["settings"]["taxi"] == 2 and [p["id"] for p in stale["taxi_blocked"]] == [VET]
    assert views.summary(game(league()))["taxi_blocked"] == []


def test_views_never_change_with_the_future():
    state = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE)
    later = fakes.future_changed(DATA, WEEK)            # week WEEK's projections are known now
    assert views.team(game(state)) == views.team(game(state, later))
    assert views.summary(game(state))["taxi_blocked"] == views.summary(game(state, later))["taxi_blocked"]


# ---------------- routes ----------------

@pytest.fixture(scope="module")
def client() -> Iterator[tuple[TestClient, int]]:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        row = rs.create(session, "Taxi", SETTINGS, league(), SEED)
        game_id = row.id

    def override() -> Iterator[Session]:
        with factory() as session:
            yield session

    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("API_TOKEN", raising=False)
        patch.setattr(replay_routes, "_season_data", lambda session, settings, league_id, carried=(): DATA)
        get_settings.cache_clear()
        from main import create_app

        app = create_app(warm_cache=False)
        app.dependency_overrides[get_session] = override
        with TestClient(app, base_url="http://localhost") as test_client:
            yield test_client, game_id
    engine.dispose()


def test_place_and_activate_over_http(client):
    http, game_id = client
    base = f"/api/replay/games/{game_id}/taxi"
    placed = http.post(base + "/place", json={"player_id": ROOKIE, "week": WEEK})
    assert placed.status_code == 200, placed.text
    assert placed.json()["game"]["settings"]["taxi"] == 2 and placed.json()["events"][-1]["kind"] == "taxi"
    team = http.get(f"/api/replay/games/{game_id}/team").json()
    assert [r["player"]["id"] for r in team["taxi"]] == [ROOKIE]

    refused = http.post(base + "/place", json={"player_id": VET})
    assert refused.status_code == 422 and "only a rookie or a second-year player" in refused.json()["detail"]
    stale = http.post(base + "/place", json={"player_id": SOPH, "week": WEEK + 1})
    assert stale.status_code == 409
    assert http.post(base + "/activate", json={"player_id": ROOKIE, "drop": 0}).status_code == 422

    back = http.post(base + "/activate", json={"player_id": ROOKIE, "week": WEEK})
    assert back.status_code == 200, back.text
    assert ROOKIE in [r["player"]["id"] for r in http.get(f"/api/replay/games/{game_id}/team").json()["results"]]


def test_place_with_a_swap_over_http(client):
    http, game_id = client
    base = f"/api/replay/games/{game_id}/taxi"
    assert http.post(base + "/place", json={"player_id": ROOKIE, "week": WEEK}).status_code == 200
    assert http.post(base + "/place", json={"player_id": SOPH, "swap": 0}).status_code == 422
    missing = http.post(base + "/place", json={"player_id": SOPH, "swap": VET})
    assert missing.status_code == 422 and missing.json()["detail"].endswith("he isn't on You's taxi squad.")

    swapped = http.post(base + "/place", json={"player_id": SOPH, "swap": ROOKIE, "week": WEEK})
    assert swapped.status_code == 200, swapped.text
    assert [p["id"] for p in swapped.json()["events"][-1]["players"]] == [SOPH, ROOKIE]
    team = http.get(f"/api/replay/games/{game_id}/team").json()
    assert [r["player"]["id"] for r in team["taxi"]] == [SOPH]
    assert ROOKIE in [r["player"]["id"] for r in team["results"]]
    assert http.post(base + "/activate", json={"player_id": SOPH, "week": WEEK}).status_code == 200   # as it was


def test_the_create_body_bounds_the_taxi_squad(client):      # dynasty-only: test_taxi_settings_are_validated
    http, _ = client
    assert http.post("/api/replay/games", json={"season": fakes.SEASON, "taxi": 6}).status_code == 422


def test_dropping_a_taxi_player_puts_him_on_waivers_and_the_log_lists_taxi_moves():
    state = taxi.place(league(), SETTINGS, know(), USER.id, ROOKIE)
    dropped = waivers.drop(state, SETTINGS, know(), USER.id, ROOKIE)
    assert ROOKIE in dropped.locked and rs.team(dropped, USER.id).taxi == ()
    assert league_views.activity(game(state), kind="taxi")["total"] == 1
