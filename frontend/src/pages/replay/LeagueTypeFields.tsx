/** Replay League setup: the league type (redraft, dynasty, keeper) and the settings only that type uses.
 * Bounds mirror backend/services/replay_state.py (ROOKIE_ROUNDS_RANGE, KEEPERS_RANGE, IR_SLOTS_RANGE; the server checks again). */
import type { ReplayCreateBody, ReplayKeeperCost, ReplayMode, ReplayRookieOrder, ReplayScoringRules, ReplaySlot } from '../../api/types';
import { SelectField } from '../../components/SelectField';
import { sameStarters, STANDARD_STARTERS, type LineupPreset } from './LeagueRulesFields';
import { RadioCards, type RadioOption } from './SeasonChoice';

type Starters = Readonly<Record<Exclude<ReplaySlot, 'BN'>, number>>;

/** Bench spots a dynasty league may have (replay_slots.DYNASTY_BENCH_MAX); other leagues stop at 10. */
export const DYNASTY_BENCH_MAX = 18;
export const BENCH_MAX = 10;
/** What a new dynasty league starts with: 24 players on the standard lineup. Dynasty guides put 12-team rosters at
 * 25-28 with ten starters (a 26-player baseline); the low end here, because the player pool is one season's ADP list
 * (about 315 players) and 12 teams must leave a waiver wire. The server's own default stays 6: this is always sent. */
export const DYNASTY_DEFAULT_BENCH = 15;
const ROOKIE_ROUNDS = [3, 4, 5];
const IR_SLOTS = [1, 2, 3];
const KEEPER_COUNTS = [1, 2, 3, 4, 5, 6];

export interface LeagueType {
  mode: ReplayMode;
  rookieRounds: number;
  rookieOrder: ReplayRookieOrder;
  irSlots: number;
  keepers: number;
  keeperCost: ReplayKeeperCost;
}

/** The server's defaults. */
export const DEFAULT_LEAGUE_TYPE: LeagueType = { mode: 'redraft', rookieRounds: 4, rookieOrder: 'standings', irSlots: 1, keepers: 3, keeperCost: 'free' };

/** The create body's league-type fields: only the ones the mode uses, and nothing at all for redraft. */
export function leagueTypeBody(value: LeagueType): Partial<ReplayCreateBody> {
  if (value.mode === 'dynasty') {
    return { mode: 'dynasty', rookie_rounds: value.rookieRounds, rookie_order: value.rookieOrder, ir_slots: value.irSlots };
  }
  if (value.mode === 'keeper') return { mode: 'keeper', keepers: value.keepers, keeper_cost: value.keeperCost };
  return {};
}

const MODES: readonly RadioOption<ReplayMode>[] = [
  { value: 'redraft', title: 'Redraft', text: 'One season: draft, play it out, crown a champion.' },
  { value: 'dynasty', title: 'Dynasty', text: 'Keep your whole roster season after season, and add players in a rookie draft each year.' },
  { value: 'keeper', title: 'Keeper', text: 'Keep a few players each year, release the rest and draft again.' },
];
const ROOKIE_ORDERS: readonly RadioOption<ReplayRookieOrder>[] = [
  { value: 'standings', title: 'Reverse standings', text: 'The worst team picks first, the champion last.' },
  { value: 'lottery', title: 'Lottery', text: 'A weighted draw among the teams that missed the playoffs decides the top picks; worse teams get better odds.' },
];
const KEEPER_COSTS: readonly RadioOption<ReplayKeeperCost>[] = [
  { value: 'free', title: 'Free', text: 'Your keepers use up your first rounds: keep 2 and your first two picks are gone.' },
  { value: 'round', title: 'Round cost', text: 'A keeper costs the round he was drafted in, one round earlier each year you keep him. A waiver pickup costs your last round.' },
];

export type DynastyLineup = 'one_qb' | 'superflex' | 'superflex_tep';
const SUPERFLEX: Starters = { ...STANDARD_STARTERS, SUPERFLEX: 1 };
/** A hand-set preset, not a fitted number: the common TE premium, half a point more per catch. */
const TE_PREMIUM = 0.5;
export const DYNASTY_LINEUPS: Readonly<Record<DynastyLineup, { starters: Starters; tePremium: number }>> = {
  one_qb: { starters: STANDARD_STARTERS, tePremium: 0 },
  superflex: { starters: SUPERFLEX, tePremium: 0 },
  superflex_tep: { starters: SUPERFLEX, tePremium: TE_PREMIUM },
};
const LINEUP_OPTIONS: readonly RadioOption<DynastyLineup>[] = [
  { value: 'one_qb', title: '1-QB', text: 'The standard lineup: one QB.' },
  { value: 'superflex', title: 'Superflex', text: 'A superflex spot that takes a QB, so most teams start two and quarterbacks go early.' },
  { value: 'superflex_tep', title: 'Superflex + TE premium', text: `Superflex, and tight ends score ${TE_PREMIUM} more per catch.` },
];

/** League format's one preset in a dynasty league: the lineup the Dynasty lineup control set (1-QB when none matches). */
export function dynastyFormatPreset(lineup: DynastyLineup | null): LineupPreset {
  const chosen = lineup ?? 'one_qb';
  const title = LINEUP_OPTIONS.find((option) => option.value === chosen)?.title ?? '1-QB';
  return { value: 'dynasty', title: 'Dynasty lineup', starters: DYNASTY_LINEUPS[chosen].starters,
    note: `The starters of the Dynasty lineup chosen above (${title}). Custom sets each slot and the bench yourself.` };
}

/** Which dynasty preset the lineup and scoring match, if any. */
export function dynastyLineup(starters: Starters, rules: ReplayScoringRules): DynastyLineup | null {
  const found = (Object.keys(DYNASTY_LINEUPS) as DynastyLineup[])
    .find((key) => sameStarters(DYNASTY_LINEUPS[key].starters, starters) && DYNASTY_LINEUPS[key].tePremium === rules.te_premium);
  return found ?? null;
}

interface LeagueTypeFieldsProps {
  value: LeagueType;
  onChange: (value: LeagueType) => void;
  /** The dynasty preset the lineup matches (null: none). */
  lineup: DynastyLineup | null;
  onLineup: (lineup: DynastyLineup) => void;
}

/** League type cards, then the chosen type's own settings; a field another type uses is not shown. */
export function LeagueTypeFields({ value, onChange, lineup, onLineup }: LeagueTypeFieldsProps) {
  const set = (patch: Partial<LeagueType>) => onChange({ ...value, ...patch });
  return (
    <>
      <RadioCards legend="League type" options={MODES} value={value.mode} onChange={(mode) => set({ mode })} />
      {value.mode === 'dynasty' && (
        <>
          <div className="replay-setup__grid">
            <SelectField label="Rookie draft rounds" value={value.rookieRounds} onChange={(next) => set({ rookieRounds: Number(next) })}
              options={ROOKIE_ROUNDS.map((rounds) => ({ value: rounds, label: `${rounds} rounds` }))} />
            <SelectField label="IR spots" value={value.irSlots} onChange={(next) => set({ irSlots: Number(next) })}
              options={IR_SLOTS.map((spots) => ({ value: spots, label: `${spots} per team` }))} />
          </div>
          <RadioCards legend="Rookie draft order" options={ROOKIE_ORDERS} value={value.rookieOrder} onChange={(rookieOrder) => set({ rookieOrder })} />
          {/* Unchecked when the lineup or scoring below was set to something else. */}
          <RadioCards legend="Dynasty lineup" options={LINEUP_OPTIONS} value={lineup ?? ('' as DynastyLineup)} onChange={onLineup} />
          <p className="hint">A dynasty league starts with {DYNASTY_DEFAULT_BENCH} bench spots (up to {DYNASTY_BENCH_MAX}): change them under League format, Custom.</p>
        </>
      )}
      {value.mode === 'keeper' && (
        <>
          <div className="replay-setup__grid">
            <SelectField label="Keepers per team" value={value.keepers} onChange={(next) => set({ keepers: Number(next) })}
              options={KEEPER_COUNTS.map((count) => ({ value: count, label: `${count} ${count === 1 ? 'player' : 'players'}` }))} />
          </div>
          <RadioCards legend="Keeper cost" options={KEEPER_COSTS} value={value.keeperCost} onChange={(keeperCost) => set({ keeperCost })} />
        </>
      )}
    </>
  );
}
