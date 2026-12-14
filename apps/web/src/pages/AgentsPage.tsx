import { Bot, FileText } from "lucide-react";
import { copy } from "../copy";
import { Canvas, CanvasEmpty } from "./Canvas";

export function AgentListPage() {
  return (
    <Canvas title={copy.nav.agents}>
      <CanvasEmpty
        description={copy.agent.emptyBody}
        icon={Bot}
        title={copy.agent.emptyTitle}
      />
    </Canvas>
  );
}

export function AgentDetailPage() {
  return (
    <Canvas title={copy.agent.detailTitle}>
      <CanvasEmpty description={copy.agent.detailBody} icon={FileText} />
    </Canvas>
  );
}
