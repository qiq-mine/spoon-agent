import { Empty, Flexbox } from "@lobehub/ui";
import { PageHeader } from "@lobehub/ui/dashboard";
import type { LucideIcon } from "lucide-react";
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
      flex={1}
      gap={tokens.canvasBlockGap}
      height="100%"
      padding={tokens.shellPadding}
    >
      <PageHeader description={description} title={title} />
      {children}
    </Flexbox>
  );
}

export function CanvasEmpty({
  title,
  description,
  icon,
}: {
  title?: string;
  description: string;
  icon: LucideIcon;
}) {
  return (
    <Flexbox align="center" className="spoon-canvas-stage" flex={1} justify="center">
      <Empty
        align="center"
        description={description}
        descriptionProps={{
          fontSize: tokens.fontSizeBody,
          lineHeight: tokens.lineHeight,
          style: { color: tokens.textSecondary, fontFamily: tokens.fontFamily },
        }}
        icon={icon}
        iconColor={tokens.textSecondary}
        title={title}
        titleProps={{
          fontSize: tokens.fontSizeBody,
          lineHeight: tokens.lineHeight,
          style: { color: tokens.textPrimary, fontFamily: tokens.fontFamily },
          weight: "bold",
        }}
      />
    </Flexbox>
  );
}
