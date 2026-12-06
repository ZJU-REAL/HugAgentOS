import { type ReactNode } from 'react';
import { ChatRuntimeProvider } from '@hugagent/chat-sdk/react';
import type { useAppController } from '../hooks/useAppController';
import { ChatCustomizationRoot, hasChatCustomization } from './ChatCustomization';
import { useHostChatRuntime } from './useChatRuntime';

type HostProps = { state: ReturnType<typeof useAppController>; children: ReactNode };

/** The runtime view mirrors the whole conversation and draft. Only a customization reads it,
 *  and the selection is fixed at build time, so the default build never builds it. */
function CustomizedChatHost({ state, children }: HostProps) {
  const runtime = useHostChatRuntime(state);
  return <ChatRuntimeProvider value={runtime}>
    <ChatCustomizationRoot>{children}</ChatCustomizationRoot>
  </ChatRuntimeProvider>;
}

export function ChatHost(props: HostProps) {
  if (hasChatCustomization) return <CustomizedChatHost {...props} />;
  return <ChatCustomizationRoot>{props.children}</ChatCustomizationRoot>;
}
