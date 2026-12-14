import { Brain, ChartColumn, Compass, Library, ScrollText } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Navigate, useParams } from "react-router";
import { copy } from "../copy";
import { Canvas, CanvasEmpty } from "./Canvas";

const sections = {
  discover: { icon: Compass, label: copy.more.discover },
  knowledge: { icon: Library, label: copy.more.knowledge },
  memory: { icon: Brain, label: copy.more.memory },
  usage: { icon: ChartColumn, label: copy.more.usage },
  audit: { icon: ScrollText, label: copy.more.audit },
} as const satisfies Record<string, { icon: LucideIcon; label: string }>;

type SectionId = keyof typeof sections;

function isSection(value: string | undefined): value is SectionId {
  return value !== undefined && value in sections;
}

export function MorePage() {
  const { section } = useParams();
  if (!isSection(section)) {
    return <Navigate replace to="/more/discover" />;
  }

  const current = sections[section];
  return (
    <Canvas title={copy.wave1.title}>
      <CanvasEmpty description={copy.wave1.body} icon={current.icon} title={current.label} />
    </Canvas>
  );
}
