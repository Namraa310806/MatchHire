import { Link } from "react-router-dom";

export default function NotFoundPage() {
  return (
    <div className="page">
      <div className="state-box state-empty">
        <h1>Page not found</h1>
        <p>
          <Link to="/jobs">Go to job search</Link>
        </p>
      </div>
    </div>
  );
}
