import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { advanceReplay, startReplayNextSeason } from '../../api/replay';
import type { ReplayEvent, ReplaySummary } from '../../api/types';
import { AsyncView } from '../../components/AsyncView';
import { Icon } from '../../components/Icon';
import { ErrorState, Skeleton } from '../../components/StatusViews';
import { useDocumentTitle } from '../../hooks/useDocumentTitle';
import { pluralize } from '../../lib/format';
import { buildHash, paths } from '../../router/routes';
import { DraftView } from './DraftView';
import { EventsPanel } from './EventsPanel';
import { LeagueView } from './LeagueView';
import { MatchupView } from './MatchupView';
import { PlayerDrawer } from './PlayerDrawer';
import { PlayersView } from './PlayersView';
import { TeamView } from './TeamView';
import { TradesView } from './TradesView';
import { GameNav } from './GameNav';
import { KeepersView } from './KeepersView';
import { CutdownNotice, DraftNav, NextSeasonNote, SCREEN_PHASES, isDraftTrading, isScreenPhase } from './Offseason';
import { Scorebug } from './Scorebug';
import { groupEvents, ordinal, REPLAY_VIEWS, viewHash, type MatchupAt, type ReplayView, type ReplayViewProps } from './shared';
import { useGame } from './useGame';
import { useRefresh } from './useRefresh';

const VIEWS: Record<ReplayView, (props: ReplayViewProps) => ReactNode> = {
  team: TeamView,
  matchup: MatchupView,
  players: PlayersView,
  trades: TradesView,
  league: LeagueView,
};
/** Phases that own the whole screen (no tabs): the draft room, choosing keepers, the cut-down roster. */
const SCREENS: Record<(typeof SCREEN_PHASES)[number], { View: (props: ReplayViewProps) => ReactNode; label: string }> = {
  draft: { View: DraftView, label: 'Draft' },
  keepers: { View: KeepersView, label: 'Keepers' },
  cutdown: { View: TeamView, label: 'My Team' },
};

/** One line for screen readers after an action: the user's own news first, then how much more is in the panel. */
function announce(game: ReplaySummary, events: readonly ReplayEvent[]): string {
  if (events.length === 0) return '';
  const lead = events.find((item) => item.team?.is_user) ?? groupEvents(events)[0]?.events[0] ?? events[0];
  const draftDone = game.phase !== 'draft' && events.some((item) => item.kind === 'draft') ? 'The draft is complete. ' : '';
  const more = events.length > 1 ? ` ${pluralize(events.length - 1, 'more update')} under “What just happened”.` : '';
  return `${draftDone}${lead.text}.${more}`;
}

/** Pending CPU offers lapse when the week is played: say so before the user presses Play week. */
function ExpiringOffers({ game }: { game: ReplaySummary }) {
  const count = game.pending.offers;
  if (game.next_action.step !== 'play' || count === 0) return null;
  return (
    <p className="replay-alert">
      {pluralize(count, 'trade offer')} {count === 1 ? 'is' : 'are'} waiting for you and {count === 1 ? 'expires' : 'expire'} when
      you play week {game.week}. <a href={viewHash(game.id, 'trades')}>Answer {count === 1 ? 'it' : 'them'}</a>
    </p>
  );
}

function ChampionBanner({ game }: { game: ReplaySummary }) {
  const { champion, record } = game;
  if (game.phase !== 'complete' || !champion) return null;
  return (
    <p className="replay-champion" role="status">
      <Icon name="trophy" />
      <span>
        <strong>{champion.name}</strong> won the {game.season} championship.{' '}
        {champion.is_user ? 'That is your team: congratulations!' : record.place !== null && `You finished ${ordinal(record.place)}.`}
      </span>
    </p>
  );
}

interface GameHubProps {
  gameId: number;
  view: ReplayView;
  matchupAt?: MatchupAt;
}

/** The game: the scorebug (with the one primary button) and section tabs, what just happened, and the current screen. */
export function GameHub({ gameId, view, matchupAt }: GameHubProps) {
  const { loaded, game, version, act, isBusy, actError, clearError, events, dismissEvents } = useGame(gameId);
  const refresh = useRefresh(gameId, act);
  const clearRefresh = refresh.clear;
  useEffect(clearError, [view, clearError]);       // a refusal on one tab is not news on the next
  useEffect(clearRefresh, [view, clearRefresh]);   // nor is the last refresh's outcome
  const [playerId, setPlayerId] = useState<number | null>(null);
  const [isAdvancing, setIsAdvancing] = useState(false);
  const viewRef = useRef<HTMLElement>(null);
  const closePlayer = useCallback(() => setPlayerId(null), []);
  useDocumentTitle(game?.name ?? 'Replay League');
  // A whole-screen phase (the draft room, keepers, the cut-down) comes or goes taking focus with it: hand focus to the new screen.
  const phase = game?.phase;
  const previousPhase = useRef(phase);
  useEffect(() => {
    const previous = previousPhase.current;
    if (previous !== undefined && previous !== phase && (isScreenPhase(previous) || isScreenPhase(phase))) viewRef.current?.focus();
    previousPhase.current = phase;
  }, [phase]);

  if (!game) {
    return (
      <>
        <header className="game-top"><Scorebug game={null} /></header>
        <main id="main-content" className="game-body game-main" tabIndex={-1}>
          <AsyncView state={loaded} loading={<Skeleton lines={5} label="Loading your league…" />}
            renderError={(error, retry) => (
              <>
                <ErrorState error={error} title="Couldn't open this league" onRetry={retry} />
                <p><a href={buildHash(paths.replay)}>Back to your leagues</a></p>
              </>
            )}>
            {() => null}
          </AsyncView>
        </main>
      </>
    );
  }

  const { step, label } = game.next_action;
  const screen = isScreenPhase(game.phase) ? SCREENS[game.phase] : null;
  const isRefreshStep = step === 'refresh';
  const press = async () => {
    if (isRefreshStep) return refresh.run();
    if (step === 'next_season') {
      clearRefresh();
      setIsAdvancing(true);
      await act(() => startReplayNextSeason(game.id));
      return setIsAdvancing(false);
    }
    // on the Trades screen of a rookie draft the pick is made in the draft room: go there
    if (step === 'pick' && isDraftTrading(game) && view === 'trades') { window.location.hash = viewHash(game.id, 'team'); return undefined; }
    if (step !== 'wednesday' && step !== 'play') return viewRef.current?.focus();       // "pick", "keepers": go to that screen
    clearRefresh();
    setIsAdvancing(true);
    await act(() => advanceReplay(game.id, step, game.week));
    setIsAdvancing(false);
  };
  const pendingLabel = step === 'next_season' ? 'Starting the offseason…' : step === 'wednesday' ? 'Running waivers…' : `Playing week ${game.week}…`;
  // "cut" waits for the roster to be legal: the server then starts the season by itself.
  const isStepClosed = step === 'done' || step === 'cut' || (step === 'next_season' && game.next_season?.available === false);
  // During a rookie draft the Trades screen can stand in for the draft room (DraftNav switches between them).
  const isDraftTrades = isDraftTrading(game) && view === 'trades';
  const View = isDraftTrades ? TradesView : screen?.View ?? VIEWS[view];
  const viewLabel = isDraftTrades ? 'Trades' : screen?.label ?? (REPLAY_VIEWS.find((tab) => tab.value === view)?.label ?? '');

  return (
    <>
      <header className="game-top">
        <Scorebug game={game} advanceLabel={isAdvancing ? pendingLabel : isRefreshStep && refresh.isRunning ? 'Refreshing…' : label}
          isAdvanceDisabled={isBusy || refresh.isRunning || isStepClosed} onAdvance={press}
          refreshLabel={refresh.isRunning ? 'Refreshing…' : 'Refresh'}
          onRefresh={game.refresh.allowed && !isRefreshStep ? refresh.run : undefined} />
        {!screen && <GameNav game={game} view={view} />}
        {isDraftTrading(game) && <DraftNav game={game} view={view} />}
      </header>
      <main id="main-content" className="game-body game-main" tabIndex={-1}>
        <ChampionBanner game={game} />
        <NextSeasonNote game={game} />
        <CutdownNotice game={game} />
        <ExpiringOffers game={game} />
        {actError && <p className="error-text replay-alert" role="alert">{actError}</p>}
        {/* Mounted (empty) while the league can refresh, kept while it has news, so its first line is announced. */}
        {(game.refresh.allowed || refresh.message) && (
          <div role="status">{refresh.message && <p className="replay-alert">{refresh.message}</p>}</div>
        )}
        <p className="sr-only" role="status">{announce(game, events)}</p>
        {events.length > 0 && <EventsPanel key={events[0].id} events={events} onDismiss={dismissEvents} />}
        {/* A game named in the URL is a new screen: the Matchup tab opens on it (and the plain tab link goes back). */}
        <section ref={viewRef} key={screen ? `${game.phase}:${isDraftTrades}` : `${view}:${matchupAt?.week}:${matchupAt?.teamId}`} className="game-view" tabIndex={-1} aria-label={viewLabel} data-game-view>
          <View game={game} version={version} act={act} isBusy={isBusy || refresh.isRunning} actError={actError} openPlayer={setPlayerId} matchupAt={matchupAt} />
        </section>
      </main>
      {playerId !== null && <PlayerDrawer key={playerId} gameId={game.id} playerId={playerId} version={version} simFrom={game.sim_from} onClose={closePlayer} />}
    </>
  );
}
