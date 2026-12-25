import { useEffect, useState } from 'react';
import { formatClock } from '../../utils/elapsed';

interface ElapsedTimerProps {
  /** Start time in epoch milliseconds. */
  startTs: number;
  className?: string;
  /** Seconds → text; defaults to M:SS. */
  format?: (sec: number) => string;
}


export function ElapsedTimer({ startTs, className, format = formatClock }: ElapsedTimerProps) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);

  const sec = Math.max(0, Math.floor((now - startTs) / 1000));
  return <span className={className}>{format(sec)}</span>;
}
