import { Laptop, Monitor, type LucideProps } from 'lucide-react';
import { desktopPlatform } from '../titlebar/platform';

let windows: boolean | undefined;

/** This computer: a laptop on macOS, a monitor on Windows/Linux. The platform is fixed for the page, so it is read once. */
export function ThisComputerIcon(props: LucideProps) {
  windows ??= desktopPlatform() === 'windows';
  return windows ? <Monitor {...props} /> : <Laptop {...props} />;
}
