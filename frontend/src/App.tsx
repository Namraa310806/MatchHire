import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "./auth/AuthContext";
import Layout from "./components/Layout";
import LoginPage from "./pages/LoginPage";
import RegisterPage from "./pages/RegisterPage";
import JobsPage from "./pages/JobsPage";
import MatchesPage from "./pages/MatchesPage";
import JobDetailPage from "./pages/JobDetailPage";
import MatchDetailPage from "./pages/MatchDetailPage";
import NotFoundPage from "./pages/NotFoundPage";

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") {
    return (
      <div className="page" role="status" aria-label="Loading">
        <div className="skeleton skeleton-title" />
        <div className="skeleton" />
        <div className="skeleton" />
      </div>
    );
  }
  if (status === "anonymous") {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  }
  return <>{children}</>;
}

export default function App() {
  const { status } = useAuth();
  return (
    <Routes>
      <Route path="/login" element={status === "authenticated" ? <Navigate to="/jobs" replace /> : <LoginPage />} />
      <Route path="/register" element={status === "authenticated" ? <Navigate to="/jobs" replace /> : <RegisterPage />} />
      <Route
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route path="/jobs" element={<JobsPage />} />
        <Route path="/jobs/:id" element={<JobDetailPage />} />
        <Route path="/matches" element={<MatchesPage />} />
        <Route path="/matches/:jobId" element={<MatchDetailPage />} />
        <Route path="/" element={<Navigate to="/jobs" replace />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
