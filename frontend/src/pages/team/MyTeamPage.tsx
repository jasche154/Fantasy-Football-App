import { useCallback, useState } from 'react';
import { getMyTeam, getRosterNews, syncMyLeague } from '../../api/data';
import type { MyTeamResponse, MyTeamRosterRow, NewsResponse, PlayerSummary } from '../../api/types';
import { AsyncView } from '../../components/AsyncView';
import { PageHeader } from '../../components/Card';
import { FlagChips, StatusBadge } from '../../components/FlagChips';
import { NewsList } from '../../components/NewsList';
import { PlayerLink } from '../../components/PlayerLink';
import { NewsButton, NewsPanel } from '../../components/PlayerNews';
import { SelectField } from '../../components/SelectField';
import { EmptyState, TableSkeleton } from '../../components/StatusViews';
import { useAsync, type AsyncResult } from '../../hooks/useAsync';
import { useDocumentTitle } from '../../hooks/useDocumentTitle';
import { EMPTY_VALUE, formatNumber } from '../../lib/format';
import { loadSeen, markSeen, newsState, type SeenNews } from '../../lib/newsSeen';
import { buildHash, paths } from '../../router/routes';
import { useMyLeague } from '../../state/useMyLeague';
import { BriefingCard } from './BriefingCard';
import { LeagueView } from './LeagueView';
import { PlayoffsView } from './PlayoffsView';
import { StreamingView } from './StreamingView';
import { TradesView } from './TradesView';
import { WaiversView } from './WaiversView';

type View = 'lineup' | 'waivers' | 'trades' | 'streaming' | 'playoffs' | 'league';
const VIEWS: readonly { value: View; label: string }[] = [
  { value: 'lineup', label: 'Lineup' },
  { value: 'waivers', label: 'Waivers' },
  { value: 'trades', label: 'Trades' },
  { value: 'streaming', label: 'Streaming' },
  { value: 'playoffs', label: 'Playoffs' },
  { value: 'league', label: 'League' },
];
const SCORING_LABELS: Record<string, string> = { ppr: 'PPR', half: 'Half PPR', std: 'Standard' };

function ViewToggle({ value, onChange }: { value: View; onChange: (view: View) => void }) {
  return (
    <div className="segmented" role="group" aria-label="View">
      {VIEWS.map((option) => (
        <button key={option.value} type="button" aria-pressed={option.value === value}
          className={`segmented__option${option.value === value ? ' is-active' : ''}`} onClick={() => onChange(option.value)}>
          {option.label}
        </button>
      ))}
    </div>
  );
}

interface NewsMarks {
  latest: Readonly<Record<string, string>>;
  seen: SeenNews;
  open: (player: PlayerSummary) => void;
}

function RosterTable({ rows, caption, news }: { rows: readonly MyTeamRosterRow[]; caption: string; news: NewsMarks }) {
  return (
    <div className="table-wrap">
      <table className="data-table">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Slot</th>
            <th scope="col">Player</th>
            <th scope="col">Matchup</th>
            <th scope="col" className="num" title="This week's projection, with the 10th-90th percentile range">Proj</th>
            <th scope="col" className="num" title="Points scored, once his game is final">Actual</th>
            <th scope="col" className="num" title="Rest-of-season points per game">ROS PPG</th>
            <th scope="col" title="Rest-of-season positional rank">ROS rank</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const week = row.week;
            const shouldStart = !row.starting && row.in_best_lineup;
            const shouldSit = row.starting && !row.in_best_lineup;
            return (
              <tr key={row.player.id} className={shouldStart ? 'row--promote' : shouldSit ? 'row--demote' : undefined}>
                <td className="td--pos">{row.slot}</td>
                <td className="td--player">
                  <PlayerLink player={row.player} />
                  <NewsButton player={row.player} onOpen={news.open}
                    state={newsState(news.latest[String(row.player.id)], news.seen, row.player.id)} />
                  {week && <StatusBadge status={week.status} playProb={week.play_prob} />}
                  {row.locked && <span className="status-badge" title="His game has started: he can't be moved">Locked</span>}
                  {shouldStart && <span className="status-badge status-badge--ok">Start</span>}
                  {shouldSit && <span className="status-badge status-badge--out">Sit</span>}
                  {week && <FlagChips flags={week.flags} />}
                </td>
                <td>{week ? `${week.matchup.home ? 'vs' : '@'} ${week.matchup.opponent}` : 'No game / out'}</td>
                <td className="num">
                  {week ? <span className="value-pill">{formatNumber(week.projection)}</span> : EMPTY_VALUE}
                  {week && week.floor !== null && week.ceiling !== null && (
                    <span className="source-rank">{formatNumber(week.floor)}–{formatNumber(week.ceiling)}</span>
                  )}
                </td>
                <td className="num">{week?.actual != null ? formatNumber(week.actual) : EMPTY_VALUE}</td>
                <td className="num">{formatNumber(row.ros_ppg)}</td>
                <td>{row.pos_rank ?? EMPTY_VALUE}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function LineupView({ data }: { data: MyTeamResponse }) {
  const { lineup } = data;
  const starters = data.roster.filter((r) => r.starting);
  const bench = data.roster.filter((r) => !r.starting);
  const roster = useAsync((signal) => getRosterNews(data.league.id, signal), [data.league.id]);
  const [seen, setSeen] = useState<SeenNews>(loadSeen);
  const [reading, setReading] = useState<PlayerSummary | null>(null);
  const latest = roster.data?.latest ?? {};
  const open = useCallback((player: PlayerSummary) => {
    setReading(player);
    const newest = latest[String(player.id)];
    if (newest) setSeen((current) => markSeen(current, player.id, newest));
  }, [latest]);
  const close = useCallback(() => setReading(null), []);
  const marks: NewsMarks = { latest, seen, open };
  return (
    <>
      {(data.alerts ?? []).length > 0 && (
        <section className="lineup-alerts" aria-label="Game-day warnings">
          <ul>{(data.alerts ?? []).map((alert) => <li key={alert}>{alert}</li>)}</ul>
        </section>
      )}
      <section className="lineup-advice" aria-label="Lineup advice">
        {lineup.changes.length === 0 ? (
          <p className="lineup-advice__ok">Your lineup is already the best one this week ({formatNumber(lineup.current_total)} projected).</p>
        ) : (
          <>
            <p className="lineup-advice__summary">
              Best lineup projects <strong>{formatNumber(lineup.best_total)}</strong>, against{' '}
              {formatNumber(lineup.current_total)} for your current one.
            </p>
            <ul className="lineup-advice__list">
              {lineup.changes.map((change) => (
                <li key={change.start.id}>
                  Start <strong>{change.start.name}</strong> ({formatNumber(change.start_projection)}) at {change.slot}
                  {change.bench ? <> over <strong>{change.bench.name}</strong> ({formatNumber(change.bench_projection ?? 0)})</> : ' in the empty slot'}
                  {' '}<span className="lineup-advice__gain">+{formatNumber(change.gain)}</span>
                  {change.confidence === 'toss_up' && (
                    <span className="status-badge status-badge--missing" title="Under 1.5 points apart: the higher projection wins only about half the time">Toss-up</span>
                  )}
                  {change.confidence === 'lean' && (
                    <span className="status-badge" title="1.5-3 points apart: right about 58% of the time">Lean</span>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
      <h2 className="section-title">Starters</h2>
      <RosterTable rows={starters} caption="Starters" news={marks} />
      <h2 className="section-title">Bench and IR</h2>
      <RosterTable rows={bench} caption="Bench and injured reserve" news={marks} />
      <p className="hint">
        Kickers and team defenses get weekly projections only (no trade value or waiver advice). A highlighted news icon means news from the
        last 48 hours you haven't opened; click it for the player's latest notes.
      </p>
      <RosterNews news={roster} seen={seen} onPlayer={open} />
      {reading && <NewsPanel player={reading} onClose={close} />}
    </>
  );
}

interface RosterNewsProps {
  news: AsyncResult<NewsResponse>;
  seen: SeenNews;
  onPlayer: (player: PlayerSummary) => void;
}

const FEED_ITEMS = 8;

function RosterNews({ news, seen, onPlayer }: RosterNewsProps) {
  const openFromFeed = (player: { id: number; name: string }) => onPlayer({ id: player.id, name: player.name, position: null, team: null });
  return (
    <section aria-label="Roster news" className="roster-news">
      <h2 className="section-title">News feed</h2>
      <AsyncView state={news} loading={<TableSkeleton rows={3} columns={1} label="Loading news…" />}
        isEmpty={(d) => d.items.length === 0} empty={<EmptyState title="No recent news for your players." />}
        errorTitle="News is unavailable right now">
        {(d) => (
          <>
            <NewsList items={d.items.slice(0, FEED_ITEMS)} showPlayer onPlayer={openFromFeed}
              isNew={(item) => Boolean(item.player && item.published
                && newsState(item.published, seen, item.player.id) === 'new')} />
            <p className="hint attribution">News via Sleeper from FantasyPros and RotoWire.</p>
          </>
        )}
      </AsyncView>
    </section>
  );
}

export function MyTeamPage() {
  useDocumentTitle('My Team');
  const { leagues, league, choose } = useMyLeague();
  const [view, setView] = useState<View>('lineup');
  const [reload, setReload] = useState(0);
  const [syncing, setSyncing] = useState<string | null>(null);
  const team = useAsync((signal) => (league ? getMyTeam(league.id, signal) : Promise.resolve(null)), [league?.id, reload]);

  const sync = async () => {
    if (!league) return;
    setSyncing('Syncing from Yahoo…');
    try {
      const result = await syncMyLeague(league.id);
      setSyncing(`Synced ${result.roster_spots} roster spots from Yahoo.`);
      setReload((n) => n + 1);
    } catch {
      setSyncing("Couldn't reach Yahoo. Check the connection in Settings.");
    }
  };

  const options = (leagues.data?.leagues ?? []).map((l) => ({ value: l.id, label: `${l.name} · ${l.team ?? ''}` }));
  return (
    <>
      <PageHeader
        title={league?.team ?? 'My Team'}
        subtitle={league ? `${league.name} · ${league.teams ?? ''} teams · ${SCORING_LABELS[league.scoring] ?? league.scoring}` : 'Your imported Yahoo team'}
        actions={league && (
          <div className="weekly-controls">
            {options.length > 1 && <SelectField label="League" isInline value={league.id} options={options} onChange={(v) => choose(Number(v))} />}
            <ViewToggle value={view} onChange={setView} />
            <button type="button" className="btn btn--ghost btn--sm" onClick={sync} disabled={syncing === 'Syncing from Yahoo…'}>Sync from Yahoo</button>
          </div>
        )}
      />
      {syncing && <p className="hint" role="status">{syncing}</p>}
      <AsyncView state={leagues} loading={<TableSkeleton rows={4} columns={3} label="Loading your leagues…" />}
        isEmpty={(d) => d.leagues.length === 0}
        empty={<EmptyState title="No Yahoo league imported yet.">Connect Yahoo and import a league in <a href={buildHash(paths.settings)}>Settings</a>.</EmptyState>}>
        {() => league && (<>
          <BriefingCard key={`${league.id}-${reload}`} leagueId={league.id} onOpen={setView} />
          {view === 'lineup' ? (
            <AsyncView state={team} loading={<TableSkeleton rows={10} columns={6} label="Loading your roster…" />}
              isEmpty={(d) => !d || d.roster.length === 0} empty={<EmptyState title="Roster not imported yet." />}>
              {(data) => data && <LineupView data={data} />}
            </AsyncView>
          ) : view === 'waivers' ? <WaiversView league={league} /> : view === 'playoffs' ? <PlayoffsView league={league} />
            : view === 'league' ? <LeagueView league={league} /> : view === 'streaming' ? <StreamingView league={league} />
            : <TradesView league={league} />}
        </>)}
      </AsyncView>
      {league && <p className="hint attribution">Fantasy data provided by Yahoo Fantasy.</p>}
    </>
  );
}
