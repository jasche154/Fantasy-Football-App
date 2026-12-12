/** My Team: imported Yahoo leagues, waivers, trades. */
import type { PlayerSummary, Position, Scoring } from './core';
import type { TradeOffer, WaiverCandidate, WeeklyPlayer } from './weekly';

/* ---------- My Team (imported Yahoo leagues) ---------- */

export interface MyLeague {
  id: number;
  key: string;
  name: string;
  season: number;
  team: string | null;
  scoring: Scoring;
  teams: number | null;
  starters: Record<string, number> | null;
  week: number | null;
}

export interface MyLeaguesResponse {
  leagues: MyLeague[];
}

export interface MyTeamRosterRow {
  /** Yahoo slot: QB, RB, WR, TE, W/R/T, BN, IR, ... */
  slot: string;
  starting: boolean;
  in_best_lineup: boolean;
  player: PlayerSummary;
  /** This week's projection row; null on a bye, ruled out, or not covered. */
  week: WeeklyPlayer | null;
  ros_ppg: number | null;
  trade_value: number | null;
  pos_rank: string | null;
  /** His game has kicked off: he can't be moved. */
  locked?: boolean;
  kickoff?: string | null;
}

export interface LineupChange {
  start: PlayerSummary;
  start_projection: number;
  bench: PlayerSummary | null;
  bench_projection: number | null;
  slot: string;
  gain: number;
  /** toss_up: under 1.5 points apart (about a coin flip); lean: 1.5-3; clear: more. */
  confidence?: 'toss_up' | 'lean' | 'clear';
}

export interface MyTeamResponse {
  league: MyLeague;
  week: number;
  roster: MyTeamRosterRow[];
  /** Risky starters: inactives timing and whether a backup plays later. */
  alerts?: string[];
  lineup: { current_total: number; best_total: number; changes: LineupChange[] };
}

/** One briefing item: rendered `text` from a template, with the players and numbers behind it. */
export interface BriefingItem {
  kind: 'matchup' | 'lineup' | 'alert' | 'waiver' | 'trade';
  text: string;
  players: { id: number; name: string }[];
  numbers: Record<string, number | string | null>;
}

/** GET /api/my-team/{id}/briefing: this week's advice, built ahead of time (no LLM call per view). */
export interface BriefingResponse {
  league_id: number;
  league: string;
  team: string;
  season: number;
  week: number;
  items: BriefingItem[];
  /** 2-3 sentence summary checked against the items; null when no AI provider or it didn't pass the check. */
  headline: string | null;
  built_at: string;
}

export interface WaiverAdvice {
  action: 'bid' | 'pass' | 'claim' | 'wait' | 'add';
  note: string;
  bid?: number;
  market?: number;
  worth?: number;
  estimate?: boolean;
  /** FAAB: the bid as a % of the league's original budget. */
  budget_pct?: number;
  /** Rolling priority: worth claiming with priority #N or later. */
  worth_priority?: number;
}

export interface LeagueWaiverCandidate extends WaiverCandidate {
  /** Points this pickup adds to your best lineup over the rest of the season (after the drop). */
  lineup_gain?: number;
  drop?: PlayerSummary | null;
  advice?: WaiverAdvice;
}

export interface LeagueWaiversResponse {
  league: string;
  season: number;
  week: number;
  league_type?: 'faab' | 'priority' | 'free_agency';
  weeks_left?: number;
  my_priority?: number | null;
  my_balance?: number | null;
  faab_budget?: number | null;
  trade_end_date?: string | null;
  results: LeagueWaiverCandidate[];
}

export interface LeagueTeamOffers {
  team: string | null;
  owner: string | null;
  needs: Position[];
  offers: (TradeOffer & { fills_their_need: Position[]; your_gain?: number; their_gain?: number; helps_both?: boolean;
    lineup_label?: string | null })[];
}

export interface LeagueTradesResponse {
  league: string;
  perspective: string;
  trade_end_date?: string | null;
  deadline_passed?: boolean;
  note?: string;
  teams: LeagueTeamOffers[];
}

export interface LeagueSyncResult {
  league_id: number;
  teams: number;
  roster_spots: number;
  unmatched_players: string[];
  untracked_players: string[];
}
