import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { AgentDetailPage, AgentListPage } from "./pages/AgentsPage";
import { ConversationsPage } from "./pages/ConversationsPage";
import { LoginPage } from "./pages/LoginPage";
import { MorePage } from "./pages/MorePage";
import { SettingsPage } from "./pages/SettingsPage";
import { WorkspacePage } from "./pages/WorkspacePage";
import { Shell } from "./shell/Shell";

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<LoginPage />} path="/login" />
        <Route
          element={
            <Shell>
              <Routes>
                <Route element={<ConversationsPage />} path="/conversations" />
                <Route element={<AgentListPage />} path="/agents" />
                <Route element={<AgentDetailPage />} path="/agents/:id" />
                <Route element={<WorkspacePage />} path="/workspace" />
                <Route element={<SettingsPage />} path="/settings" />
                <Route element={<MorePage />} path="/more/:section" />
                <Route element={<Navigate replace to="/conversations" />} path="/" />
                <Route element={<Navigate replace to="/conversations" />} path="*" />
              </Routes>
            </Shell>
          }
          path="/*"
        />
      </Routes>
    </BrowserRouter>
  );
}
