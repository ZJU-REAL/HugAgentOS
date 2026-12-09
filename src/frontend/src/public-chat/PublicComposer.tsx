import { useVoiceInput } from '../components/voice/useVoiceInput';
import { VoiceInput } from '../components/voice/VoiceInput';
import { useComposerStore } from '../stores/composerStore';
import type React from 'react';
import { Plus } from 'lucide-react';
import { t } from '../i18n';
import { useChatStore } from '../stores/chatStore';
import { chatDraftKey, useComposerDraft, readComposer } from '../stores/composerStore';
import { useModelCapabilitiesStore } from '../stores/modelCapabilitiesStore';
import { RichTextField } from '../components/chat/RichTextField';
import { ComposerSendButton } from '../components/chat/ComposerSendButton';
import { ComposerAttachments } from '../components/chat/ComposerAttachments';
import ApprovalPill from '../components/chat/ApprovalPill';
import ComposerModelMenu from '../components/chat/ComposerModelMenu';
import { useFileDropZone } from '../hooks/useFileDropZone';
import { useCompactComposerToolbar } from '../components/chat/useCompactComposerToolbar';
import { extractClipboardImageFiles } from '../utils/clipboardFiles';
import type { InputAreaProps } from '../components/chat/composerTypes';
import { followUpKeyAction, useSuggestedFollowUp } from '../components/chat/useComposerState';

export function PublicComposer({ inputRef, fileInputRef, handleFileSelect, removeFile, send, abort, placeholder, mobilePlaceholder }: InputAreaProps) {
  const id = useChatStore(s => s.currentChatId);
  const sending = useChatStore(s => s.sendingChatIds.has(id));
  const draftKey = chatDraftKey(id);
  const { input, uploadedFiles, uploadingFiles, uploadErrors } = useComposerDraft(draftKey);
  const canReadImage = useModelCapabilitiesStore(s => s.capabilities.can_read_image);
  const setInput = (value: string) => readComposer(draftKey).setInput(value);
  const epoch = useComposerStore(s => s.epoch);
  const voice = useVoiceInput(`${draftKey}:${epoch}`, inputRef, false);
  const disabled = voice.busy || !input.trim() || uploadingFiles.size > 0 || uploadErrors.size > 0;
  const toolbarRef = useCompactComposerToolbar();
  const submit = () => { if (!sending && !disabled) send(); };
  // Same as the workspace composer: the latest answer's top follow-up shows as ghost text in the
  // empty box; Enter sends it, Tab puts it in the box to edit.
  const suggested = useSuggestedFollowUp(id);
  const followUpHint = !input.trim() && !sending && !voice.busy && uploadedFiles.length === 0 ? suggested : null;
  const acceptFollowUpHint = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const action = followUpKeyAction(event, followUpHint);
    if (!action || !followUpHint) return;
    event.preventDefault();
    event.stopPropagation();
    if (action === 'send') send(followUpHint);
    else setInput(followUpHint);
  };
  const selectFiles = (files: File[] | FileList) => handleFileSelect(
    { target: { files } } as unknown as React.ChangeEvent<HTMLInputElement>, fileInputRef, draftKey,
  );
  const { dragActive, dropZoneProps } = useFileDropZone(true, selectFiles);
  return <div className="jx-inputArea" {...dropZoneProps}>
    {dragActive && <div className="jx-composerDrop" role="status">{t('松开以上传文件')}</div>}
    <div className="jx-composerWrap">
      <input ref={fileInputRef} type="file" multiple hidden onChange={event => handleFileSelect(event, fileInputRef, draftKey)} />
      <ComposerAttachments draftKey={draftKey} currentChatId={id} removeFile={index => removeFile(index, draftKey)} />
      <div className="jx-composerBody" onKeyDownCapture={acceptFollowUpHint} onPasteCapture={event => {
        const images = extractClipboardImageFiles(event.clipboardData);
        if (images.length) { event.preventDefault(); selectFiles(images); }
      }}>
        <RichTextField key={id} value={input} onChange={setInput} onSubmit={submit}
          inputRef={inputRef} active={false} label={t('输入问题或需求')} />
        {!input && <div className="jx-composerPlaceholder" data-placeholder={followUpHint || placeholder}
          data-mobile-placeholder={followUpHint || mobilePlaceholder || placeholder} aria-hidden="true" />}
      </div>
      <div className="jx-composerToolbar"><div className="jx-composerBar" ref={toolbarRef}>
        <div className="jx-composerTools">
          <button type="button" className="jx-composerIcon jx-attachBtn" aria-label={t('添加文件')}
            title={canReadImage ? t('文件和图片') : t('文件和图片（当前模型不支持识图）')} onClick={() => fileInputRef.current?.click()}><Plus /></button>
          <ApprovalPill />
        </div>
        <div className="jx-composerPrimary">
          <ComposerModelMenu />
          <VoiceInput voice={voice} />
          <ComposerSendButton stopping={sending} disabled={disabled} onSend={submit} onStop={abort} />
        </div>
      </div></div>
    </div>
  </div>;
}
