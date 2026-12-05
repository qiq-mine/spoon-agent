import { copy } from "../copy";
import { Canvas } from "./Canvas";

export function WorkspacePage() {
  return (
    <Canvas description={copy.workspace.homePending} title={copy.nav.workspace} />
  );
}
