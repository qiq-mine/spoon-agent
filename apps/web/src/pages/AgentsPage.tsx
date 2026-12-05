import { copy } from "../copy";
import { Canvas, HonestPanel } from "./Canvas";

export function AgentListPage() {
  return (
    <Canvas title={copy.nav.agents}>
      <HonestPanel title={copy.agent.emptyTitle}>
        <p style={{ margin: 0 }}>{copy.agent.emptyBody}</p>
      </HonestPanel>
    </Canvas>
  );
}

export function AgentDetailPage() {
  return (
    <Canvas description={copy.agent.emptyBody} title={copy.nav.agents}>
      <p className="spoon-copy" style={{ margin: 0 }}>
        {copy.settings.pending}
      </p>
    </Canvas>
  );
}
