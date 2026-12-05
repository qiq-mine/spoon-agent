import { ConsoleBrand, ConsoleNav, ConsoleShell } from "@lobehub/ui/dashboard";
import {
  Bot,
  ChartColumn,
  Compass,
  Ellipsis,
  LayoutDashboard,
  Library,
  MessageSquare,
  ScrollText,
  Settings,
  Brain,
} from "lucide-react";
import type { ReactNode } from "react";
import { useLocation } from "react-router";
import { copy } from "../copy";
import { Mark } from "./Mark";
import { renderBrandLink, renderNavLink } from "./links";

const primaryItems = [
  { href: "/conversations", icon: MessageSquare, label: copy.nav.conversations },
  { href: "/agents", icon: Bot, label: copy.nav.agents },
  { href: "/workspace", icon: LayoutDashboard, label: copy.nav.workspace },
  { href: "/settings", icon: Settings, label: copy.nav.settings, end: true },
];

const moreGroup = {
  key: "more",
  label: copy.nav.more,
  icon: Ellipsis,
  items: [
    { href: "/more/discover", icon: Compass, label: copy.more.discover, end: true },
    { href: "/more/knowledge", icon: Library, label: copy.more.knowledge, end: true },
    { href: "/more/memory", icon: Brain, label: copy.more.memory, end: true },
    { href: "/more/usage", icon: ChartColumn, label: copy.more.usage, end: true },
    { href: "/more/audit", icon: ScrollText, label: copy.more.audit, end: true },
  ],
};

export function Shell({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();

  return (
    <ConsoleShell
      collapseLabel={copy.shell.collapse}
      expandLabel={copy.shell.expand}
      openNavigationLabel={copy.shell.openNav}
      closeNavigationLabel={copy.shell.closeNav}
      skipToContentLabel={copy.shell.skip}
      storageKey="spoon-shell"
      brand={
        <ConsoleBrand
          href="/conversations"
          label={copy.shell.title}
          logo={<Mark />}
          renderLink={renderBrandLink}
          title={copy.shell.title}
        />
      }
      navigation={
        <ConsoleNav
          className="spoon-nav"
          items={primaryItems}
          label={copy.shell.primaryNav}
          pathname={pathname}
          renderLink={renderNavLink}
        />
      }
      footer={
        <ConsoleNav
          className="spoon-nav"
          defaultExpanded="active"
          groups={[moreGroup]}
          label={copy.nav.more}
          pathname={pathname}
          renderLink={renderNavLink}
        />
      }
    >
      {children}
    </ConsoleShell>
  );
}
