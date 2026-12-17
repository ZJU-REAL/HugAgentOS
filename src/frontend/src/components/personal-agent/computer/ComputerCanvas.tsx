import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from 'antd';
import { Monitor } from 'lucide-react';
import { registerCanvasRenderer } from '../../canvas/customCanvasRegistry';
import { useAgentNameStore } from '../shared/agentName';
import { LiveScreen } from './LiveScreen';
import { personalApi, errorText } from '../api';
import { t } from '../../../i18n';
import { COMPUTER_CANVAS } from '../../../constants/personalAgent';

/** The cloud computer screen in the canvas. Watching never blocks the agent; control is explicit. */
export function ComputerCanvas() {
  const name = useAgentNameStore(s => s.name);
  const [controlToken, setControlToken] = useState('');
  const [notice, setNotice] = useState('');
  const token = useRef('');

  const release = useCallback(async () => {
    const value = token.current;
    token.current = '';
    if (value) await personalApi.releaseControl(value).catch(() => undefined);
  }, []);

  useEffect(() => {
    const leave = () => { void release(); };
    window.addEventListener('pagehide', leave);
    return () => { window.removeEventListener('pagehide', leave); leave(); };
  }, [release]);

  async function toggleControl() {
    if (controlToken) { setControlToken(''); await release(); return; }
    try {
      token.current = (await personalApi.control()).token;
      setControlToken(token.current);
      setNotice('');
    } catch (exc) { setNotice(errorText(exc)); }
  }
  const controlling = !!controlToken;

  return <div className="pa-computer">
    <LiveScreen controlToken={controlToken} />
    <div className="pa-bar">
      <span role="status">{notice || (controlling ? t('你正在接管，{name} 已暂停操作', { name }) : t('{name} 的电脑', { name }))}</span>
      <Button size="small" type="primary" onClick={() => void toggleControl()}>{controlling ? t('结束接管', { name }) : notice ? t('重试') : t('接管')}</Button>
    </div>
  </div>;
}

registerCanvasRenderer(COMPUTER_CANVAS, { component: ComputerCanvas, icon: () => <Monitor /> });
