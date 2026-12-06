import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  listFetchRuns,
  type CompanyRead,
  type FetchRunRead,
} from "../api/generated";
import {
  formatDateTime,
  formatDurationMs,
  formatEnumLabel,
} from "../utils/formatters";

interface CompaniesHealthViewProps {
  companies: CompanyRead[];
  refreshToken: number;
  isRefreshing: boolean;
  activeCompanyId: string | null;
  onSyncCompany: (companyId: string) => Promise<void>;
  onReloadCompanies: () => Promise<void>;
  onSelectCompanyJobs: (companyId: string) => void;
}

const RUN_LIMIT_OPTIONS = [25, 50, 100, 200];

export function CompaniesHealthView({
  companies,
  refreshToken,
  isRefreshing,
  activeCompanyId,
  onSyncCompany,
  onReloadCompanies,
  onSelectCompanyJobs,
}: CompaniesHealthViewProps) {
  const [runs, setRuns] = useState<FetchRunRead[]>([]);
  const [selectedCompanyId, setSelectedCompanyId] = useState<string>("");
  const [runLimit, setRunLimit] = useState<number>(50);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const fetchSeqRef = useRef(0);

  const companyNameById = useMemo(
    () => new Map(companies.map((c) => [c.id, c.name])),
    [companies],
  );

  const fetchRunsData = useCallback(async () => {
    const seq = ++fetchSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await listFetchRuns({
        query: {
          company_id: selectedCompanyId || undefined,
          limit: runLimit,
        },
      });
      if (seq !== fetchSeqRef.current) {
        return;
      }
      if (res.data) {
        setRuns(res.data);
      } else {
        setError("Failed to load fetch run logs.");
      }
    } catch {
      if (seq === fetchSeqRef.current) {
        setError("Network error while loading fetch run logs.");
      }
    } finally {
      if (seq === fetchSeqRef.current) {
        setLoading(false);
      }
    }
  }, [selectedCompanyId, runLimit]);

  useEffect(() => {
    void fetchRunsData();
  }, [fetchRunsData, refreshToken]);

  const latestRunByCompany = useMemo(() => {
    const map = new Map<string, FetchRunRead>();
    for (const run of runs) {
      if (!map.has(run.company_id)) {
        map.set(run.company_id, run);
      }
    }
    return map;
  }, [runs]);

  const healthStats = useMemo(() => {
    const enabledCount = companies.filter((c) => c.enabled).length;
    const failedRuns = runs.filter((r) => r.status === "failed").length;
    const anomalyRuns = runs.filter((r) => r.status === "anomaly_detected").length;
    const successRuns = runs.filter((r) => r.status === "success").length;
    return {
      totalCompanies: companies.length,
      enabledCount,
      failedRuns,
      anomalyRuns,
      successRuns,
    };
  }, [companies, runs]);

  async function handleReloadAll() {
    await Promise.all([onReloadCompanies(), fetchRunsData()]);
  }

  return (
    <div className="health-view">
      <section className="health-stats" aria-label="Health summary">
        <div className="stat-card">
          <span className="stat-card__label">Configured Companies</span>
          <strong className="stat-card__value">{healthStats.totalCompanies}</strong>
          <span className="stat-card__sub">{healthStats.enabledCount} enabled</span>
        </div>
        <div className="stat-card">
          <span className="stat-card__label">Successful Runs</span>
          <strong className="stat-card__value stat-card__value--success">
            {healthStats.successRuns}
          </strong>
          <span className="stat-card__sub">in last {runs.length} logs</span>
        </div>
        <div
          className={`stat-card ${healthStats.failedRuns > 0 ? "stat-card--failed" : ""}`}
        >
          <span className="stat-card__label">Failed Runs</span>
          <strong className="stat-card__value stat-card__value--failed">
            {healthStats.failedRuns}
          </strong>
          <span className="stat-card__sub">fetcher or network errors</span>
        </div>
        <div
          className={`stat-card ${healthStats.anomalyRuns > 0 ? "stat-card--anomaly" : ""}`}
        >
          <span className="stat-card__label">Anomaly Detected</span>
          <strong className="stat-card__value stat-card__value--anomaly">
            {healthStats.anomalyRuns}
          </strong>
          <span className="stat-card__sub">expiration frozen (&gt;80% drop)</span>
        </div>
      </section>

      <section className="panel">
        <div className="panel__header">
          <div>
            <h2>Configured Companies</h2>
            <p className="job-meta">
              Active polling targets synced from <code>config/companies.yaml</code>
            </p>
          </div>
          <button type="button" onClick={() => void handleReloadAll()} disabled={loading}>
            Reload
          </button>
        </div>

        {companies.length === 0 ? (
          <p className="muted-state">No companies configured yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Company</th>
                  <th>Fetcher</th>
                  <th>Poll Interval</th>
                  <th>Next Run</th>
                  <th>State</th>
                  <th>Latest Run</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {companies.map((company) => {
                  const latest = latestRunByCompany.get(company.id);
                  const isSyncingThis = isRefreshing && activeCompanyId === company.id;
                  return (
                    <tr
                      key={company.id}
                      className={
                        latest?.status === "failed"
                          ? "row--failed"
                          : latest?.status === "anomaly_detected"
                            ? "row--anomaly"
                            : undefined
                      }
                    >
                      <td>
                        <div className="company-cell">
                          <strong>{company.name}</strong>
                          <span className="mono job-meta">{company.id}</span>
                        </div>
                      </td>
                      <td>
                        <code className="code-tag">{company.fetcher_type}</code>
                      </td>
                      <td>Every {company.poll_interval_hours}h</td>
                      <td>
                        {!company.enabled ? (
                          <span className="job-meta">Disabled</span>
                        ) : company.next_scheduled_run_at ? (
                          <span>{formatDateTime(company.next_scheduled_run_at)}</span>
                        ) : (
                          <span className="job-meta">Paused</span>
                        )}
                      </td>
                      <td>
                        <span
                          className={`pill ${company.enabled ? "pill--active" : "pill--expired"}`}
                        >
                          {company.enabled ? "Enabled" : "Disabled"}
                        </span>
                      </td>
                      <td>
                        {latest ? (
                          <div className="latest-run-cell">
                            <span className={`pill pill--run-${latest.status}`}>
                              {formatEnumLabel(latest.status)}
                            </span>
                            <span className="job-meta">
                              {latest.jobs_found} jobs ({latest.new_jobs} new) ·{" "}
                              {formatDateTime(latest.finished_at)}
                            </span>
                          </div>
                        ) : (
                          <span className="job-meta">No runs in log</span>
                        )}
                      </td>
                      <td>
                        <div className="table-actions">
                          {company.enabled && (
                            <button
                              type="button"
                              className="btn-sm primary"
                              disabled={isRefreshing}
                              onClick={() => void onSyncCompany(company.id)}
                            >
                              {isSyncingThis ? "Syncing..." : "Sync Now"}
                            </button>
                          )}
                          <button
                            type="button"
                            className="btn-sm"
                            onClick={() => onSelectCompanyJobs(company.id)}
                          >
                            View Jobs
                          </button>
                          <button
                            type="button"
                            className="btn-sm"
                            onClick={() =>
                              setSelectedCompanyId((prev) =>
                                prev === company.id ? "" : company.id,
                              )
                            }
                          >
                            {selectedCompanyId === company.id ? "All Logs" : "Filter Logs"}
                          </button>
                          <a
                            href={company.careers_url}
                            target="_blank"
                            rel="noreferrer"
                            className="link-sm"
                          >
                            Careers ↗
                          </a>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel__header">
          <div>
            <h2>Recent Fetch Runs</h2>
            <p className="job-meta">
              Audit log of scraper executions. Failed and anomaly runs are highlighted.
            </p>
          </div>
          <div className="panel__controls">
            <select
              aria-label="Filter fetch runs by company"
              value={selectedCompanyId}
              onChange={(e) => setSelectedCompanyId(e.target.value)}
            >
              <option value="">All Companies</option>
              {companies.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
            <select
              aria-label="Number of fetch runs"
              value={runLimit}
              onChange={(e) => setRunLimit(Number(e.target.value))}
            >
              {RUN_LIMIT_OPTIONS.map((opt) => (
                <option key={opt} value={opt}>
                  Last {opt}
                </option>
              ))}
            </select>
          </div>
        </div>

        {error && <p className="error-state">{error}</p>}
        {loading && runs.length === 0 && <p className="muted-state">Loading fetch runs...</p>}

        {!loading && !error && runs.length === 0 ? (
          <p className="muted-state">No fetch runs recorded yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Company</th>
                  <th>Jobs Found</th>
                  <th>New Jobs</th>
                  <th>Started</th>
                  <th>Duration</th>
                  <th>Details / Error</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr
                    key={run.id}
                    className={
                      run.status === "failed"
                        ? "row--failed"
                        : run.status === "anomaly_detected"
                          ? "row--anomaly"
                          : undefined
                    }
                  >
                    <td>
                      <span className={`pill pill--run-${run.status}`}>
                        {run.status === "anomaly_detected"
                          ? "⚠ Anomaly Detected"
                          : run.status === "failed"
                            ? "✕ Failed"
                            : "✓ Success"}
                      </span>
                    </td>
                    <td>
                      <strong>{companyNameById.get(run.company_id) ?? run.company_id}</strong>
                    </td>
                    <td>{run.jobs_found}</td>
                    <td>{run.new_jobs > 0 ? `+${run.new_jobs}` : "0"}</td>
                    <td>{formatDateTime(run.started_at)}</td>
                    <td>{formatDurationMs(run.started_at, run.finished_at)}</td>
                    <td className="error-cell">
                      {run.error_message ? (
                        <span
                          className={
                            run.status === "failed"
                              ? "text-failed"
                              : run.status === "anomaly_detected"
                                ? "text-anomaly"
                                : "job-meta"
                          }
                        >
                          {run.error_message}
                        </span>
                      ) : run.status === "anomaly_detected" ? (
                        <span className="text-anomaly">
                          Sharp drop in active listings detected; expiration frozen.
                        </span>
                      ) : (
                        <span className="job-meta">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
