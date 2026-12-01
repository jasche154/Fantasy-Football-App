import { useState, type FormEvent } from 'react';
import { getReplayKeepers, setReplayKeepers } from '../../api/replay';
import type { ReplayKeepers } from '../../api/types';
import { AsyncView } from '../../components/AsyncView';
import { TableSkeleton } from '../../components/StatusViews';
import { useAsync } from '../../hooks/useAsync';
import { EMPTY_VALUE, formatInteger, pluralize } from '../../lib/format';
import { formatPoints, ReplayPlayerCell, type ReplayViewProps } from './shared';

const COST_NOTES = {
  free: 'Your keepers use up your first rounds: keep 2 and your first two picks in the draft are gone.',
  round: 'A keeper costs the round he was drafted in, one round earlier each year you keep him. Two keepers at the same round: the second costs the round before.',
};

interface KeepersFormProps extends Pick<ReplayViewProps, 'game' | 'act' | 'isBusy' | 'openPlayer'> {
  keepers: ReplayKeepers;
}

/** The roster with a Keep box on each row; the server's `kept` rows start ticked. */
function KeepersForm({ keepers, game, act, isBusy, openPlayer }: KeepersFormProps) {
  const [chosen, setChosen] = useState(() => new Set(keepers.results.filter((row) => row.kept).map((row) => row.player.id)));
  const { limit, cost } = keepers;
  const isOver = chosen.size > limit;
  const showCost = cost === 'round';
  const toggle = (playerId: number, isKept: boolean) => {
    const next = new Set(chosen);
    if (isKept) next.add(playerId);
    else next.delete(playerId);
    setChosen(next);
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (isOver || isBusy) return;
    // In roster order, so the request does not depend on the order the boxes were ticked.
    const ids = keepers.results.map((row) => row.player.id).filter((id) => chosen.has(id));
    void act(() => setReplayKeepers(game.id, ids));
  };
  const submitLabel = chosen.size === 0 ? 'Keep no one and start the draft' : `Keep ${pluralize(chosen.size, 'player')} and start the draft`;
  return (
    <form className="replay-keepers" onSubmit={submit}>
      <h2 className="replay-keepers__title">Choose your keepers</h2>
      <p className="hint">
        Keep up to {limit}. Everyone you don&apos;t keep is released before the {game.season} draft. {COST_NOTES[cost]}
      </p>
      <div className="table-wrap">
        <table className="data-table data-table--compact">
          <caption className="sr-only">Your roster: choose up to {limit} keepers</caption>
          <thead>
            <tr>
              <th scope="col">Keep</th>
              <th scope="col">Player</th>
              <th scope="col" className="num" title="Points per game last season">PPG</th>
              <th scope="col" className="num" title="Expected points a game from here on, if healthy">ROS</th>
              <th scope="col" className="num" title="What he counts for in a trade">Value</th>
              {showCost && <th scope="col" className="num" title="The draft round he costs">Cost</th>}
            </tr>
          </thead>
          <tbody>
            {keepers.results.map((row) => (
              <tr key={row.player.id} className={chosen.has(row.player.id) ? 'row--mine' : undefined}>
                <td>
                  <input type="checkbox" aria-label={`Keep ${row.player.name}`} checked={chosen.has(row.player.id)}
                    onChange={(event) => toggle(row.player.id, event.target.checked)} />
                </td>
                <td className="td--player"><ReplayPlayerCell player={row.player} info={{ buzz: row.buzz }} onOpen={openPlayer} /></td>
                <td className="num">{row.games > 0 ? formatPoints(row.ppg) : EMPTY_VALUE}</td>
                <td className="num">{formatPoints(row.ros_ppg)}</td>
                <td className="num">{formatInteger(row.value)}</td>
                {showCost && <td className="num">{row.cost_round === null ? EMPTY_VALUE : `Round ${row.cost_round}`}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="replay-keepers__footer">
        <p role="status" className={isOver ? 'error-text' : 'hint'}>
          {chosen.size} of {limit} kept{isOver && `: untick ${pluralize(chosen.size - limit, 'player')}`}
        </p>
        <button type="submit" className="btn btn--primary" disabled={isOver} aria-disabled={isBusy}>
          {isBusy ? 'Saving your keepers…' : submitLabel}
        </button>
      </div>
    </form>
  );
}

/** Keeper leagues between seasons: the user's roster from GET keepers, then POST the ones kept; the keeper draft follows. */
export function KeepersView({ game, version, act, isBusy, openPlayer }: ReplayViewProps) {
  const keepers = useAsync((signal) => getReplayKeepers(game.id, signal), [game.id, version]);
  return (
    <AsyncView state={keepers} loading={<TableSkeleton rows={10} columns={5} label="Loading your roster…" />} errorTitle="Couldn't load your roster">
      {(data) => <KeepersForm keepers={data} game={game} act={act} isBusy={isBusy} openPlayer={openPlayer} />}
    </AsyncView>
  );
}
