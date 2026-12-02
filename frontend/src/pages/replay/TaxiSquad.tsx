/**
 * Replay League: the taxi squad on My Team (dynasty leagues; backend/services/replay_taxi.py).
 *
 * Rookies and second-year players can be moved off the active roster onto the taxi squad, which frees their roster
 * spot; they never start. A taxi player can be activated (a full roster picks a drop, as an IR activation does) or
 * dropped. On a full taxi squad an eligible player swaps with a taxi player (asking which, when there are several).
 * A taxi player past his second season blocks adds, claims and trades until he is activated or dropped.
 *
 * Pieces: TaxiRows (the squad's rows under the IR slot), TaxiPlaceButton (on an eligible active player's row),
 * useTaxiMoves (the actions, the drop chooser and the swap chooser), TaxiBlockedNotice (+ taxiBlockedText).
 */
import { useState, type FormEvent, type ReactNode } from 'react';
import { replayTaxiActivate, replayTaxiPlace } from '../../api/replay';
import type { ReplayPlayerRef, ReplayPlayerRow, ReplaySummary, ReplayTeam } from '../../api/types';
import { formatInteger } from '../../lib/format';
import { Chooser, DIALOG_KEY } from './PlayersDropDialog';
import { EDIT_PHASES, ReplayDrawer, ReplayPlayerCell, type KeyedAct } from './shared';

/** What the roster table needs to show the taxi controls (passed only when the user may change the roster). */
export interface TaxiEditing {
  /** Active players who may go on the taxi squad now. */
  eligible: readonly number[];
  /** The taxi players a move onto a full squad swaps with; empty while a spot is free (then it is a plain move). */
  swapWith: readonly ReplayPlayerRef[];
  pending: string | null;
  isDisabled: boolean;
  onPlace: (player: ReplayPlayerRef) => void;
  onActivate: (player: ReplayPlayerRef) => void;
}

/** "Move to taxi" on an eligible active player's row while a taxi spot is open; "Swap to taxi" when the squad is full. */
export function TaxiPlaceButton({ player, taxi }: { player: ReplayPlayerRef; taxi: TaxiEditing | undefined }) {
  if (!taxi || !taxi.eligible.includes(player.id)) return null;
  const [text, busy] = taxi.swapWith.length ? ['Swap to taxi', 'Swapping…'] : ['Move to taxi', 'Moving…'];
  const only = taxi.swapWith.length === 1 ? taxi.swapWith[0] : undefined;
  // The name starts with the visible text (WCAG 2.5.3), as IrButton's does.
  return (
    <button type="button" className="btn btn--ghost btn--sm" disabled={taxi.isDisabled} title={only ? `Swaps with ${only.name}, who comes off the taxi squad` : undefined} onClick={() => taxi.onPlace(player)}>
      {taxi.pending === `taxi:${player.id}` ? busy : text}{' '}<span className="sr-only">{player.name}{only ? `, activating ${only.name}` : ''}</span>
    </button>
  );
}

interface SwapChooserProps {
  /** The player going down to the taxi squad. */
  player: ReplayPlayerRef;
  rows: readonly ReplayPlayerRow[];
  moves: KeyedAct;
  onConfirm: (up: ReplayPlayerRef) => void;
  onClose: () => void;
}

/** Which taxi player comes up when the squad is full (the drop chooser's pattern). */
function SwapChooser({ player, rows, moves, onConfirm, onClose }: SwapChooserProps) {
  const [picked, setPicked] = useState<number | null>(null);
  const error = moves.errorFor(DIALOG_KEY);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const up = rows.find((row) => row.player.id === picked)?.player;
    if (up) onConfirm(up);
  };
  return (
    <form onSubmit={submit}>
      <fieldset className="fieldset">
        <legend className="section-title">Bring up who?</legend>
        <p className="hint">The taxi squad is full: pick who comes up to the active roster in {player.name}&apos;s place.</p>
        {rows.map((row) => (
          <label key={row.player.id} className="replay-drop__option">
            <input type="radio" name="replay-taxi-swap" checked={picked === row.player.id} onChange={() => setPicked(row.player.id)} />
            <ReplayPlayerCell player={row.player} info={row} />
            <span className="replay-drop__value">Value {formatInteger(row.value)}</span>
          </label>
        ))}
      </fieldset>
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="replay-drop__actions">
        <button type="submit" className="btn btn--primary" disabled={moves.isBusy || picked === null}>
          {moves.pendingKey === DIALOG_KEY ? 'Swapping…' : 'Swap'}
        </button>
        <button type="button" className="btn btn--ghost" onClick={onClose}>Cancel</button>
      </div>
    </form>
  );
}

interface TaxiRowsProps {
  rows: readonly ReplayPlayerRow[];
  /** The league's taxi spots: the open ones show as Empty. */
  spots: number;
  /** The seven player columns of a row, or the Empty cell (undefined). */
  renderCells: (row: ReplayPlayerRow | undefined) => ReactNode;
  /** The Drop button of a taxi player (the table's own, with its confirm step). */
  renderDrop: (player: ReplayPlayerRef) => ReactNode;
  /** Whether the table has its Actions column. */
  hasActions: boolean;
  taxi?: TaxiEditing;
  /** A lineup move is in progress: the taxi rows are dimmed and have no buttons. */
  isMoving?: boolean;
}

/** The taxi squad, one row per spot: its player (Activate, Drop; never a lineup move) or Empty. */
export function TaxiRows({ rows, spots, renderCells, renderDrop, hasActions, taxi, isMoving = false }: TaxiRowsProps) {
  const lines = Array.from({ length: Math.max(spots, rows.length) }, (_, index) => rows[index]);
  return (
    <tbody aria-label="Taxi squad">
      {lines.map((row, index) => (
        <tr key={row?.player.id ?? `empty-${index}`} className={isMoving ? 'replay-roster__row--dim' : undefined}>
          <td className="td--pos"><span className="replay-slot" title="Taxi squad: never starts, doesn't count against the roster limit">TAXI</span></td>
          {renderCells(row)}
          {hasActions && (
            <td className="replay-roster__actions">
              {row && taxi && !isMoving && (
                <>
                  <button type="button" className="btn btn--ghost btn--sm" disabled={taxi.isDisabled} onClick={() => taxi.onActivate(row.player)}>
                    {taxi.pending === `promote:${row.player.id}` ? 'Activating…' : 'Activate'}{' '}<span className="sr-only">{row.player.name}</span>
                  </button>
                  {renderDrop(row.player)}
                </>
              )}
            </td>
          )}
        </tr>
      ))}
    </tbody>
  );
}

/** The user's taxi players past their second season block adds, claims and trades; null when nothing is blocked. */
export function taxiBlockedText(game: ReplaySummary): string | null {
  const blocked = game.taxi_blocked ?? [];
  if (blocked.length === 0 || !(EDIT_PHASES.includes(game.phase) || game.phase === 'cutdown')) return null;
  const many = blocked.length > 1;
  return `Activate ${blocked.map((player) => player.name).join(' and ')} from the taxi squad to add, claim or trade: `
    + (many ? 'they are no longer rookies or second-year players (or drop them).'
      : 'he is no longer a rookie or second-year player (or drop him).');
}

/** Why no row offers "Move to taxi": nobody on the roster is a rookie or second-year player (replay_taxi.eligible). */
export function TaxiNoneEligible({ taxi }: { taxi: TaxiEditing | undefined }) {
  if (!taxi || taxi.eligible.length > 0) return null;
  return <p className="hint">No one on your active roster can go on the taxi squad: only rookies and second-year players can.</p>;
}

export function TaxiBlockedNotice({ game }: { game: ReplaySummary }) {
  const text = taxiBlockedText(game);
  return text ? <p className="notice" role="status">{text}</p> : null;
}

interface TaxiMovesOptions {
  game: ReplaySummary;
  team: ReplayTeam;
  moves: KeyedAct;
  /** Runs one action under its key (clearing the last status line); resolves to its answer when it went through. */
  send: KeyedAct['send'];
  /** Says what an action did, on the roster's status line. */
  onDone: (text: string) => void;
  isDisabled: boolean;
  /** The user may change this roster now. */
  canEdit: boolean;
}

/** The taxi actions for My Team: `taxi` for the table (undefined without a taxi squad or edit rights) and the
 * `drawer`: the drop chooser an activation onto a full roster opens, or the swap chooser of a full taxi squad. */
export function useTaxiMoves({ game, team, moves, send, onDone, isDisabled, canEdit }: TaxiMovesOptions): { taxi: TaxiEditing | undefined; drawer: ReactNode } {
  const [activating, setActivating] = useState<ReplayPlayerRef | null>(null);
  const spots = game.settings.taxi ?? 0;
  const [swapping, setSwapping] = useState<ReplayPlayerRef | null>(null);
  const rows = team.taxi ?? [];
  const swapWith = rows.length >= spots ? rows.map((row) => row.player) : [];

  const place = async (player: ReplayPlayerRef) => {
    if (swapWith.length > 1) return setSwapping(player);
    const up: ReplayPlayerRef | undefined = swapWith[0];
    // swap undefined (a free spot) is left out of the JSON body
    const sent = await send(`taxi:${player.id}`, () => replayTaxiPlace(game.id, player.id, { swap: up?.id, week: game.week }));
    if (sent) onDone(up ? `Moved ${player.name} to the taxi squad and activated ${up.name}.` : `Moved ${player.name} to the taxi squad.`);
  };

  const swap = async (up: ReplayPlayerRef) => {
    if (!swapping) return;
    if (!await send(DIALOG_KEY, () => replayTaxiPlace(game.id, swapping.id, { swap: up.id, week: game.week }))) return;
    setSwapping(null);
    onDone(`Moved ${swapping.name} to the taxi squad and activated ${up.name}.`);
  };

  const activate = async (player: ReplayPlayerRef) => {
    // In the cut-down the roster is over the limit anyway: an activation adds one to the players to cut, no drop.
    if (game.phase !== 'cutdown' && team.results.length >= game.settings.roster_size) return setActivating(player);
    if (await send(`promote:${player.id}`, () => replayTaxiActivate(game.id, player.id, { week: game.week }))) onDone(`Activated ${player.name}.`);
  };

  const activateAndDrop = async (drop: ReplayPlayerRef | null) => {
    if (!activating || !drop) return;
    if (!await send(DIALOG_KEY, () => replayTaxiActivate(game.id, activating.id, { drop: drop.id, week: game.week }))) return;
    setActivating(null);
    onDone(`Activated ${activating.name}, dropping ${drop.name}.`);
  };

  const taxi: TaxiEditing | undefined = canEdit && spots > 0 ? {
    eligible: team.taxi_eligible ?? [], swapWith, pending: moves.pendingKey, isDisabled,
    onPlace: (player) => void place(player), onActivate: (player) => void activate(player),
  } : undefined;
  const drawer = swapping ? (
    <ReplayDrawer eyebrow="Taxi squad" title={`Swap ${swapping.name} to the taxi squad`} onClose={() => setSwapping(null)}>
      <SwapChooser player={swapping} rows={rows} moves={moves} onConfirm={(up) => void swap(up)} onClose={() => setSwapping(null)} />
    </ReplayDrawer>
  ) : activating && (
    <ReplayDrawer eyebrow="Taxi squad" title={`Activate ${activating.name}`} onClose={() => setActivating(null)}>
      <Chooser target={{ row: { player: activating }, kind: 'activate' }} game={game} roster={team} earlierNoDrop={0} moves={moves}
        onConfirm={(choice) => void activateAndDrop(choice)} onClose={() => setActivating(null)} />
    </ReplayDrawer>
  );
  return { taxi, drawer };
}
