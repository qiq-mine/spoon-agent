import { Navigate, useParams } from "react-router";
import { copy } from "../copy";
import { Canvas, HonestPanel } from "./Canvas";

const sections = {
  discover: copy.more.discover,
  knowledge: copy.more.knowledge,
  memory: copy.more.memory,
  usage: copy.more.usage,
  audit: copy.more.audit,
} as const;

type SectionId = keyof typeof sections;

function isSection(value: string | undefined): value is SectionId {
  return value !== undefined && value in sections;
}

export function MorePage() {
  const { section } = useParams();
  if (!isSection(section)) {
    return <Navigate replace to="/more/discover" />;
  }

  return (
    <Canvas title={copy.wave1.title}>
      <HonestPanel title={sections[section]}>
        <p style={{ margin: 0 }}>{copy.wave1.body}</p>
      </HonestPanel>
    </Canvas>
  );
}
