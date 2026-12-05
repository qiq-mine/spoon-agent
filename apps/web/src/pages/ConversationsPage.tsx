import { copy } from "../copy";
import { Canvas, HonestPanel } from "./Canvas";

export function ConversationsPage() {
  return (
    <Canvas title={copy.nav.conversations}>
      <HonestPanel title={copy.conversation.emptyTitle}>
        <p style={{ margin: 0 }}>{copy.conversation.emptyBody}</p>
      </HonestPanel>
    </Canvas>
  );
}
