import { Component, type ErrorInfo, type ReactNode } from 'react';

import { getLang } from '../../i18n';

interface AppErrorBoundaryProps {
  children: ReactNode;
}

interface AppErrorBoundaryState {
  error: Error | null;
}

/**
 * Last-resort protection for render-time failures.
 *
 * Chat streams can resume after a reload, so keeping a recovery action on
 * screen is safer than allowing one malformed message payload to blank the
 * entire React root.
 */
export class AppErrorBoundary extends Component<AppErrorBoundaryProps, AppErrorBoundaryState> {
  state: AppErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): AppErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[ui] render failed', error, info.componentStack);
  }

  private handleReload = () => {
    window.location.reload();
  };

  render() {
    if (!this.state.error) return this.props.children;

    const isEnglish = getLang() === 'en';
    return (
      <main className="jx-appError" role="alert">
        <h1>{isEnglish ? 'The page did not load' : '页面没有加载出来'}</h1>
        <p>{isEnglish ? 'Running tasks continue.' : '正在跑的任务不受影响。'}</p>
        <button type="button" onClick={this.handleReload}>{isEnglish ? 'Reload' : '重新加载'}</button>
      </main>
    );
  }
}

export default AppErrorBoundary;
