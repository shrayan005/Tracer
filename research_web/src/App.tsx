import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AdminLayout } from "./layout/AdminLayout";
import { AppLayout } from "./layout/AppLayout";
import { ActivityPage } from "./pages/admin/ActivityPage";
import { AdminLoginPage } from "./pages/admin/AdminLoginPage";
import { AiPage } from "./pages/admin/AiPage";
import { DashboardPage } from "./pages/admin/DashboardPage";
import { JobsPage } from "./pages/admin/JobsPage";
import { UserDetailPage } from "./pages/admin/UserDetailPage";
import { UsersPage } from "./pages/admin/UsersPage";
import { AuthPage } from "./pages/AuthPage";
import { ConnectedAppsPage } from "./pages/ConnectedAppsPage";
import { LandingPage } from "./pages/LandingPage";
import { LibraryPage } from "./pages/LibraryPage";
import { NewResearchPage } from "./pages/NewResearchPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { ForgotPasswordPage, ResetPasswordPage } from "./pages/PasswordPages";
import { SearchPage } from "./pages/SearchPage";
import { TopicPage } from "./pages/TopicPage";

export function App() {
  return (
    <Routes>
      <Route path="/" element={<LandingPage />} />
      <Route path="/login" element={<AuthPage mode="login" />} />
      <Route path="/signup" element={<AuthPage mode="signup" />} />
      <Route path="/forgot-password" element={<ForgotPasswordPage />} />
      <Route path="/reset-password" element={<ResetPasswordPage />} />
      <Route path="/app" element={<AppLayout />}>
        <Route index element={<LibraryPage />} />
        <Route path="new" element={<NewResearchPage />} />
        <Route path="search" element={<SearchPage />} />
        <Route path="connected-apps" element={<ConnectedAppsPage />} />
        <Route path="topics/:topicId" element={<TopicPage />} />
        <Route path="topics/:topicId/papers/:rank" element={<TopicPage />} />
        <Route path="topics/:topicId/uploads/:paperId" element={<TopicPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
      {/* the admin panel: separate admin accounts, its own login and layout (never inside the research app) */}
      <Route path="/admin/login" element={<AdminLoginPage />} />
      <Route path="/admin" element={<AdminLayout />}>
        <Route index element={<DashboardPage />} />
        <Route path="users" element={<UsersPage />} />
        <Route path="users/:userId" element={<UserDetailPage />} />
        <Route path="jobs" element={<JobsPage />} />
        <Route path="ai" element={<AiPage />} />
        <Route path="activity" element={<ActivityPage />} />
        <Route path="*" element={<Navigate to="/admin" replace />} />
      </Route>
      {/* links from before the landing page (7.8): /topics/12 -> /app/topics/12 */}
      <Route path="/topics/*" element={<ToApp />} />
      <Route path="/new" element={<ToApp />} />
      <Route path="/search" element={<ToApp />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

function ToApp() {
  const { pathname, search } = useLocation();
  return <Navigate to={`/app${pathname}${search}`} replace />;
}
