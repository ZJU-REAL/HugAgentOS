// Run modes and their wire spelling (`/__desktop/provision?mode=`, the init page's preselection).
import type { ProvisionMode } from '../contracts/index.ts';

export const PROVISION_MODES: readonly ProvisionMode[] = ['local_only', 'cloud_only', 'dual'];

export type ProvisionModeWire = 'local' | 'cloud' | 'dual';

const WIRE: Record<ProvisionMode, ProvisionModeWire> = { local_only: 'local', cloud_only: 'cloud', dual: 'dual' };

export function isProvisionMode(value: unknown): value is ProvisionMode {
  return (PROVISION_MODES as readonly unknown[]).includes(value);
}

/** Run mode → the value shell pages send and receive. */
export function provisionModeWire(mode: ProvisionMode): ProvisionModeWire {
  return WIRE[mode];
}

/** The shell pages' value → run mode; null for anything else. */
export function provisionModeFromWire(value: string): ProvisionMode | null {
  return PROVISION_MODES.find((mode) => WIRE[mode] === value) ?? null;
}
