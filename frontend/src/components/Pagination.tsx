interface PaginationProps {
  total: number;
  limit: number;
  offset: number;
  onOffsetChange: (nextOffset: number) => void;
  onLimitChange: (nextLimit: number) => void;
}

const PAGE_SIZE_OPTIONS = [25, 50, 100];

export function Pagination({
  total,
  limit,
  offset,
  onOffsetChange,
  onLimitChange,
}: PaginationProps) {
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const currentPage = Math.min(totalPages, Math.floor(offset / limit) + 1);
  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(total, offset + limit);

  const canPrev = offset > 0;
  const canNext = offset + limit < total;

  return (
    <nav className="pagination" aria-label="Job list pagination">
      <div className="pagination__summary">
        {total === 0 ? (
          <span>Showing 0 jobs</span>
        ) : (
          <span>
            Showing <strong>{rangeStart}</strong>–<strong>{rangeEnd}</strong> of{" "}
            <strong>{total}</strong> jobs
          </span>
        )}
      </div>

      <div className="pagination__controls">
        <label className="pagination__size">
          <span>Per page</span>
          <select
            value={limit}
            onChange={(e) => onLimitChange(Number(e.target.value))}
            aria-label="Jobs per page"
          >
            {PAGE_SIZE_OPTIONS.map((size) => (
              <option key={size} value={size}>
                {size}
              </option>
            ))}
          </select>
        </label>

        <div className="pagination__buttons">
          <button
            type="button"
            disabled={!canPrev}
            onClick={() => onOffsetChange(0)}
          >
            First
          </button>
          <button
            type="button"
            disabled={!canPrev}
            onClick={() => onOffsetChange(Math.max(0, offset - limit))}
          >
            Previous
          </button>
          <span className="pagination__page">
            Page {currentPage} of {totalPages}
          </span>
          <button
            type="button"
            disabled={!canNext}
            onClick={() => onOffsetChange(offset + limit)}
          >
            Next
          </button>
          <button
            type="button"
            disabled={!canNext}
            onClick={() => onOffsetChange((totalPages - 1) * limit)}
          >
            Last
          </button>
        </div>
      </div>
    </nav>
  );
}
