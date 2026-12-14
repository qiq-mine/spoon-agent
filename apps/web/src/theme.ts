import { setLobeTheme } from "@lobehub/ui";

/** LobeUI preset applied by setLobeTheme. Not an antd default and not a single #1677ff override. */
export const lobeThemePreset = {
  name: "spoon-console",
  appearance: "light",
  primaryColor: "geekblue",
  neutralColor: "slate",
} as const;

/**
 * Product tokens. Canvas type, color, and spacing read these values.
 * Accent matches the geekblue preset's light step 9 so shell chrome and page marks agree.
 */
export const tokens = {
  fontFamily:
    '"Segoe UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", sans-serif',
  fontSizeBody: 15,
  fontSizeHeading: 22,
  lineHeight: 1.65,
  pageBackground: "#eef2f6",
  textPrimary: "#111111",
  textSecondary: "#484a4d",
  border: "#d5d8dc",
  accent: "#0072f5",
  shellPadding: 28,
  navItemGap: 6,
  canvasBlockGap: 20,
} as const;

export function themeCss(): string {
  const t = tokens;
  return `
    :root {
      --spoon-font-family: ${t.fontFamily};
      --spoon-font-size-body: ${t.fontSizeBody}px;
      --spoon-font-size-heading: ${t.fontSizeHeading}px;
      --spoon-line-height: ${t.lineHeight};
      --spoon-page-background: ${t.pageBackground};
      --spoon-text-primary: ${t.textPrimary};
      --spoon-text-secondary: ${t.textSecondary};
      --spoon-border: ${t.border};
      --spoon-accent: ${t.accent};
      --spoon-shell-padding: ${t.shellPadding}px;
      --spoon-nav-item-gap: ${t.navItemGap}px;
      --spoon-canvas-block-gap: ${t.canvasBlockGap}px;
    }

    html,
    body,
    #root {
      height: 100%;
    }

    body {
      margin: 0;
      font-family: var(--spoon-font-family);
      font-size: var(--spoon-font-size-body);
      line-height: var(--spoon-line-height);
      color: var(--spoon-text-primary);
      background: var(--spoon-page-background);
    }

    #root {
      min-height: 100%;
    }

    [data-console-shell],
    [data-auth-layout] {
      font-family: var(--spoon-font-family);
      color: var(--spoon-text-primary);
    }

    .lobe-dashboard-console-shell__main {
      min-width: 0;
      display: flex;
      flex-direction: column;
      background: #ffffff;
    }

    .lobe-dashboard-console-shell__workspace {
      min-width: 0;
    }

    .spoon-nav .lobe-dashboard-console-nav__top-items,
    .spoon-nav .lobe-dashboard-console-nav__group-items {
      display: flex;
      flex-direction: column;
      gap: var(--spoon-nav-item-gap);
    }

    .spoon-canvas {
      box-sizing: border-box;
      flex: 1;
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 100%;
      max-width: 100%;
      overflow-wrap: anywhere;
    }

    .spoon-canvas-stage {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      min-width: 0;
      min-height: 240px;
      padding-block: var(--spoon-canvas-block-gap);
    }

    .spoon-canvas-stage .lobe-empty {
      width: min(100%, 28rem);
      max-width: 100%;
      font-family: var(--spoon-font-family);
    }

    .spoon-canvas-stage .lobe-empty__title,
    .spoon-canvas-stage .lobe-empty__description {
      font-family: var(--spoon-font-family);
      line-height: var(--spoon-line-height);
    }

    .spoon-canvas .lobe-dashboard-page-header__title,
    .lobe-dashboard-auth-layout__title {
      font-family: var(--spoon-font-family);
      font-size: var(--spoon-font-size-heading);
      line-height: var(--spoon-line-height);
      color: var(--spoon-text-primary);
    }

    .spoon-canvas .lobe-dashboard-page-header__description,
    .spoon-copy {
      font-family: var(--spoon-font-family);
      font-size: var(--spoon-font-size-body);
      line-height: var(--spoon-line-height);
      color: var(--spoon-text-secondary);
    }

    .lobe-dashboard-auth-layout__description {
      font-family: var(--spoon-font-family);
      font-size: var(--spoon-font-size-body);
      line-height: var(--spoon-line-height);
      color: var(--spoon-text-secondary);
      font-weight: 400;
    }

    .spoon-field {
      display: flex;
      flex-direction: column;
      gap: 8px;
      min-width: 0;
      font-family: var(--spoon-font-family);
      font-size: var(--spoon-font-size-body);
      line-height: var(--spoon-line-height);
      color: var(--spoon-text-primary);
    }

    .spoon-fields {
      display: flex;
      flex-direction: column;
      gap: var(--spoon-canvas-block-gap);
    }
  `;
}

export function installTheme(): void {
  setLobeTheme({
    appearance: lobeThemePreset.appearance,
    primaryColor: lobeThemePreset.primaryColor,
    neutralColor: lobeThemePreset.neutralColor,
  });
  document.documentElement.dataset.spoonTheme = lobeThemePreset.name;
  const style = document.createElement("style");
  style.dataset.spoonTokens = lobeThemePreset.name;
  style.textContent = themeCss();
  document.head.appendChild(style);
}
