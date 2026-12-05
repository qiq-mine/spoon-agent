import { Flexbox } from "@lobehub/ui";
import { PageHeader, Surface } from "@lobehub/ui/dashboard";
import type { ReactNode } from "react";
import { tokens } from "../theme";

export function Canvas({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children?: ReactNode;
}) {
  return (
    <Flexbox
      className="spoon-canvas"
      direction="vertical"
      gap={tokens.canvasBlockGap}
      padding={tokens.shellPadding}
    >
      <PageHeader description={description} title={title} />
      {children}
    </Flexbox>
  );
}

export function HonestPanel({
  title,
  children,
}: {
  title?: string;
  children?: ReactNode;
}) {
  return (
    <Surface className="spoon-panel" padded title={title}>
      {children ? <div className="spoon-copy">{children}</div> : null}
    </Surface>
  );
}
