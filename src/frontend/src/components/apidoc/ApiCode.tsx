import type { ReactNode } from 'react';
import { Copy } from 'lucide-react';
import { message } from 'antd';
import { t } from '../../i18n';
import { copyToClipboard } from '../../utils/clipboard';
import { IconButton } from '../ui';

/** 一段代码：标题、右侧工具和复制。 */
export function ApiCode({ title, tools, children }: { title: string; tools?: ReactNode; children: string }) {
  return <section className="jx-apiCode">
    <header><h2>{title}</h2>{tools}<IconButton label={t('复制')} icon={<Copy />} onClick={() => void copyToClipboard(children).then(ok => { void (ok ? message.success(t('已复制')) : message.error(t('复制失败，请手动复制'))); })} /></header>
    <pre>{children}</pre>
  </section>;
}
