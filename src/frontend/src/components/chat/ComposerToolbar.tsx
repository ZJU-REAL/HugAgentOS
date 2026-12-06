import { useCompactComposerToolbar } from './useCompactComposerToolbar';
import { ContentErrorBoundary } from '../common';
import ApprovalPill from './ApprovalPill';
import ComposerModelMenu from './ComposerModelMenu';
import { ContextGauge } from './ContextGauge';
import { ComposerSendButton } from './ComposerSendButton';
import { ComposerAddMenu } from './ComposerAddMenu';
import { VoiceInput } from '../voice/VoiceInput';
import type { VoiceInputState } from '../voice/useVoiceInput';
import type { InputAreaProps, ComposerOptions } from './composerTypes';
import type { ComposerState } from './useComposerState';
import type { ComposerEditor } from './useComposerEditor';

export function ComposerToolbar({ state, editor, options, fileInputRef, showStopButton, composerHasContent, voice }: {
  state: ComposerState; editor: ComposerEditor; options: ComposerOptions;
  fileInputRef: InputAreaProps['fileInputRef']; showStopButton: boolean; composerHasContent: boolean; voice?: VoiceInputState;
}) {
  const { uploadingFiles, compact } = state;
  const toolbarRef = useCompactComposerToolbar();
  return <div className="jx-composerToolbar">
    <div className="jx-composerBar" ref={toolbarRef}>
      <div className="jx-composerTools">
        <ComposerAddMenu state={state} editor={editor} options={options} fileInputRef={fileInputRef} />
        {/* A side chat inherits its parent's model, project and approval policy. */}
        {!compact && <ApprovalPill />}
      </div>
      <div className="jx-composerPrimary">
        {/* 上下文用量长在消息列表的错误边界之外：万一算 token 时抛错，让它自己消失，别赔上整页。 */}
        <ContentErrorBoundary fallback={null}>
          <ContextGauge draftKey={state.draftKey} onCompact={options.compactContext} />
        </ContentErrorBoundary>
        {!compact && <ComposerModelMenu />}
        {voice && <VoiceInput voice={voice} />}
        {/* 运行中输入框空着是停止；写了字就变回发送，排进队列而不打断当前回答。 */}
        <ComposerSendButton stopping={showStopButton}
          disabled={voice?.busy || editor.forkPending || uploadingFiles.size > 0 || !composerHasContent}
          onSend={editor.sendFromComposer} onStop={options.abort} />
      </div>
    </div>
  </div>;
}
