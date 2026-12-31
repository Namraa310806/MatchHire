import { useState } from "react";
import { applyToJob } from "../api/endpoints";
import { ApiError } from "../api/client";

interface Props {
  jobId: number;
  company: string;
}

/**
 * Application flow (SPEC): MatchHire records an outbound application
 * click and returns the official company application URL. The candidate
 * always sees an explicit confirmation that they are leaving MatchHire
 * before the external site opens.
 */
export default function ApplyButton({ jobId, company }: Props) {
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleConfirm = async () => {
    setPending(true);
    setError(null);
    try {
      const { application_url } = await applyToJob(jobId);
      // Open the official destination returned by the backend in a new
      // tab so the candidate keeps their MatchHire session.
      window.open(application_url, "_blank", "noopener,noreferrer");
      setConfirming(false);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.detail
          : "Could not record your application click. Please try again."
      );
    } finally {
      setPending(false);
    }
  };

  if (!confirming) {
    return (
      <div>
        <button type="button" className="btn btn-primary" onClick={() => setConfirming(true)}>
          Apply on company site
        </button>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
      </div>
    );
  }

  return (
    <div className="apply-confirm" role="group" aria-label="Confirm application">
      <p>
        You'll be taken to <strong>{company}</strong>'s official application
        page. MatchHire only records that you clicked through — your
        application is submitted on their website, not here.
      </p>
      <div className="apply-confirm-actions">
        <button
          type="button"
          className="btn btn-primary"
          disabled={pending}
          onClick={handleConfirm}
        >
          {pending ? "Opening…" : "Continue to application"}
        </button>
        <button
          type="button"
          className="btn"
          disabled={pending}
          onClick={() => {
            setConfirming(false);
            setError(null);
          }}
        >
          Cancel
        </button>
      </div>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
