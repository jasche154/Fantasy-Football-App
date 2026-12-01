import type { ReplayPlayerRow, ReplayTeam } from '../../api/types';
import { EMPTY_VALUE, formatInteger } from '../../lib/format';
import { DefenseChip } from './gameUi';
import { canGoOnIr, ConfirmButton, formatPoints, ReplayPlayerCell } from './shared';
import { canSwap, slotLabel, spotState, type LineupSpot } from './teamLineup';
import { lineupDragProps } from './useLineupDrag';
import { TaxiPlaceButton, TaxiRows, type TaxiEditing } from './TaxiSquad';

/** Lineup editing, passed only when the user may change this roster. */
export interface RosterEditing {
  /** The spot whose player is being moved, if any. */
  source: LineupSpot | null;
  /** The action in flight: "move:<spot key>", "drop:<id>", "ir:<id>" or "activate:<id>". */
  pending: string | null;
  isDisabled: boolean;
  onMove: (spot: LineupSpot) => void;
  /** Picks a spot up for dragging (null puts it down) without moving anyone. */
  onPick: (spot: LineupSpot | null) => void;
  onDrop: (playerId: number) => void;
  /** Moves an active player to IR (swapping him with the player there, if any). */
  onIr: (playerId: number) => void;
  onActivate: (playerId: number) => void;
  /** The taxi squad's controls (a dynasty league with taxi spots). */
  taxi?: TaxiEditing;
  /** A cut-down after the rookie draft: only Drop works there (no lineup, no IR until week 1). */
  isDropOnly?: boolean;
}

interface TeamRosterTableProps {
  team: ReplayTeam;
  spots: readonly LineupSpot[];
  openPlayer: (playerId: number) => void;
  editing?: RosterEditing;
  /** Show the IR slot (the current, unplayed week only). */
  showIr?: boolean;
  /** The league's taxi spots, shown under the IR slot with `showIr` (0: none). */
  taxiSpots?: number;
  /** IR spots in this league (1 to 3): one row each, taken or empty. */
  irSlots?: number;
}

/** The row's lineup button: the Move toggle (`pressed` set), or a place to put the player being moved. */
function moveButton(spot: LineupSpot, source: LineupSpot | null): { text: string; label: string; pressed?: boolean } | null {
  const name = spot.row?.player.name;
  const moving = source?.row?.player.name;
  if (!source) return name ? { text: 'Move', label: `Move ${name}`, pressed: false } : null;
  if (spot.key === source.key) return { text: 'Cancel', label: `Cancel moving ${moving}`, pressed: true };
  if (!canSwap(source, spot)) return null;
  return name ? { text: 'Swap', label: `Swap ${moving} with ${name}` } : { text: 'Move here', label: `Move ${moving} to the empty ${slotLabel(spot.slot)} slot` };
}

interface IrButtonProps {
  name: string;
  playerId: number;
  /** The player now on IR, if any: then it is a swap. */
  irName: string | undefined;
  editing: RosterEditing;
}

/** "Move to IR" for an active player tagged O, IR or PUP; "Swap to IR" when the slot is taken. */
function IrButton({ name, playerId, irName, editing }: IrButtonProps) {
  const isPending = editing.pending === `ir:${playerId}`;
  const [text, busy] = irName ? ['Swap to IR', 'Swapping…'] : ['Move to IR', 'Moving…'];
  // The name starts with the visible text (WCAG 2.5.3), so speech input and the pending text both work.
  return (
    <button type="button" className="btn btn--ghost btn--sm" disabled={editing.isDisabled} onClick={() => editing.onIr(playerId)}>
      {isPending ? busy : text}{' '}<span className="sr-only">{name}{irName ? `, activating ${irName}` : ''}</span>
    </button>
  );
}

function DropButton({ playerId, name, editing }: { playerId: number; name: string; editing: RosterEditing }) {
  return (
    <ConfirmButton label={editing.pending === `drop:${playerId}` ? 'Dropping…' : 'Drop'} confirmLabel="Yes, drop"
      subject={name} disabled={editing.isDisabled} onConfirm={() => editing.onDrop(playerId)} />
  );
}

function Actions({ spot, editing, irName }: { spot: LineupSpot; editing: RosterEditing; irName: string | undefined }) {
  const { source, pending, isDisabled, onMove } = editing;
  const move = moveButton(spot, source);
  const player = spot.row?.player;
  return (
    <td className="replay-roster__actions">
      {move && !editing.isDropOnly && (
        <button type="button" className="btn btn--ghost btn--sm" aria-label={move.label} aria-pressed={move.pressed}
          disabled={isDisabled} onClick={() => onMove(spot)}>
          {pending === `move:${spot.key}` ? 'Saving…' : move.text}
        </button>
      )}
      {player && !source && !editing.isDropOnly && canGoOnIr(player.injury) && <IrButton name={player.name} playerId={player.id} irName={irName} editing={editing} />}
      {player && !source && <TaxiPlaceButton player={player} taxi={editing.taxi} />}
      {player && !source && <DropButton key={player.id} playerId={player.id} name={player.name} editing={editing} />}
    </td>
  );
}

/** The seven columns after Slot, the same for every row. */
function PlayerCells({ row, openPlayer }: { row: ReplayPlayerRow; openPlayer: ((playerId: number) => void) | undefined }) {
  return (
    <>
      {/* The Opp column carries the opponent and the bye, so the cell only adds the tag, Out and Trade-locked. */}
      <td className="td--player"><ReplayPlayerCell player={row.player} info={{ out: row.out, trade_locked: row.trade_locked, buzz: row.buzz }} onOpen={openPlayer} /></td>
      <td className="replay-roster__opp">
        {row.opponent ?? EMPTY_VALUE}{row.defense && ' '}<DefenseChip rating={row.defense} position={row.player.position} />
      </td>
      <td className="num">{formatPoints(row.projection)}</td>
      <td className="num">{formatPoints(row.points)}</td>
      <td className="num">{row.games > 0 ? formatPoints(row.ppg) : EMPTY_VALUE}</td>
      <td className="num">{formatPoints(row.ros_ppg)}</td>
      <td className="num">{formatInteger(row.value)}</td>
    </>
  );
}

/** `openPlayer` undefined: the name is plain text (a row dimmed during a move). */
function rowCells(row: ReplayPlayerRow | null | undefined, openPlayer: ((playerId: number) => void) | undefined) {
  return row ? <PlayerCells row={row} openPlayer={openPlayer} /> : <td className="muted" colSpan={7}>Empty</td>;
}

interface SpotRowProps {
  spot: LineupSpot;
  openPlayer: (playerId: number) => void;
  editing?: RosterEditing;
  irName: string | undefined;
}

function SpotRow({ spot, openPlayer, editing, irName }: SpotRowProps) {
  const { row } = spot;
  const state = spotState(editing?.source ?? null, spot);
  const moving = editing?.isDropOnly ? undefined : editing;          // nothing to drag in a cut-down
  const className = [state ? `replay-roster__row--${state}` : '', moving && row && !moving.isDisabled ? 'replay-roster__row--grab' : '',
    row?.starting && (row.bye || row.out || row.player.injury) ? 'replay-roster__row--warn' : ''].filter(Boolean).join(' ');
  return (
    <tr className={className || undefined} {...lineupDragProps(spot, moving)}>
      <td className="td--pos"><span className="replay-slot">{slotLabel(spot.slot)}</span></td>
      {rowCells(row, state === 'dim' ? undefined : openPlayer)}
      {editing && <Actions spot={spot} editing={editing} irName={irName} />}
    </tr>
  );
}

/** The IR slot: its player (Activate, Drop; no lineup move, he can't start) or Empty. */
function IrRow({ row, openPlayer, editing }: { row: ReplayPlayerRow | undefined; openPlayer: (playerId: number) => void; editing?: RosterEditing }) {
  const player = row?.player;
  return (
    <tr className={editing?.source ? 'replay-roster__row--dim' : undefined}>
      <td className="td--pos"><span className="replay-slot">IR</span></td>
      {rowCells(row, editing?.source ? undefined : openPlayer)}
      {editing && (
        <td className="replay-roster__actions">
          {player && !editing.source && (
            <>
              {!editing.isDropOnly && (
                <button type="button" className="btn btn--ghost btn--sm" disabled={editing.isDisabled} onClick={() => editing.onActivate(player.id)}>
                  {editing.pending === `activate:${player.id}` ? 'Activating…' : 'Activate'}{' '}<span className="sr-only">{player.name}</span>
                </button>
              )}
              <DropButton key={player.id} playerId={player.id} name={player.name} editing={editing} />
            </>
          )}
        </td>
      )}
    </tr>
  );
}

/** Yahoo-style roster: starters in slot order with their total, then the bench, then the IR slot (current week). */
export function TeamRosterTable({ team, spots, openPlayer, editing, showIr = false, taxiSpots = 0, irSlots = 1 }: TeamRosterTableProps) {
  const starters = spots.filter((spot) => spot.slot !== 'BN');
  const bench = spots.filter((spot) => spot.slot === 'BN');
  // "Swap to IR" only once every spot is taken (then with the first IR player); a free spot just takes him
  const irName = team.ir.length >= irSlots ? team.ir[0]?.player.name : undefined;
  const row = (spot: LineupSpot) => <SpotRow key={spot.key} spot={spot} openPlayer={openPlayer} editing={editing} irName={irName} />;
  return (
    <div className="table-wrap">
      <table className="data-table data-table--compact replay-roster">
        <caption className="sr-only">{team.team.name} roster, week {team.week}</caption>
        <thead>
          <tr>
            <th scope="col">Slot</th>
            <th scope="col">Player</th>
            <th scope="col">Opp</th>
            <th scope="col" className="num">Proj</th>
            <th scope="col" className="num">Pts</th>
            <th scope="col" className="num" title="Points per game played before this week">PPG</th>
            <th scope="col" className="num" title="Expected points a game from here on, if healthy">ROS</th>
            <th scope="col" className="num" title="What he counts for in a trade">Value</th>
            {editing && <th scope="col">Actions</th>}
          </tr>
        </thead>
        <tbody>
          {starters.map(row)}
          <tr className="replay-roster__total">
            <th scope="row" colSpan={3}>Starters total</th>
            <td className="num">{formatPoints(team.projected_total)}</td>
            <td className="num">{formatPoints(team.actual_total)}</td>
            <td colSpan={editing ? 4 : 3} />
          </tr>
        </tbody>
        {bench.length > 0 && (
          <tbody>
            {bench.map(row)}
            {team.bench_total !== null && (
              <tr className="replay-roster__total replay-roster__total--bench">
                <th scope="row" colSpan={4}>Bench total</th>
                <td className="num">{formatPoints(team.bench_total)}</td>
                <td colSpan={editing ? 4 : 3} />
              </tr>
            )}
          </tbody>
        )}
        {showIr && (
          <tbody>
            {Array.from({ length: Math.max(irSlots, team.ir.length) }, (_, index) => (
              <IrRow key={team.ir[index]?.player.id ?? `open-${index}`} row={team.ir[index]} openPlayer={openPlayer} editing={editing} />
            ))}
          </tbody>
        )}
        {showIr && taxiSpots > 0 && (
          <TaxiRows rows={team.taxi ?? []} spots={taxiSpots} hasActions={!!editing} taxi={editing?.taxi} isMoving={!!editing?.source}
            renderCells={(taxiRow) => rowCells(taxiRow, editing?.source ? undefined : openPlayer)}
            renderDrop={(player) => editing && <DropButton key={player.id} playerId={player.id} name={player.name} editing={editing} />} />
        )}
      </table>
    </div>
  );
}
