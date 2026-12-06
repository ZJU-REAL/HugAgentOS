import { useState, type MouseEvent } from 'react';
import { message } from 'antd';
import { authFetch, getApiUrl } from '../../../api';
import { isPublicChat } from '../../../publicChatTransport';
import { artifactUrl, type ArtifactLocation } from '../../../utils/artifactAccess';
import { saveBlob } from '../../../utils/download';

/** Download link props. A public chat has no session cookie, so there the bytes are fetched with its own headers. */
export function useFileDownload(file: ArtifactLocation & { name?: string }, onDownload?: () => void) {
  const [busy, setBusy] = useState(false);
  const href = artifactUrl(file);
  const onClick = (event: MouseEvent) => {
    event.stopPropagation();
    if (onDownload) { event.preventDefault(); onDownload(); return; }
    if (!isPublicChat() || new URL(href, window.location.href).origin !== new URL(getApiUrl(), window.location.href).origin) return;
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    void authFetch(href).then(async response => {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      saveBlob(await response.blob(), file.name || 'download');
    }).catch(error => { message.error(String(error)); }).finally(() => setBusy(false));
  };
  return { href, download: file.name, onClick };
}
