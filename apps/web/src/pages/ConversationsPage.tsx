import { MessageSquare } from "lucide-react";
import { copy } from "../copy";
import { Canvas, CanvasEmpty } from "./Canvas";

export function ConversationsPage() {
  return (
    <Canvas title={copy.nav.conversations}>
      <CanvasEmpty
        description={copy.conversation.emptyBody}
        icon={MessageSquare}
        title={copy.conversation.emptyTitle}
      />
    </Canvas>
  );
}
