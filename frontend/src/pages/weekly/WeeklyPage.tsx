import { useEffect, useState } from 'react';
import { refreshWeeklySources } from '../../api/actions';
import { errorMessage } from '../../api/client';
import { getWeeklyRankings } from '../../api/data';
import type { WeeklyRankingsResponse } from '../../api/types';
import { AsyncView } from '../../components/AsyncView';
import { PageHeader } from '../../components/Card';
import { Icon } from '../../components/Icon';
import { countLabel, LiveStatus } from '../../components/LiveStatus';
import { PositionFilter } from '../../components/PositionFilter';
import { SelectField } from '../../components/SelectField';
import { EmptyState, TableSkeleton } from '../../components/StatusViews';
import { useAction } from '../../hooks/useAction';
import { useAsync } from '../../hooks/useAsync';
import { useDocumentTitle } from '../../hooks/useDocumentTitle';
import { AccuracyView } from './AccuracyView';
import { KdstView } from './KdstView';
import { filterToPosition, positionFilterLabel, type PositionFilterValue } from '../../lib/positions';
import { describeSettings } from '../../state/leagueSettings';
import { useLeagueSettings } from '../../state/SettingsContext';
import { ScheduleStrengthView } from './ScheduleStrengthView';
import { StartSit } from './StartSit';
import { ModelOnlyNote, RefreshNotes, SourceWeights } from './SourceWeights';
import { WeeklyTable } from './WeeklyTable';

const WEEKLY_LIMIT = 200;
/** After the backend starts a background refresh, reload once to pick up the new data. */
export const REFRESH_RELOAD_MS = 25_000;
const LAST_WEEK = 18;
const WEEK_OPTIONS = Array.from({ length: LAST_WEEK }, (_, index) => ({ value: index + 1, label: `Week ${index + 1}` }));
type View = 'rankings' | 'startsit' | 'schedule' | 'kickers' | 'defenses' | 'accuracy';
const VIEWS: readonly { value: View; label: string }[] = [
  { value: 'rankings', label: 'Rankings' },
  { value: 'startsit', label: 'Start / Sit' },
  { value: 'schedule', label: 'Schedule strength' },
  { value: 'kickers', label: 'Kickers' },
  { value: 'defenses', label: 'Defenses' },
  { value: 'accuracy', label: 'Accuracy' },
];

function ViewToggle({ value, onChange }: { value: View; onChange: (view: View) => void }) {
  return (
    <div className="segmented" role="group" aria-label="View">
      {VIEWS.map((option) => (
        <button
          key={option.value}
          type="button"
          className={`segmented__option${option.value === value ? ' is-active' : ''}`}
          aria-pressed={option.value === value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

function Legend({ sosTilt }: { sosTilt: Record<string, number> }) {
  const tilted = Object.entries(sosTilt).filter(([, power]) => power > 0);
  return (
    <p className="legend">
      <span><strong>Proj</strong> = weighted blend of every source covering the player (weights above, re-balanced when one is missing), plus teammate-injury boosts, times the chance to play. The small range is the 10th–90th percentile outcome. Click <strong>Why?</strong> for the full reasoning.</span>
      <span><strong>Expert ranks</strong> become points: rank N gets the Nth best numeric projection at the position.</span>
      <span>
        <strong>Matchup</strong> = opponent-adjusted defense strength (#1 = easiest); it drives the model
        {tilted.length > 0 && (
          <>
            {' '}and adds a final tilt at{' '}
            {tilted.map(([position, power], i) => (
              <span key={position}>{i > 0 && ', '}{position} (strength<sup>{power}</sup>)</span>
            ))}
          </>
        )}
        .
      </span>
    </p>
  );
}

function RefreshButton({ week, onRefreshed }: { week: number; onRefreshed: () => void }) {
  const refresh = useAction(refreshWeeklySources);
  const handleClick = async () => {
    if (await refresh.run(week)) onRefreshed();
  };
  return (
    <div className="refresh-action">
      <button
        type="button"
        className="btn btn--ghost btn--sm"
        title="Re-fetch Yahoo and ESPN now. Vegas props are bought once per game, near kickoff, to stay within the free credits."
        onClick={() => void handleClick()}
        disabled={refresh.status === 'pending'}
      >
        <Icon name="swap" size={14} /> {refresh.status === 'pending' ? 'Refreshing sources…' : 'Refresh sources'}
      </button>
      {refresh.status === 'error' && <p className="error-text" role="alert">{errorMessage(refresh.error)}</p>}
    </div>
  );
}

function weekContext(data: WeeklyRankingsResponse): string {
  return `${data.season} · week ${data.week}`;
}

export function WeeklyPage() {
  const { settings } = useLeagueSettings();
  const [filter, setFilter] = useState<PositionFilterValue>('ALL');
  const [week, setWeek] = useState<number | undefined>(undefined);
  const [view, setView] = useState<View>('rankings');
  const position = filterToPosition(filter);
  const rankings = useAsync(
    (signal) => getWeeklyRankings(settings, { week, position, limit: WEEKLY_LIMIT }, signal),
    [week, position, settings],
  );
  const shownWeek = week ?? rankings.data?.week;
  const isRefreshing = Object.values(rankings.data?.refresh ?? {}).some((s) => s.state === 'refreshing');
  const { reload } = rankings;
  useEffect(() => {
    if (!isRefreshing) return undefined;
    const timer = window.setTimeout(reload, REFRESH_RELOAD_MS);
    return () => window.clearTimeout(timer);
  }, [isRefreshing, reload]);
  useDocumentTitle(shownWeek ? `Week ${shownWeek} Rankings` : 'Weekly Rankings');
  const label = positionFilterLabel(filter);

  return (
    <>
      <PageHeader
        title={shownWeek ? `Week ${shownWeek} Rankings` : 'Weekly Rankings'}
        subtitle={rankings.data ? `${weekContext(rankings.data)} · ${describeSettings(settings)}` : describeSettings(settings)}
        actions={
          <div className="weekly-controls">
            <SelectField label="Week" isInline value={shownWeek ?? ''}
              options={shownWeek ? WEEK_OPTIONS : [{ value: '', label: 'Current week' }, ...WEEK_OPTIONS]}
              onChange={(value) => setWeek(value === '' ? undefined : Number(value))} />
            <PositionFilter value={filter} onChange={setFilter} />
          </div>
        }
      />
      <ViewToggle value={view} onChange={setView} />
      {view === 'kickers' ? <KdstView position="K" week={shownWeek} /> : view === 'defenses' ? <KdstView position="DST" week={shownWeek} />
        : view === 'accuracy' ? <AccuracyView /> : view === 'startsit' ? <StartSit week={shownWeek} /> : view === 'schedule' ? (
        <section aria-label="Schedule strength">
          {!position && <p className="field__hint">Showing WR. Pick a position above to rate defenses against it.</p>}
          <ScheduleStrengthView position={position ?? 'WR'} week={shownWeek} />
        </section>
      ) : (
        <section aria-label={`${label} week rankings`}>
          <LiveStatus state={rankings} describe={(data) => countLabel(data.results.length)} loadingText="Loading weekly rankings…" />
          <AsyncView
            state={rankings}
            loading={<TableSkeleton rows={12} columns={11} label="Loading weekly rankings…" isAnnounced={false} />}
            isEmpty={(data) => data.results.length === 0}
            empty={<EmptyState title="No projections for this week yet.">Players appear once their team has a game this week and a source covers them.</EmptyState>}
          >
            {(data) => (
              <>
                <div className="weekly-sources">
                  <SourceWeights weights={data.weights} learnedThrough={data.weights_learned_through ?? null} />
                  <RefreshButton week={data.week} onRefreshed={rankings.reload} />
                </div>
                <ModelOnlyNote weights={data.weights} />
                <RefreshNotes statuses={data.refresh} />
                <Legend sosTilt={data.sos_tilt} />
                <WeeklyTable rows={data.results} week={data.week} caption={`${label} projections for ${weekContext(data)}.`} />
              </>
            )}
          </AsyncView>
        </section>
      )}
    </>
  );
}
