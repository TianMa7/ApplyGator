import { useCallback, useEffect, useMemo, useState } from "react";
import {
  listCompanies,
  listFetchRuns,
  listJobs,
  updateJob,
  type CompanyRead,
  type JobDetail,
  type JobSummary,
  type JobUserStatus,
} from "./api/generated";
import { CompaniesHealthView } from "./components/CompaniesHealthView";
import { JobDetailDrawer } from "./components/JobDetailDrawer";
import {
  DEFAULT_JOB_FILTERS,
  JobFilters,
  type JobFilterState,
} from "./components/JobFilters";
import { Pagination } from "./components/Pagination";
import { RefreshBanner } from "./components/RefreshBanner";
import { useRefreshStream } from "./hooks/useRefreshStream";
import {
  JOB_STATUS_OPTIONS,
  formatDate,
  formatEnumLabel,
} from "./utils/formatters";

type ActiveTab = "jobs" | "health";

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

export function App() {
  const [activeTab, setActiveTab] = useState<ActiveTab>("jobs");
  const [companies, setCompanies] = useState<CompanyRead[]>([]);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [limit, setLimit] = useState(50);
  const [offset, setOffset] = useState(0);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [filters, setFilters] = useState<JobFilterState>(DEFAULT_JOB_FILTERS);
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const [healthAlertCount, setHealthAlertCount] = useState(0);

  const debouncedSearch = useDebouncedValue(filters.search.trim(), 250);
  const debouncedRole = useDebouncedValue(filters.role.trim(), 250);
  const debouncedLocation = useDebouncedValue(filters.location.trim(), 250);
  const debouncedDuration = useDebouncedValue(filters.duration.trim(), 250);

  const handleRunFinished = useCallback(() => {
    setRefreshToken((prev) => prev + 1);
  }, []);

  const refresh = useRefreshStream(handleRunFinished);

  const companyNameById = useMemo(
    () => new Map(companies.map((c) => [c.id, c.name])),
    [companies],
  );

  const loadCompanies = useCallback(async () => {
    try {
      const res = await listCompanies();
      if (res.data) {
        setCompanies(res.data);
      }
    } catch {
      // Non-fatal: company dropdown falls back to company_id
    }
  }, []);

  const loadHealthAlertCount = useCallback(async () => {
    try {
      const res = await listFetchRuns({ query: { limit: 25 } });
      if (res.data) {
        const latestByCompany = new Map<string, (typeof res.data)[number]>();
        for (const run of res.data) {
          if (!latestByCompany.has(run.company_id)) {
            latestByCompany.set(run.company_id, run);
          }
        }
        let alerts = 0;
        for (const run of latestByCompany.values()) {
          if (run.status === "failed" || run.status === "anomaly_detected") {
            alerts += 1;
          }
        }
        setHealthAlertCount(alerts);
      }
    } catch {
      // Ignore badge count fetch errors
    }
  }, []);

  useEffect(() => {
    void loadCompanies();
    void loadHealthAlertCount();
  }, [loadCompanies, loadHealthAlertCount, refreshToken]);

  const fetchJobs = useCallback(async () => {
    setJobsLoading(true);
    setJobsError(null);
    try {
      const isSavedParam =
        filters.isSaved === "true" ? true : filters.isSaved === "false" ? false : undefined;

      const res = await listJobs({
        query: {
          company_id: filters.companyId || undefined,
          role: debouncedRole || undefined,
          position_type: filters.positionType || undefined,
          work_type: filters.workType || undefined,
          location: debouncedLocation || undefined,
          duration: debouncedDuration || undefined,
          company_state: filters.companyState,
          status: filters.status || undefined,
          is_saved: isSavedParam,
          search: debouncedSearch || undefined,
          limit,
          offset,
        },
      });

      if (res.data) {
        setJobs(res.data.items);
        setTotal(res.data.total);
        if (res.data.total > 0 && offset >= res.data.total) {
          const lastValidOffset = Math.floor((res.data.total - 1) / limit) * limit;
          setOffset(lastValidOffset);
        }
      } else {
        setJobsError("Failed to load jobs.");
      }
    } catch {
      setJobsError("Network error while loading jobs.");
    } finally {
      setJobsLoading(false);
    }
  }, [
    filters.companyId,
    filters.positionType,
    filters.workType,
    filters.companyState,
    filters.status,
    filters.isSaved,
    debouncedSearch,
    debouncedRole,
    debouncedLocation,
    debouncedDuration,
    limit,
    offset,
  ]);

  useEffect(() => {
    void fetchJobs();
  }, [fetchJobs, refreshToken]);

  function handleFiltersChange(next: JobFilterState) {
    setFilters(next);
    setOffset(0);
  }

  function handleFiltersReset() {
    setFilters(DEFAULT_JOB_FILTERS);
    setOffset(0);
  }

  function handleLimitChange(nextLimit: number) {
    setLimit(nextLimit);
    setOffset(0);
  }

  function handleSelectCompanyJobs(companyId: string) {
    setFilters((prev) => ({ ...prev, companyId }));
    setOffset(0);
    setActiveTab("jobs");
  }

  const handleStatusChange = useCallback(
    async (jobId: number, status: JobUserStatus): Promise<JobDetail | null> => {
      const res = await updateJob({
        path: { job_id: jobId },
        body: { status },
      });
      if (res.data) {
        const updated = res.data;
        setJobs((prev) =>
          prev.map((item) => (item.id === jobId ? { ...item, status: updated.status } : item)),
        );
        return updated;
      }
      return null;
    },
    [],
  );

  const handleToggleSaved = useCallback(
    async (jobId: number, nextSaved: boolean): Promise<JobDetail | null> => {
      const res = await updateJob({
        path: { job_id: jobId },
        body: { is_saved: nextSaved },
      });
      if (res.data) {
        const updated = res.data;
        setJobs((prev) =>
          prev.map((item) =>
            item.id === jobId ? { ...item, is_saved: updated.is_saved } : item,
          ),
        );
        return updated;
      }
      return null;
    },
    [],
  );

  return (
    <main className="container">
      <header className="header">
        <div>
          <div className="brand-row">
            <h1>ApplyGator</h1>
            <span
              className={`sse-dot ${refresh.streamConnected ? "sse-dot--live" : "sse-dot--offline"}`}
              title={
                refresh.streamConnected
                  ? "Live SSE event stream connected"
                  : "SSE stream reconnecting..."
              }
            />
          </div>
          <p className="job-meta">
            {total} {filters.companyState} {total === 1 ? "job" : "jobs"} matching filters ·{" "}
            {companies.length} {companies.length === 1 ? "company" : "companies"} configured
          </p>
        </div>

        <div className="header-actions">
          <nav className="tabs" aria-label="Dashboard views">
            <button
              type="button"
              className={`tab-btn ${activeTab === "jobs" ? "tab-btn--active" : ""}`}
              onClick={() => setActiveTab("jobs")}
            >
              Jobs
            </button>
            <button
              type="button"
              className={`tab-btn ${activeTab === "health" ? "tab-btn--active" : ""}`}
              onClick={() => setActiveTab("health")}
            >
              Companies &amp; Health
              {healthAlertCount > 0 && (
                <span className="tab-alert-badge" title="Companies with failed or anomaly latest runs">
                  {healthAlertCount}
                </span>
              )}
            </button>
          </nav>

          <button
            type="button"
            className="primary"
            disabled={refresh.isRefreshing || refresh.isTriggering}
            onClick={() => void refresh.startRefresh()}
          >
            {refresh.isRefreshing
              ? "Refreshing..."
              : refresh.isTriggering
                ? "Starting..."
                : "Refresh Now"}
          </button>
        </div>
      </header>

      <RefreshBanner
        refresh={refresh}
        companyNameById={companyNameById}
        onDismiss={refresh.dismissNotice}
      />

      {activeTab === "jobs" ? (
        <>
          <JobFilters
            filters={filters}
            companies={companies}
            onChange={handleFiltersChange}
            onReset={handleFiltersReset}
          />

          <Pagination
            total={total}
            limit={limit}
            offset={offset}
            onOffsetChange={setOffset}
            onLimitChange={handleLimitChange}
          />

          {jobsError && <p className="error-state">{jobsError}</p>}

          {jobsLoading && jobs.length === 0 ? (
            <p className="muted-state">Loading jobs...</p>
          ) : !jobsLoading && !jobsError && jobs.length === 0 ? (
            <div className="empty-state">
              <p>No jobs match the current filters.</p>
              <button type="button" onClick={handleFiltersReset}>
                Reset Filters
              </button>
            </div>
          ) : (
            <section className={`job-list ${jobsLoading ? "job-list--loading" : ""}`}>
              {jobs.map((job) => (
                <article key={job.id} className="job-card">
                  <div className="job-card__main">
                    <div className="job-card__title-row">
                      <button
                        type="button"
                        className="job-title-btn"
                        onClick={() => setSelectedJobId(job.id)}
                      >
                        {job.title}
                      </button>
                      {job.status === "unseen" && <span className="badge">NEW</span>}
                      {job.company_state === "expired" && (
                        <span className="pill pill--expired">Expired</span>
                      )}
                      {job.enrichment_status === "pending" && (
                        <span className="pill pill--enrichment-pending">Enriching</span>
                      )}
                    </div>

                    <div className="job-meta job-meta--spaced">
                      <strong>{companyNameById.get(job.company_id) ?? job.company_id}</strong>
                      {job.role && <span> · {job.role}</span>}
                      <span> · {job.location ?? "Location TBD"}</span>
                      <span> · {formatEnumLabel(job.work_type, "Work type TBD")}</span>
                      <span> · {formatEnumLabel(job.position_type, "Position TBD")}</span>
                      {job.duration && <span> · {job.duration}</span>}
                      {job.posted_date && <span> · Posted {formatDate(job.posted_date)}</span>}
                    </div>
                  </div>

                  <div className="job-card__actions">
                    <button
                      type="button"
                      className="btn-sm"
                      onClick={() => setSelectedJobId(job.id)}
                    >
                      Details
                    </button>
                    <a
                      href={job.canonical_url}
                      target="_blank"
                      rel="noreferrer"
                      className="button-link btn-sm"
                      title="Open original posting"
                    >
                      Apply ↗
                    </a>
                    <button
                      type="button"
                      className={`btn-sm ${job.is_saved ? "btn-saved" : ""}`}
                      onClick={() => void handleToggleSaved(job.id, !job.is_saved)}
                    >
                      {job.is_saved ? "★ Saved" : "☆ Save"}
                    </button>
                    <select
                      aria-label={`Status for ${job.title}`}
                      value={job.status}
                      onChange={(e) =>
                        void handleStatusChange(job.id, e.target.value as JobUserStatus)
                      }
                    >
                      {JOB_STATUS_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </article>
              ))}
            </section>
          )}

          {total > 0 && (
            <Pagination
              total={total}
              limit={limit}
              offset={offset}
              onOffsetChange={setOffset}
              onLimitChange={handleLimitChange}
            />
          )}
        </>
      ) : (
        <CompaniesHealthView
          companies={companies}
          refreshToken={refreshToken}
          isRefreshing={refresh.isRefreshing || refresh.isTriggering}
          activeCompanyId={refresh.currentCompanyId}
          onSyncCompany={refresh.startRefresh}
          onReloadCompanies={loadCompanies}
          onSelectCompanyJobs={handleSelectCompanyJobs}
        />
      )}

      <JobDetailDrawer
        jobId={selectedJobId}
        companyNameById={companyNameById}
        onClose={() => setSelectedJobId(null)}
        onStatusChange={handleStatusChange}
        onToggleSaved={handleToggleSaved}
      />
    </main>
  );
}

export default App;
