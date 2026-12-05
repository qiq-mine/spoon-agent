import { ConfigProvider } from "@lobehub/ui";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { motion } from "motion/react";
import { App } from "./App";
import { installTheme } from "./theme";
import "@lobehub/ui/theme.css";
import "@lobehub/ui/style.css";
import "@lobehub/ui/global.css";

installTheme();

const root = document.getElementById("root");
if (!root) {
  throw new Error("root element is missing");
}

createRoot(root).render(
  <StrictMode>
    <ConfigProvider locale="zh-CN" motion={motion}>
      <App />
    </ConfigProvider>
  </StrictMode>,
);
