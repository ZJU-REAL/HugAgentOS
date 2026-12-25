import { formatTurnSeconds } from '../../utils/elapsed';
import { ElapsedTimer } from './ElapsedTimer';

/**
 * The reply's single clock, at the end of whichever status row is live. It counts from the
 * start of the turn, so moving between rows never resets it.
 */
export function TurnClock({ startTs }: { startTs: number }) {
  return (
    <>
      <span className="jx-turnClock-sep" aria-hidden="true">·</span>
      <ElapsedTimer startTs={startTs} format={formatTurnSeconds} className="jx-turnClock" />
    </>
  );
}
