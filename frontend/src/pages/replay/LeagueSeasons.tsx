import { getReplayHistory } from '../../api/replay';
import { AsyncView } from '../../components/AsyncView';
import { TableSkeleton } from '../../components/StatusViews';
import { useAsync } from '../../hooks/useAsync';
import { EMPTY_VALUE } from '../../lib/format';
import { TeamBadge } from './gameUi';
import { formatPoints, formatRecord, ordinal, type ReplayViewProps } from './shared';

/** A dynasty or keeper league's finished seasons, newest first: the champion and the user's own line. */
export function LeagueSeasons({ game, version }: ReplayViewProps) {
  const history = useAsync((signal) => getReplayHistory(game.id, signal), [game.id, version]);
  return (
    <AsyncView state={history} loading={<TableSkeleton rows={game.seasons_played} columns={5} label="Loading past seasons…" />}
      errorTitle="Couldn't load past seasons" isEmpty={(data) => data.results.length === 0} empty={<p className="hint">No season is finished yet.</p>}>
      {(data) => (
        <div className="table-wrap">
          <table className="data-table">
            <caption className="sr-only">Past seasons</caption>
            <thead>
              <tr>
                <th scope="col" className="num">Season</th>
                <th scope="col">Champion</th>
                <th scope="col" className="num">Your place</th>
                <th scope="col">Your record</th>
                <th scope="col" className="num">Points for</th>
              </tr>
            </thead>
            <tbody>
              {data.results.map((row) => (
                <tr key={row.season} className={row.champion?.is_user ? 'row--mine' : undefined}>
                  <th scope="row" className="num">{row.season}</th>
                  <td>{row.champion ? <TeamBadge team={row.champion} /> : EMPTY_VALUE}</td>
                  <td className="num">{ordinal(row.place)}</td>
                  <td>{formatRecord(row)}</td>
                  <td className="num">{formatPoints(row.points_for)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </AsyncView>
  );
}
