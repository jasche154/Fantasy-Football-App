import { describe, expect, it } from 'vitest';
import type { ReplayRosterRow } from '../../api/types';
import { COOK, ETIENNE, HILL, KELCE, MAHOMES, MCCAFFREY, NACUA, PACHECO, rosterRow, summary, tagged, team, TUCKER } from './fixtures';
import { canSwap, lineupSpots, lineupWarnings, slotAccepts, spotState, swappedLineup, weekOptions } from './teamLineup';

const STARTERS = summary().settings.starters;
const spots = lineupSpots(team().results, STARTERS);
const spot = (name: string) => spots.find((item) => item.row?.player.name === name)!;

describe('lineup helpers', () => {
  it('lists weeks 1 to the current one', () => {
    expect(weekOptions(3)).toEqual([{ value: 1, label: 'Week 1' }, { value: 2, label: 'Week 2' }, { value: 3, label: 'Week 3' }]);
  });

  it('never offers a week before a league that jumped in began', () => {
    expect(weekOptions(11, 10)).toEqual([{ value: 10, label: 'Week 10' }, { value: 11, label: 'Week 11' }]);
    expect(weekOptions(10, 10)).toEqual([{ value: 10, label: 'Week 10' }]);
  });

  it('knows which positions a slot takes', () => {
    expect(['RB', 'WR', 'TE', 'QB', 'K', 'DST'].map((position) => slotAccepts('FLEX', position as 'RB'))).toEqual([true, true, true, false, false, false]);
    expect([slotAccepts('BN', 'DST'), slotAccepts('QB', 'QB'), slotAccepts('K', 'DST')]).toEqual([true, true, false]);
  });

  it('pads empty starting slots and puts the bench last', () => {
    const short = lineupSpots(team().results.filter((row) => row.player.id !== KELCE.id && row.slot !== 'RB'), STARTERS);
    expect(short.map((item) => `${item.slot}:${item.row?.player.name ?? 'Empty'}`)).toEqual([
      'QB:Patrick Mahomes', 'RB:Empty', 'RB:Empty', 'WR:Tyreek Hill', 'WR:Puka Nacua', 'TE:Empty', 'FLEX:Isiah Pacheco',
      'K:Justin Tucker', 'DST:San Francisco 49ers', 'BN:James Cook', 'BN:Chris Olave',
    ]);
    expect(lineupWarnings(short)).toEqual(['The RB slot is empty.', 'The RB slot is empty.', 'The TE slot is empty.']);
  });

  it('allows only swaps both players are eligible for', () => {
    const targets = (name: string) => spots.filter((item) => canSwap(spot(name), item)).map((item) => item.row?.player.name);
    expect(targets('James Cook')).toEqual(['Christian McCaffrey', 'Travis Etienne', 'Isiah Pacheco']);      // bench RB: the RB slots and FLEX
    expect(targets('Patrick Mahomes')).toEqual([]);                                                          // no other QB on the roster
    // An RB in FLEX: the RB slots (those RBs fit FLEX) and any bench RB/WR/TE, but not a WR slot.
    expect(targets('Isiah Pacheco')).toEqual(['Christian McCaffrey', 'Travis Etienne', 'James Cook', 'Chris Olave']);
    // A WR: only the bench WR. Not FLEX, because the RB there can't take his WR slot.
    expect(targets('Puka Nacua')).toEqual(['Chris Olave']);
  });

  it('marks the picked spot, the legal places for him and dims the rest while a move is on', () => {
    expect(spots.map((item) => spotState(null, item)).every((state) => state === null)).toBe(true);
    const states = spots.map((item) => spotState(spot('James Cook'), item));
    expect(states.filter((state) => state === 'moving')).toHaveLength(1);
    expect(spots.filter((_, index) => states[index] === 'target').map((item) => item.row?.player.name))
      .toEqual(['Christian McCaffrey', 'Travis Etienne', 'Isiah Pacheco']);
    expect(spotState(spot('James Cook'), spot('Patrick Mahomes'))).toBe('dim');
  });

  it('builds the whole lineup after a swap, into a filled or an empty slot', () => {
    expect(swappedLineup(spots, spot('James Cook'), spot('Isiah Pacheco'))).toEqual({
      QB: [MAHOMES.id], RB: [102, 103], WR: [104, NACUA.id], TE: [KELCE.id], FLEX: [COOK.id], K: [TUCKER.id], DST: [109],
    });
    const noFlex = lineupSpots(team().results.filter((row) => row.player.id !== PACHECO.id), STARTERS);
    const empty = noFlex.find((item) => item.slot === 'FLEX')!;
    const cook = noFlex.find((item) => item.row?.player.id === COOK.id)!;
    expect(canSwap(cook, empty)).toBe(true);
    expect(swappedLineup(noFlex, cook, empty).FLEX).toEqual([COOK.id]);
    // A starter moved into an empty slot leaves his own slot empty.
    const etienne = noFlex.find((item) => item.row?.player.name === 'Travis Etienne')!;
    expect(swappedLineup(noFlex, etienne, empty)).toMatchObject({ RB: [102], FLEX: [103] });
  });

  it('warns about starters who are out or on bye, not about the bench', () => {
    const rows = team().results.map((row) => (row.player.id === MAHOMES.id ? rosterRow(MAHOMES, 'QB', { bye: true, opponent: 'BYE' })
      : row.player.id === KELCE.id ? rosterRow(KELCE, 'TE', { out: true }) : row));
    // no other QB or TE on the roster: the slot is empty in practice, and the warning says so
    expect(lineupWarnings(lineupSpots(rows, STARTERS))).toEqual([
      'Patrick Mahomes (QB) is on bye. Nobody on the bench can play QB: the slot scores nothing.',
      'Travis Kelce (TE) is out. Nobody on the bench can play TE: the slot scores nothing.',
    ]);
    expect(lineupWarnings(spots)).toEqual([]);
  });

  it('says only that a starter is out while a healthy bench player could take his slot', () => {
    const rows = team().results.map((row) => (row.player.id === MCCAFFREY.id ? rosterRow(MCCAFFREY, 'RB', { out: true })
      : row.player.id === COOK.id ? rosterRow(COOK, 'BN', { opponent: 'NE' }) : row));         // Cook plays this week
    expect(lineupWarnings(lineupSpots(rows, STARTERS))).toEqual(['Christian McCaffrey (RB) is out.']);
  });

  it('lets one bench player cover one idle starter, not two', () => {
    const rows = team().results.map((row) => (row.player.id === MCCAFFREY.id ? rosterRow(MCCAFFREY, 'RB', { out: true })
      : row.player.id === ETIENNE.id ? rosterRow(ETIENNE, 'RB', { bye: true, opponent: 'BYE' })
        : row.player.id === COOK.id ? rosterRow(COOK, 'BN', { opponent: 'NE' }) : row));       // the only playable bench back
    expect(lineupWarnings(lineupSpots(rows, STARTERS))).toEqual([
      'Christian McCaffrey (RB) is out.',
      'Travis Etienne (RB) is on bye. Nobody on the bench can play RB: the slot scores nothing.',
    ]);
  });

  it('gives the one bench player to the idle starter at his own position before the FLEX', () => {
    const rows = team().results.map((row) => (row.player.id === MCCAFFREY.id ? rosterRow(MCCAFFREY, 'RB', { out: true })
      : row.player.id === PACHECO.id ? rosterRow(PACHECO, 'FLEX', { out: true })
        : row.player.id === COOK.id ? rosterRow(COOK, 'BN', { opponent: 'NE' }) : row));
    const spots = lineupSpots(rows, STARTERS);
    const expected = [
      'Christian McCaffrey (RB) is out.',
      'Isiah Pacheco (FLEX) is out. Nobody on the bench can play FLEX: the slot scores nothing.',
    ];
    expect(lineupWarnings(spots)).toEqual(expected);
    // the same with the FLEX listed first: the order of the spots does not decide who is covered
    const flexFirst = [...spots.filter((spot) => spot.slot === 'FLEX'), ...spots.filter((spot) => spot.slot !== 'FLEX')];
    expect(lineupWarnings(flexFirst)).toEqual([expected[1], expected[0]]);
  });

  it('words a tagged starter by his tag, in slot order, and ignores a tagged bench player', () => {
    const swap: Record<number, ReplayRosterRow> = {
      [MAHOMES.id]: rosterRow(tagged(MAHOMES, 'O', 'DNP', 'Ankle'), 'QB', { out: true }),
      [MCCAFFREY.id]: rosterRow(tagged(MCCAFFREY, 'IR', null, 'Achilles'), 'RB', { out: true }),
      [ETIENNE.id]: rosterRow(tagged(ETIENNE, 'Q', 'LP', 'Hamstring'), 'RB'),
      [HILL.id]: rosterRow(tagged(HILL, 'PUP'), 'WR', { out: true }),
      [NACUA.id]: rosterRow(tagged(NACUA, 'D'), 'WR'),
      [KELCE.id]: rosterRow(tagged(KELCE, 'SUS'), 'TE', { out: true }),
      [PACHECO.id]: rosterRow(tagged(PACHECO, 'Q'), 'FLEX', { out: true }),        // no projection: out wins over Q
      [TUCKER.id]: rosterRow(tagged(TUCKER, 'O'), 'K', { bye: true, opponent: 'BYE' }),      // a bye comes first
      [COOK.id]: rosterRow(tagged(COOK, 'IR'), 'BN', { out: true }),
    };
    const rows = team().results.map((row) => swap[row.player.id] ?? row);
    expect(lineupWarnings(lineupSpots(rows, STARTERS))).toEqual([
      'Patrick Mahomes (QB) is out. Nobody on the bench can play QB: the slot scores nothing.',
      'Christian McCaffrey (RB) is on injured reserve. Nobody on the bench can play RB: the slot scores nothing.',
      'Travis Etienne (RB) is questionable (Hamstring).',
      'Tyreek Hill (WR) is on the PUP list. Nobody on the bench can play WR: the slot scores nothing.',
      'Puka Nacua (WR) is doubtful.',
      'Travis Kelce (TE) is suspended. Nobody on the bench can play TE: the slot scores nothing.',
      'Isiah Pacheco (FLEX) is out. Nobody on the bench can play FLEX: the slot scores nothing.',
      'Justin Tucker (K) is on bye. Nobody on the bench can play K: the slot scores nothing.',
    ]);
  });
});
