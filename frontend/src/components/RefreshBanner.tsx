import type { RefreshProgressState } from "../hooks/useRefreshStream";
import { formatEnumLabel } from "../utils/formatters";

interface RefreshBannerProps {
  refresh: RefreshProgressState;
  companyNameById: ReadonlyMap<string, string>;
  onDismiss: () => void;
}

export function RefreshBanner({ refresh, companyNameById, onDismiss }: RefreshBannerProps) {
  const showBanner = refresh.isRefreshing || refresh.notice !== null;
  if (!showBanner) {
    return null;
  }

  const totalCount = refresh.companies.length;
  const completedCount = refresh.completedCompanies.length;
  const progressPercent =
    totalCount > 0 ? Math.min(100, Math.round((completedCount / totalCount) * 100)) : 0;

  return (
    <section
      className={`refresh-banner refresh-banner--${refresh.noticeTone}`}
      role="status"
      aria-live="polite"
    >
      <div className="refresh-banner__header">
        <div className="refresh-banner__title-row">
          {refresh.isRefreshing && <span className="spinner" aria-hidden="true" />}
          <strong>{refresh.notice ?? "Refreshing companies..."}</strong>
          {refresh.isRefreshing && totalCount > 0 && (
            <span className="refresh-banner__count">
              {completedCount} / {totalCount}
            </span>
          )}
        </div>
        {!refresh.isRefreshing && (
          <button
            type="button"
            className="btn-ghost btn-sm"
            onClick={onDismiss}
            aria-label="Dismiss refresh status"
          >
            Dismiss
          </button>
        )}
      </div>

      {refresh.isRefreshing && totalCount > 0 && (
        <div
          className="progress-track"
          role="progressbar"
          aria-valuenow={progressPercent}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="progress-fill" style={{ width: `${progressPercent}%` }} />
        </div>
      )}

      {(refresh.currentCompanyId || refresh.completedCompanies.length > 0) && (
        <div className="refresh-chips">
          {refresh.completedCompanies.map((item) => (
            <span
              key={item.companyId}
              className={`status-chip status-chip--${item.status}`}
              title={`${companyNameById.get(item.companyId) ?? item.companyId}: ${formatEnumLabel(item.status)} (${item.jobsFound} found, ${item.newJobs} new)`}
            >
              {companyNameById.get(item.companyId) ?? item.companyId}: {item.jobsFound}
              {item.newJobs > 0 ? ` (+${item.newJobs})` : ""}
              {item.status !== "success" ? ` · ${formatEnumLabel(item.status)}` : ""}
            </span>
          ))}
          {refresh.currentCompanyId && (
            <span className="status-chip status-chip--running">
              {companyNameById.get(refresh.currentCompanyId) ?? refresh.currentCompanyId}: fetching...
            </span>
          )}
        </div>
      )}
    </section>
  );
}
