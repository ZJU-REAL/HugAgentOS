import { useState, type ReactNode } from 'react';
import { Dropdown } from 'antd';
import { ChevronDown, Cloud, LoaderCircle, Lock, Unplug } from 'lucide-react';
import type { LocalPlane } from '../desktop/hybrid/localPlane';
import { ThisComputerIcon } from '../desktop/hybrid/ThisComputerIcon';
import { t } from '../../i18n';
import { Menu, MenuItem } from './menu';

/** 开聊后锁定的一段（位置或项目）。 */
export function LockedCtxItem({ icon, name }: { icon: ReactNode; name: ReactNode }) {
  return <span className="jx-composerCtx-item" title={t('对话开始后不可更改')}>{icon}<span>{name}</span><Lock className="jx-chevron" /></span>;
}

/** 本机服务启动中 / 连不上时，本机一侧那一行（不可选）。 */
export function LocalPlaneWaitingItem({ plane, checked }: { plane: LocalPlane; checked?: boolean }) {
  return <MenuItem label={plane === 'offline' ? t('连不上本机服务') : t('本机服务正在启动')} checked={checked}
    icon={plane === 'offline' ? <Unplug /> : <LoaderCircle className="jx-spin" />} disabled onClick={() => undefined} />;
}

/**
 * 桌面双模式输入框上层的左段：对话在哪里运行（这台电脑 / 云端）。
 * 换位置时右段的项目回到那一侧的「本机对话 / 云端对话」，由调用方处理；开聊后锁定。
 */
export function ComposerLocationMenu({ local, plane, waiting, locked, onPick }: {
  local: boolean; plane: LocalPlane; waiting: boolean; locked: boolean; onPick: (wantLocal: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const icon = local ? <ThisComputerIcon /> : <Cloud />;
  // 壳目前没有给出电脑名，统一写「本机」。
  const name = local ? t('本机') : t('云端');
  if (locked) return <LockedCtxItem icon={icon} name={name} />;
  const pick = (wantLocal: boolean) => { setOpen(false); if (wantLocal !== local) onPick(wantLocal); };
  return <Dropdown trigger={['click']} placement="topLeft" destroyOnHidden open={open} onOpenChange={setOpen}
    popupRender={() => <Menu label={t('选择位置')} className="jx-locationMenu">
      {waiting
        ? <LocalPlaneWaitingItem plane={plane} checked={local} />
        : <MenuItem label={t('本机')} icon={<ThisComputerIcon />} checked={local} onClick={() => pick(true)} />}
      <MenuItem label={t('云端')} icon={<Cloud />} checked={!local} onClick={() => pick(false)} />
    </Menu>}>
    <button type="button" className="jx-composerCtx-item is-link" aria-haspopup="menu" aria-expanded={open}
      aria-label={t('选择位置')}>
      {icon}<span>{name}</span><ChevronDown className="jx-chevron" />
    </button>
  </Dropdown>;
}
