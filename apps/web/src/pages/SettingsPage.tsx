import { PageTabs } from "@lobehub/ui/dashboard";
import { useState } from "react";
import { copy } from "../copy";
import { Canvas } from "./Canvas";

type Pane = "general" | "members" | "profile";

const panes: { value: Pane; label: string }[] = [
  { value: "general", label: copy.settings.general },
  { value: "members", label: copy.settings.members },
  { value: "profile", label: copy.settings.profile },
];

export function SettingsPage() {
  const [pane, setPane] = useState<Pane>("general");

  return (
    <Canvas title={copy.nav.settings}>
      <PageTabs
        label={copy.nav.settings}
        onChange={setPane}
        tabs={panes.map((item) => ({
          content: (
            <p className="spoon-copy" style={{ margin: 0 }}>
              {copy.settings.pending}
            </p>
          ),
          label: item.label,
          value: item.value,
        }))}
        value={pane}
      />
    </Canvas>
  );
}
