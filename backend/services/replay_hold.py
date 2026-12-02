"""Replay League: what a CPU manager holds on to (services/replay_waiver_ai.py, replay_taxi, replay_offseason).

A one-season league (redraft or keeper) ranks its players by this season: season points over replacement, the chart
after the injury discount, and a player the news has out for the season is the first it lets go. A dynasty league
(`Knowledge.dynasty`) ranks them by what they are worth to hold, `worth`: the healthy dynasty chart
(replay_chart: the age multiple and the rookie floor in, the injury only by this season's share), so

- "out for the season" is no reason to drop (`lost` is never true): he has every later season;
- the protected players are the league's top `protected_count` by `worth`, as deep as its rosters (a 12-team
  league on a bench of 15 holds 24 players a team, not redraft's 100 in all);
- an add must be worth at least as much to hold as the player it drops (`holds_up`), except when a CPU cannot
  field a lineup (replay_waiver_ai._cover, replay_cover);
- the IR slot goes to the out player worth most (`ir_worth`), whether he is back next week or next year.

Pure: a Knowledge and its values in.
"""
from services.replay_pool import SKILL
from services.replay_values import Knowledge, ReplayValue

PROTECTED_RANK = 100              # one-season leagues: the league's top 100 by healthy value per 12 teams
# A dynasty league protects every skill spot of a team's roster but CHURN_SPOTS (hand-set: the spots a manager turns
# over in a season; 5 is what PROTECTED_RANK leaves of the default 13 skill spots, 13 - 100 / 12), never fewer than
# a one-season league: 17 a team on a 15-man bench, 204 in a 12-team league.
CHURN_SPOTS = 5


def season_over(value: ReplayValue | None) -> bool:
    """Does the news have him out for the season? Never a vague report ("no timetable yet"): one whose guess runs
    past the season also carries no week (replay_news.report), but what the public reads is that nobody knows."""
    return (value is not None and value.out and value.news is not None and value.news.back is None
            and not value.news.vague)


def lost(know: Knowledge, value: ReplayValue | None) -> bool:
    """Is he gone for good to his team? Out for the season in a one-season league; never in a dynasty one."""
    return not know.dynasty and season_over(value)


def worth(know: Knowledge, value: ReplayValue) -> float:
    """What he is worth to hold: his healthy dynasty chart in a dynasty league, else his season points over
    replacement (`healthy_value`, the one-season leagues' rank)."""
    return value.healthy_chart if know.dynasty else value.healthy_value


def ir_worth(know: Knowledge, value: ReplayValue) -> float:
    """How much he deserves the IR slot: his chart (one season), his healthy dynasty chart (dynasty)."""
    return value.healthy_chart if know.dynasty else value.chart


def protected_count(know: Knowledge, settings) -> int:
    """How many of the league's best players (by `worth`) no CPU drops (`settings`: a replay Settings)."""
    redraft = PROTECTED_RANK * settings.teams // 12
    if not know.dynasty:
        return redraft
    skill_spots = settings.roster_size - settings.starters.get("K", 0) - settings.starters.get("DST", 0)
    return max(redraft, settings.teams * (skill_spots - CHURN_SPOTS))


def protected(know: Knowledge, settings) -> frozenset[int]:
    """The league's top `protected_count` skill players by `worth`."""
    valued = sorted((v for v in know.values if v.position in SKILL and worth(know, v) > 0),
                    key=lambda v: (-worth(know, v), v.player_id))
    return frozenset(v.player_id for v in valued[:protected_count(know, settings)])


def holds_up(know: Knowledge, add: ReplayValue, out: ReplayValue) -> bool:
    """May a CPU drop `out` for `add`? Always in a one-season league; in a dynasty one only when `add` is worth as
    much to hold."""
    return not know.dynasty or worth(know, add) >= worth(know, out)
