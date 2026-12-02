/** Replay League: lineup rules for the My Team and Matchup screens (mirrors backend/services/replay_season.py). */
import type { ReplayInjuryTag, ReplayLineup, ReplayPosition, ReplayRosterRow, ReplaySettings, ReplaySlot } from '../../api/types';
import type { SelectOption } from '../../components/SelectField';
import { isHardTag } from './shared';

type StartingSlot = Exclude<ReplaySlot, 'BN'>;

/** The order the backend lists starters in (replay_state.SLOTS). */
export const STARTING_SLOTS: readonly StartingSlot[] = ['QB', 'RB', 'WR', 'TE', 'FLEX', 'SUPERFLEX', 'K', 'DST'];
const FLEX_POSITIONS: readonly ReplayPosition[] = ['RB', 'WR', 'TE'];
const SUPERFLEX_POSITIONS: readonly ReplayPosition[] = ['QB', 'RB', 'WR', 'TE'];

/** The short name tables show for a slot: SUPERFLEX is "SFLX". */
export function slotLabel(slot: string): string {
  return slot === 'SUPERFLEX' ? 'SFLX' : slot;
}

/** A played week from a save made before the bench was stored has only its starters. */
export const BENCH_NOT_SAVED = 'The bench wasn’t saved for weeks played before this update.';

/** One line of a roster table: a slot and who is in it (null: a starting slot left empty). */
export interface LineupSpot {
  key: string;
  slot: ReplaySlot;
  row: ReplayRosterRow | null;
}

/** Weeks firstWeek..current for a week picker; nothing later is ever shown, nor (in a league that jumped in at
 * Summary.start_week) a week before the league began. */
export function weekOptions(currentWeek: number, firstWeek = 1): SelectOption[] {
  return Array.from({ length: Math.max(0, currentWeek - firstWeek + 1) }, (_, index) => ({ value: firstWeek + index, label: `Week ${firstWeek + index}` }));
}

export function slotAccepts(slot: ReplaySlot, position: ReplayPosition): boolean {
  if (slot === 'BN') return true;
  if (slot === 'FLEX') return FLEX_POSITIONS.includes(position);
  return slot === 'SUPERFLEX' ? SUPERFLEX_POSITIONS.includes(position) : slot === position;
}

/** Starters in slot order, padded with empty spots up to the league's lineup, then the bench. */
export function lineupSpots(rows: readonly ReplayRosterRow[], starters: ReplaySettings['starters']): LineupSpot[] {
  const starting = STARTING_SLOTS.flatMap((slot) => {
    const filled = rows.filter((row) => row.starting && row.slot === slot);
    const count = Math.max(starters[slot] ?? 0, filled.length);
    return Array.from({ length: count }, (_, index): LineupSpot => ({ key: `${slot}-${index}`, slot, row: filled[index] ?? null }));
  });
  // Keys are positions, not players, so a row's button keeps the focus when the lineup changes under it.
  const bench = rows.filter((row) => !row.starting).map((row, index): LineupSpot => ({ key: `BN-${index}`, slot: 'BN', row }));
  return [...starting, ...bench];
}

/** Can the player in `from` trade places with `to` (another player, or an empty starting slot)? */
export function canSwap(from: LineupSpot, to: LineupSpot): boolean {
  if (!from.row || from.slot === to.slot) return false;
  return slotAccepts(to.slot, from.row.player.position) && (!to.row || slotAccepts(from.slot, to.row.player.position));
}

/** How a spot looks while `source` is being moved: the one picked up, a legal place for him, or dimmed (null: no move). */
export function spotState(source: LineupSpot | null, spot: LineupSpot): 'moving' | 'target' | 'dim' | null {
  if (!source) return null;
  if (spot.key === source.key) return 'moving';
  return canSwap(source, spot) ? 'target' : 'dim';
}

/** The whole lineup to POST once `from` and `to` have traded places. */
export function swappedLineup(spots: readonly LineupSpot[], from: LineupSpot, to: LineupSpot): ReplayLineup {
  const lineup: ReplayLineup = {};
  for (const spot of spots) {
    if (spot.slot === 'BN') continue;
    const row = spot.key === from.key ? to.row : spot.key === to.key ? from.row : spot.row;
    lineup[spot.slot] = [...(lineup[spot.slot] ?? []), ...(row ? [row.player.id] : [])];
  }
  return lineup;
}

const TAG_WARNINGS: Record<ReplayInjuryTag, string> = {
  O: 'is out', IR: 'is on injured reserve', PUP: 'is on the PUP list', SUS: 'is suspended', Q: 'is questionable', D: 'is doubtful',
  EXE: "is on the commissioner's exempt list",
};

const FLEX_SLOTS: ReadonlySet<ReplaySlot> = new Set<ReplaySlot>(['FLEX', 'SUPERFLEX']);

/** One starter's problem, or null: bye, then out (worded by a hard tag), then a Q or D tag. */
function starterWarning(row: ReplayRosterRow, slot: ReplaySlot): string | null {
  const who = `${row.player.name} (${slotLabel(slot)})`;
  const { injury } = row.player;
  if (row.bye) return `${who} is on bye.`;
  if (row.out) return `${who} ${injury && isHardTag(injury) ? TAG_WARNINGS[injury.tag] : 'is out'}.`;
  if (injury && !isHardTag(injury)) return `${who} ${TAG_WARNINGS[injury.tag]}${injury.injury ? ` (${injury.injury})` : ''}.`;
  return null;
}

/** What is wrong with the starting lineup: empty slots, starters on bye, out, or tagged Q or D. A starter who
 * cannot play (bye or out) with nobody on the bench who can take his slot leaves it empty in practice: said so,
 * since the best lineup still lists him (the auto lineup never leaves a slot blank). */
export function lineupWarnings(spots: readonly LineupSpot[]): string[] {
  const starters = spots.filter((spot) => spot.slot !== 'BN');
  const bench = spots.filter((spot) => spot.slot === 'BN' && spot.row && !spot.row.out && !spot.row.bye);
  // Each bench player covers one idle starter: two idle RBs and one playable bench RB leave one slot empty.
  // Own-position slots choose first, so a FLEX never takes the only player an RB slot could use.
  const idle = starters.filter((spot) => spot.row && (spot.row.out || spot.row.bye));
  const uncovered = new Set<LineupSpot>();
  [...idle.filter((spot) => !FLEX_SLOTS.has(spot.slot)), ...idle.filter((spot) => FLEX_SLOTS.has(spot.slot))].forEach((spot) => {
    const cover = bench.findIndex((free) => free.row && slotAccepts(spot.slot, free.row.player.position));
    if (cover < 0) uncovered.add(spot);
    else bench.splice(cover, 1);
  });
  return starters.flatMap((spot) => {
    if (!spot.row) return [`The ${slotLabel(spot.slot)} slot is empty.`];
    const warning = starterWarning(spot.row, spot.slot);
    if (!warning) return [];
    return [uncovered.has(spot) ? `${warning} Nobody on the bench can play ${slotLabel(spot.slot)}: the slot scores nothing.` : warning];
  });
}
