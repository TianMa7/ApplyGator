import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  listCompanies,
  listJobs,
  updateJob,
  type CompanyRead,
  type FetchRunRead,
  type JobDetail,
  type JobSummary,
  type JobUserStatus,
} from "./api/generated";
import { AuthGate } from "./components/AuthGate";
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
  formatCountryLabel,
  formatDate,
  formatDisciplineLabel,
  formatPayRange,
  formatWorkplaceLabel,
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

function Dashboard() {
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
  const fetchJobsSeqRef = useRef(0);

  const debouncedSearch = useDebouncedValue(filters.search.trim(), 250);
  const debouncedLocation = useDebouncedValue(filters.location.trim(), 250);
  const debouncedPayMin = useDebouncedValue(filters.payMin.trim(), 250);

  const handleRunFinished = useCallback(() => {
    setRefreshToken((prev) => prev + 1);
  }, []);

  const refresh = useRefreshStream(handleRunFinished);

  const companyNameById = useMemo(
    () => new Map(companies.map((c) => [c.id, c.name])),
    [companies],
  );
  const companySizeTierById = useMemo(
    () =>
      new Map(
        companies
          .filter((c): c is CompanyRead & { size_tier: NonNullable<CompanyRead["size_tier"]> } =>
            Boolean(c.size_tier),
          )
          .map((c) => [c.id, c.size_tier]),
      ),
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
      const res = await fetch("/api/v1/fetch-runs?latest_only=true", {
        credentials: "same-origin",
      });
      if (!res.ok) {
        return;
      }
      const data = (await res.json()) as FetchRunRead[];
      if (Array.isArray(data)) {
        let alerts = 0;
        for (const run of data) {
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
    const seq = ++fetchJobsSeqRef.current;
    setJobsLoading(true);
    setJobsError(null);
    try {
      const isSavedParam =
        filters.isSaved === "true" ? true : filters.isSaved === "false" ? false : undefined;
      const parsedPayMin =
        debouncedPayMin !== "" && !Number.isNaN(Number(debouncedPayMin))
          ? Number(debouncedPayMin)
          : undefined;

      const res = await listJobs({
        query: {
          company_id: filters.companyId || undefined,
          location: debouncedLocation || undefined,
          status: filters.status || undefined,
          is_saved: isSavedParam,
          search: debouncedSearch || undefined,
          is_active:
            filters.activeMode === "active"
              ? true
              : filters.activeMode === "expired"
                ? false
                : undefined,
          include_expired: filters.activeMode === "all" ? true : undefined,
          is_internship: filters.internshipsOnly ? true : undefined,
          min_internship_probability: filters.internshipsOnly
            ? filters.minInternshipProbability
            : undefined,
          terms: filters.terms.length > 0 ? filters.terms : undefined,
          duration_months: filters.durationMonths.length > 0 ? filters.durationMonths : undefined,
          disciplines: filters.disciplines.length > 0 ? filters.disciplines : undefined,
          workplace_types: filters.workplaceTypes.length > 0 ? filters.workplaceTypes : undefined,
          countries: filters.countries.length > 0 ? filters.countries : undefined,
          exclude_us_citizen_required: filters.excludeUsCitizenRequired ? true : undefined,
          size_tiers: filters.sizeTiers.length > 0 ? filters.sizeTiers : undefined,
          pay_min: parsedPayMin,
          pay_period: filters.payPeriod || undefined,
          limit,
          offset,
        },
      });

      if (seq !== fetchJobsSeqRef.current) {
        return;
      }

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
      if (seq === fetchJobsSeqRef.current) {
        setJobsError("Network error while loading jobs.");
      }
    } finally {
      if (seq === fetchJobsSeqRef.current) {
        setJobsLoading(false);
      }
    }
  }, [
    filters.companyId,
    filters.status,
    filters.isSaved,
    filters.activeMode,
    filters.internshipsOnly,
    filters.minInternshipProbability,
    filters.terms,
    filters.durationMonths,
    filters.disciplines,
    filters.workplaceTypes,
    filters.countries,
    filters.excludeUsCitizenRequired,
    filters.sizeTiers,
    filters.payPeriod,
    debouncedSearch,
    debouncedLocation,
    debouncedPayMin,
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
            {total}{" "}
            {filters.activeMode === "active"
              ? "active"
              : filters.activeMode === "expired"
                ? "expired"
                : "total"}{" "}
            {total === 1 ? "job" : "jobs"} matching filters · {companies.length}{" "}
            {companies.length === 1 ? "company" : "companies"} configured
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
              {jobs.map((job) => {
                const workplaceLabel = formatWorkplaceLabel(job.workplace_type);
                const countryLabel = formatCountryLabel(job.country);
                const payLabel = formatPayRange(job);
                const sizeTier = companySizeTierById.get(job.company_id);
                const isExpired = job.is_active === false || job.company_state === "expired";
                const internPct =
                  job.internship_probability != null
                    ? `${Math.round(job.internship_probability * 100)}%`
                    : null;

                return (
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
                        {job.is_internship && (
                          <span
                            className="pill pill--intern"
                            title={
                              internPct
                                ? `Internship probability: ${internPct}`
                                : "Classified as internship"
                            }
                          >
                            Intern{internPct ? ` (${internPct})` : ""}
                          </span>
                        )}
                        {isExpired && <span className="pill pill--expired">Expired</span>}
                        {job.enrichment_status === "pending" && (
                          <span className="pill pill--enrichment-pending">Enriching</span>
                        )}
                      </div>

                      <div className="job-meta job-meta--spaced">
                        <strong>{companyNameById.get(job.company_id) ?? job.company_id}</strong>
                        {sizeTier && <span className="pill pill--size-tier">{sizeTier}</span>}
                        <span> · {job.location ?? "Location TBD"}</span>
                        {workplaceLabel && <span> · {workplaceLabel}</span>}
                        {job.posted_date && <span> · Posted {formatDate(job.posted_date)}</span>}
                      </div>

                      {(payLabel ||
                        countryLabel ||
                        job.us_citizen_required === true ||
                        (job.internship_terms && job.internship_terms.length > 0) ||
                        (job.duration_months && job.duration_months.length > 0) ||
                        (job.disciplines && job.disciplines.length > 0)) && (
                        <div className="job-badges-row">
                          {countryLabel && <span className="pill pill--country">{countryLabel}</span>}
                          {job.us_citizen_required === true && (
                            <span
                              className="pill pill--us-citizen"
                              title="Requires US citizenship, US person (ITAR/EAR), or security clearance"
                            >
                              US Citizen / ITAR
                            </span>
                          )}
                          {payLabel && <span className="pill pill--pay">{payLabel}</span>}
                          {job.internship_terms?.map((term) => (
                            <span key={term} className="pill pill--term">
                              {term}
                            </span>
                          ))}
                          {job.duration_months?.map((months) => (
                            <span key={months} className="pill pill--duration">
                              {months}m
                            </span>
                          ))}
                          {job.disciplines?.map((disc) => (
                            <span key={disc} className="pill pill--discipline">
                              {formatDisciplineLabel(disc)}
                            </span>
                          ))}
                        </div>
                      )}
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
                );
              })}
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
        companySizeTierById={companySizeTierById}
        onClose={() => setSelectedJobId(null)}
        onStatusChange={handleStatusChange}
        onToggleSaved={handleToggleSaved}
      />
    </main>
  );
}

export function App() {
  return (
    <AuthGate>
      <Dashboard />
    </AuthGate>
  );
}

export default App;
