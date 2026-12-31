import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

export default function Layout() {
  const { logout } = useAuth();
  const navigate = useNavigate();

  const handleLogout = async () => {
    await logout();
    navigate("/login", { replace: true });
  };

  return (
    <div className="app">
      <header className="app-header">
        <NavLink to="/jobs" className="brand">
          MatchHire
        </NavLink>
        <nav className="main-nav" aria-label="Primary">
          <NavLink to="/jobs">Find jobs</NavLink>
          <NavLink to="/matches">My matches</NavLink>
          <button type="button" className="link-button" onClick={handleLogout}>
            Log out
          </button>
        </nav>
      </header>
      <main className="app-main">
        <Outlet />
      </main>
    </div>
  );
}
