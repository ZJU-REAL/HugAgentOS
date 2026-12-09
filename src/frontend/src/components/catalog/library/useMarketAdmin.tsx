import type { ReactNode } from 'react';
import type { MenuProps } from 'antd';
import type { MarketBatch } from './useMarket';

/** 市场的管理操作只在企业版的内容管理里；社区版什么都不显示。 */
export function useMarketAdmin<T>(_options: Record<string, unknown> & { items: T[]; nameOf: (item: T) => string; iconOf?: (item: T) => ReactNode }) {
  return {
    batch: undefined as MarketBatch | undefined,
    menu: (_item: T): MenuProps['items'] => [],
    note: (_item: T): ReactNode => undefined,
    relist: (_item: T): ReactNode => null,
    controls: (_item: T, _reload: () => Promise<void>): ReactNode => null,
  };
}
