interface Props {
  page: number;
  hasNext: boolean;
  hasPrev: boolean;
  onPage: (page: number) => void;
  disabled?: boolean;
}

export default function Pagination({ page, hasNext, hasPrev, onPage, disabled }: Props) {
  return (
    <nav className="pagination" aria-label="Pagination">
      <button
        type="button"
        disabled={!hasPrev || disabled}
        onClick={() => onPage(page - 1)}
      >
        Previous
      </button>
      <span className="pagination-page" aria-current="page">
        Page {page}
      </span>
      <button
        type="button"
        disabled={!hasNext || disabled}
        onClick={() => onPage(page + 1)}
      >
        Next
      </button>
    </nav>
  );
}
