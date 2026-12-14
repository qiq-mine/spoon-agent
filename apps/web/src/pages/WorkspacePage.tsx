import { LayoutDashboard } from "lucide-react";
import { copy } from "../copy";
import { Canvas, CanvasEmpty } from "./Canvas";

export function WorkspacePage() {
  return (
    <Canvas title={copy.nav.workspace}>
      <CanvasEmpty description={copy.workspace.homePending} icon={LayoutDashboard} />
    </Canvas>
  );
}
