import { ChatHost } from './customization/ChatHost';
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
