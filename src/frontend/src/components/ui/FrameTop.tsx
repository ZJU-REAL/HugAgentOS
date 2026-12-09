import { type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ArrowLeft } from 'lucide-react';
import { isMobileViewport } from '../../hooks/useIsMobileViewport';
import { usePortalHost } from '../../hooks/usePortalHost';
import { t } from '../../i18n';
import { IconButton } from './controls';

interface FrameTopProps {
  title?: ReactNode;
  /** 左对齐到右栏：与 Split 的 width 相同 */
  offset?: number;
  /** 手机上从内容回到列表 */
  onBack?: () => void;
  /** 手机上放进菜单按钮那一行，代替平台名称 */
  mobileHeader?: boolean;
  children?: ReactNode;
}

/** 把模块自己的标题、标签和工具放到白卡外面的顶条上（AppWorkspace 里那条空的 .jx-frameTop）。手机上没有顶条，原地显示。 */
export function FrameTop({ title, offset = 0, onBack, mobileHeader, children }: FrameTopProps) {
  const host = usePortalHost(() => {
    // 按手机宽度判断，不看顶条是否可见：它空着时可能被推荐横幅收起，放进内容才出现。
    const top = isMobileViewport() ? null : document.querySelector('.jx-primaryPane > .jx-frameTop');
    return top || (mobileHeader ? document.querySelector('.jx-primaryPane .jx-mobileHeader') : null);
  }, mobileHeader);
  // Desktop: when the title row's buttons overhang the main area, start no earlier than their right edge.
  const content = <div className="jx-frameTools" style={host && offset ? { paddingLeft: `max(${offset - 12}px, var(--jx-desktop-titlebar-inset, 0px))` } : undefined}>
    {!host && onBack && <IconButton label={t('返回')} icon={<ArrowLeft />} onClick={onBack} />}
    {title && <span className="jx-frameTitle">{title}</span>}
    {children}
  </div>;
  return host ? createPortal(content, host) : content;
}
