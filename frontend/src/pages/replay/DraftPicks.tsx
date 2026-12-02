import { useState } from 'react';
import type { ReplayDraft, ReplayDraftPick, ReplayDraftSlot, ReplayPosition, ReplaySettings } from '../../api/types';
import { Card } from '../../components/Card';
import { ReplayPlayerCell, ReplayPositionChip } from './shared';
import { slotLabel, STARTING_SLOTS } from './teamLineup';

const POSITIONS: readonly ReplayPosition[] = ['QB', 'RB', 'WR', 'TE', 'K', 'DST'];

interface DraftRosterProps {
  roster: ReplayDraft['roster'];
  /** A rookie or keeper draft: the roster is the whole team, not this draft's picks. */
  isOffseason?: boolean;
  settings: ReplaySettings;
  openPlayer: (playerId: number) => void;
}

/** The user's picks by position, each against how many of that position start. */
export function DraftRoster({ roster, settings, isOffseason = false, openPlayer }: DraftRosterProps) {
  const drafted = POSITIONS.reduce((count, position) => count + roster[position].length, 0);
  const lineup = STARTING_SLOTS.filter((slot) => (settings.starters[slot] ?? 0) > 0)
    .map((slot) => `${settings.starters[slot]} ${slotLabel(slot)}`).join(', ');
  return (
    <Card title="My roster" eyebrow={isOffseason ? `${drafted} player${drafted === 1 ? '' : 's'} on your team` : `${drafted} of ${settings.roster_size} picks made`}>
      <dl className="replay-draft__roster">
        {POSITIONS.map((position) => (
          <div key={position}>
            <dt>
              <ReplayPositionChip position={position} /> {roster[position].length} drafted
              <span className="replay-draft__starts"> · {settings.starters[position] ?? 0} start</span>
            </dt>
            {roster[position].length === 0 && <dd className="muted">None yet</dd>}
            {roster[position].map((player) => (
              <dd key={player.id}>
                <button type="button" className="replay-player__name" onClick={() => openPlayer(player.id)}>{player.name}</button>
                {player.team && <span className="player-cell__team"> {player.team}</span>}
              </dd>
            ))}
          </div>
        ))}
      </dl>
      <p className="hint">Lineup: {lineup} and {settings.bench} bench spots.</p>
    </Card>
  );
}

/** "3.05": round 3, the 5th pick of that round. `teams` 0: a keeper draft, where a team skips the rounds its
 * keepers cost, so a round has no fixed number of picks and only the round is shown. */
function pickLabel(pick: ReplayDraftPick, teams: number): string {
  return teams ? `${pick.round}.${String(pick.overall - (pick.round - 1) * teams).padStart(2, '0')}` : `${pick.round}`;
}

function PickLog({ draft, openPlayer, hasEvenRounds = true }: DraftPicksProps) {
  if (draft.picks.length === 0) return <p className="hint">No picks yet.</p>;
  return (
    <div className="table-wrap replay-draft__scroll">
      <table className="data-table data-table--compact">
        <caption className="sr-only">Picks so far, most recent first</caption>
        <thead>
          <tr>
            <th scope="col" className="num">Rd</th>
            <th scope="col" className="num">Pick</th>
            <th scope="col">Team</th>
            <th scope="col">Player</th>
          </tr>
        </thead>
        <tbody>
          {[...draft.picks].reverse().map((pick) => (
            <tr key={pick.overall} className={pick.team.is_user ? 'row--mine replay-draft__mine' : undefined}>
              <td className="num">{pick.round}</td>
              <td className="num">{pickLabel(pick, hasEvenRounds ? draft.order.length : 0)}</td>
              <td>{pick.team.name}{pick.team.is_user && <> <span className="sr-only">(you)</span></>}</td>
              <td className="td--player"><ReplayPlayerCell player={pick.player} onOpen={openPlayer} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "3.05" of a rookie draft's slot (the order is the same every round). */
function draftSlotLabel(slot: ReplayDraftSlot, teams: number): string {
  return `${slot.round}.${String(slot.overall - (slot.round - 1) * teams).padStart(2, '0')}`;
}

/** A rookie draft: the user's picks still to make, a traded one with the team it came from. */
export function UpcomingPicks({ draft }: { draft: ReplayDraft }) {
  const made = draft.picks.length;
  const mine = (draft.slots ?? []).filter((slot) => slot.overall > made && slot.team.is_user);
  if (!draft.slots?.length) return null;
  const text = mine.map((slot) => `${draftSlotLabel(slot, draft.order.length)}${slot.original_team.is_user ? '' : ` (via ${slot.original_team.name})`}`);
  return <p className="hint">{mine.length > 0 ? `Your picks: ${text.join(', ')}.` : 'You have no picks left in this draft.'}</p>;
}

/** Teams across (in first-round order), rounds down; each cell is the pick of that team's place in that round (in a
 * rookie draft whoever owns it now makes it). */
function PickGrid({ draft, openPlayer, hasEvenRounds = true }: DraftPicksProps) {
  const original = new Map((draft.slots ?? []).map((slot) => [slot.overall, slot.original_team.team_id]));
  const column = (overall: number, teamId: number) => original.get(overall) ?? teamId;
  const taken = new Map(draft.picks.map((pick) => [`${pick.round}:${column(pick.overall, pick.team.team_id)}`, pick]));
  const clockColumn = draft.overall !== null ? column(draft.overall, draft.on_the_clock ?? 0) : null;
  const rounds = Array.from({ length: draft.rounds }, (_, index) => index + 1);
  return (
    <div className="table-wrap replay-draft__scroll">
      <table className="data-table data-table--compact replay-draft__grid">
        <caption className="sr-only">Draft grid: teams across, rounds down</caption>
        <thead>
          <tr>
            <th scope="col" className="num">Rd</th>
            {draft.order.map((team) => (
              <th key={team.team_id} scope="col" className={team.is_user ? 'replay-draft__mine' : undefined}>
                {team.name}{team.is_user && ' (you)'}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rounds.map((round) => (
            <tr key={round}>
              <th scope="row" className="num">{round}</th>
              {draft.order.map((team) => {
                const pick = taken.get(`${round}:${team.team_id}`);
                const isNext = round === draft.round && team.team_id === clockColumn;
                return (
                  <td key={team.team_id} className={team.is_user ? 'replay-draft__mine' : undefined}>
                    {pick && (
                      <>
                        <button type="button" className="replay-player__name" onClick={() => openPlayer(pick.player.id)}>{pick.player.name}</button>
                        <span className="replay-draft__cell-meta">
                          {pickLabel(pick, hasEvenRounds ? draft.order.length : 0)} · {pick.player.position}
                          {pick.team.team_id !== team.team_id && ` · by ${pick.team.name}`}
                        </span>
                      </>
                    )}
                    {!pick && isNext && <span className="status-badge status-badge--ok">On the clock</span>}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface DraftPicksProps {
  draft: ReplayDraft;
  openPlayer: (playerId: number) => void;
  /** Every team picks once a round: false in a keeper draft. */
  hasEvenRounds?: boolean;
}

/** Every pick made so far: a log (most recent first) or the snake grid. */
export function DraftPicks({ draft, openPlayer, hasEvenRounds = true }: DraftPicksProps) {
  const [isGrid, setIsGrid] = useState(false);
  const toggle = (
    <div className="segmented" role="group" aria-label="Show picks as">
      {[false, true].map((grid) => (
        <button key={String(grid)} type="button" aria-pressed={grid === isGrid} onClick={() => setIsGrid(grid)}
          className={`segmented__option${grid === isGrid ? ' is-active' : ''}`}>
          {grid ? 'Grid' : 'Log'}
        </button>
      ))}
    </div>
  );
  return (
    <Card title="Picks" eyebrow={`${draft.picks.length} of ${draft.total_picks} made`} actions={toggle}>
      {isGrid ? <PickGrid draft={draft} openPlayer={openPlayer} hasEvenRounds={hasEvenRounds} />
        : <PickLog draft={draft} openPlayer={openPlayer} hasEvenRounds={hasEvenRounds} />}
    </Card>
  );
}
