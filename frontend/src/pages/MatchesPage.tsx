import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchMatchFeed } from "../api/endpoints";
import { ApiError } from "../api/client";
import JobCard from "../components/JobCard";
import Pagination from "../components/Pagination";
import { EmptyState, ErrorState, LoadingSkeleton } from "../components/States";

const PAGE_SIZE = 20;
// Conservative refresh while matching is pending; paused when the tab is
// hidden and stopped automatically on unmount.
const PENDING_REFETCH_MS = 30_000;

export default function MatchesPage() {
  const [page, setPage] = useState(1);

  const query = useQuery({
    queryKey: ["matches", page],
    queryFn: () => fetchMatchFeed(page, PAGE_SIZE),
    refetchInterval: (q) =>
      q.state.data?.status === "pending" ? PENDING_REFETCH_MS : false,
  });

  const data = query.data;

  return (
    <div className="page">
      <div className="page-header">
        <h1>Your matches</h1>
        <p className="page-subtitle">
          Jobs ranked by how well they fit your profile. Sponsored listings
          are labeled and do not change your match percentage.
        </p>
      </div>

      {query.isPending && <LoadingSkeleton />}
      {query.isError && (
        <ErrorState
          message={
            query.error instanceof ApiError
              ? query.error.detail
              : "Could not load your matches. Please try again."
          }
          onRetry={() => query.refetch()}
        />
      )}
      {data && (
        <>
          {data.status === "pending" && (
            <div className="notice" role="status">
              <p>
                We're refreshing your matches — your profile or the job
                listings changed recently. Scores shown are from the last
                completed run and will update automatically.
              </p>
            </div>
          )}
          <p className="result-count" role="status">
            {data.count} match{data.count === 1 ? "" : "es"}
          </p>
          {data.results.length === 0 ? (
            <EmptyState title="No matches yet">
              <p>
                Matches are generated automatically from your profile and
                active job listings. Check back soon.
              </p>
            </EmptyState>
          ) : (
            <ul className="job-list">
              {data.results.map((item) => (
                <JobCard
                  key={item.id}
                  job={item}
                  matchPercentage={item.match_percentage}
                  to={`/matches/${item.id}`}
                />
              ))}
            </ul>
          )}
          {(data.next || data.previous) && (
            <Pagination
              page={page}
              hasNext={data.next !== null}
              hasPrev={data.previous !== null}
              onPage={setPage}
              disabled={query.isFetching}
            />
          )}
        </>
      )}
    </div>
  );
}
