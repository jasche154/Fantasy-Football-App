import { useCallback, useEffect, useRef, useState } from 'react';
import { getReplaySeasons, refreshReplay } from '../../api/replay';
import type { ReplayPrepareStatus, ReplayRefreshResult } from '../../api/types';
import { STEP_LABELS, type ReplayAct } from './shared';

export const REFRESH_POLL_MS = 2000;
/** Progress checks that may fail in a row before the wait is given up (the app stopped, the network dropped). */
const MAX_FAILED_CHECKS = 5;
/** POSTs in one run: a download already running (maybe another season's), this league's own, then the refresh. */
const MAX_POSTS = 3;

export interface RefreshState {
  run: () => Promise<void>;
  isRunning: boolean;
  /** The progress or outcome line ('' when there is none). */
  message: string;
  /** Drops a finished run's outcome line (a new screen, the next week). */
  clear: () => void;
}

function progressText(download: ReplayPrepareStatus): string {
  const step = download.step ? `: ${STEP_LABELS[download.step] ?? download.step}` : '';
  return `Checking for new NFL games${step}…`;
}

/** "Week 11 is in." / "Weeks 11-12 are in.", else the server's reason. */
function outcomeText(result: ReplayRefreshResult): string {
  const { refreshed } = result;
  if (refreshed) {
    return refreshed.from_week === refreshed.through
      ? `Week ${refreshed.from_week} is in.`
      : `Weeks ${refreshed.from_week}-${refreshed.through} are in.`;
  }
  return result.message ?? 'No new NFL weeks yet.';
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(signal.reason);        // a listener added now would never fire
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener('abort', () => { window.clearTimeout(timer); reject(signal.reason); }, { once: true });
  });
}

/** "game results: HTTPError": the step a download failed in, when it says. */
function failure(status: ReplayPrepareStatus): string {
  const error = status.error ?? 'unknown error';
  return status.step ? `${STEP_LABELS[status.step] ?? status.step}: ${error}` : error;
}

/** Polls GET /seasons until the download stops running (another season's import on record: this one is over);
 * null when the checks keep failing. */
async function downloaded(start: ReplayPrepareStatus, signal: AbortSignal, onProgress: (status: ReplayPrepareStatus) => void) {
  let status = start;
  let failed = 0;
  while (status.status === 'running') {
    await wait(REFRESH_POLL_MS, signal);
    try {
      // No import on record any more: this one is over, so ask the league. Another season's on record: this one
      // is over too, but how it ended was overwritten, so say that rather than pass it off as clean.
      const next = (await getReplaySeasons(signal)).prepare;
      if (next && next.season === start.season) status = next;
      else status = { ...status, status: 'done', step: null, error: next ? 'its result was not seen' : null };
      failed = 0;
      onProgress(status);
    } catch (error) {
      if (signal.aborted) throw error;
      failed += 1;
      if (failed >= MAX_FAILED_CHECKS) return null;
    }
  }
  return status;
}

/** Live refresh: POST download=true, wait out a background download, then POST download=false. A download this
 * call did not start (`started` false: another import or stats load was running) is waited out, then this
 * league's own is asked for. Errors go through `act`. */
export function useRefresh(gameId: number, act: ReplayAct): RefreshState {
  const [isRunning, setIsRunning] = useState(false);
  const [message, setMessage] = useState('');
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  const run = useCallback(async () => {
    if (controller.current && !controller.current.signal.aborted) return;
    const own = new AbortController();
    controller.current = own;
    setIsRunning(true);
    setMessage('');
    try {
      let download = true;
      let problem: string | null = null;            // what this league's finished download said went wrong
      for (let post = 0; post < MAX_POSTS; post += 1) {
        const answer = await act(() => refreshReplay(gameId, download));
        if (!answer?.download) {
          const cause = problem && !answer?.refreshed ? ` The download reported: ${problem}.` : '';
          if (answer) setMessage(outcomeText(answer) + cause);
          return;
        }
        const isOwn = answer.started;
        setMessage(progressText(answer.download));
        const final = await downloaded(answer.download, own.signal, (status) => {
          if (status.status === 'running') setMessage(progressText(status));
        });
        if (final === null) {
          setMessage("Couldn't check on the download. Try again.");
          return;
        }
        if (isOwn && final.status === 'failed') {
          setMessage(`Checking for new NFL games failed (${failure(final)}). Try again.`);
          return;
        }
        if (isOwn) problem = final.error;
        download = !isOwn;
      }
      setMessage('Another download is still running. Try again when it finishes.');
    } catch (error) {
      if (!own.signal.aborted) throw error;     // unmounted mid-poll: nothing left to say
    } finally {
      if (!own.signal.aborted) {
        controller.current = null;
        setIsRunning(false);
      }
    }
  }, [gameId, act]);

  const clear = useCallback(() => {
    if (!controller.current) setMessage('');    // never a running check's progress line
  }, []);

  return { run, isRunning, message, clear };
}
