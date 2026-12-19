import { type ReactNode } from 'react';
import { ChatRuntimeProvider } from '@hugagent/chat-sdk/react';
import { ChatCustomizationRoot, hasChatCustomization } from './customization/ChatCustomization';
import { useHostChatRuntime } from './customization/useChatRuntime';
import { AppAuthGate } from './components/AppAuthGate';
import { AppWorkspace } from './components/AppWorkspace';
import { useAppController } from './hooks/useAppController';
import { ChatStreamingContext } from './hooks/chatStreamingContext';
export default function App() {
  const state = useAppController();
  return <AppAuthGate><ChatHost state={state}>
    <ChatStreamingContext.Provider value={state.streaming}><AppWorkspace state={state} /></ChatStreamingContext.Provider>
  </ChatHost></AppAuthGate>;
}

type HostProps = { state: ReturnType<typeof useAppController>; children: ReactNode };

/** The runtime view mirrors the whole conversation and draft. Only a customization reads it,
 *  and the selection is fixed at build time, so the default build never builds it. */
function CustomizedChatHost({ state, children }: HostProps) {
  const runtime = useHostChatRuntime(state);
  return <ChatRuntimeProvider value={runtime}>
    <ChatCustomizationRoot>{children}</ChatCustomizationRoot>
  </ChatRuntimeProvider>;
}

function ChatHost(props: HostProps) {
  if (hasChatCustomization) return <CustomizedChatHost {...props} />;
  return <ChatCustomizationRoot>{props.children}</ChatCustomizationRoot>;
}
