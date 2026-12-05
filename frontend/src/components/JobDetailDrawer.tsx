import { useEffect, useMemo, useState } from "react";
import { getJob, type JobDetail, type JobUserStatus } from "../api/generated";
import {
  JOB_STATUS_OPTIONS,
  formatCountryLabel,
  formatDate,
  formatDateTime,
  formatDisciplineLabel,
  formatEnumLabel,
  formatPayRange,
  formatWorkplaceLabel,
  sanitizeDescriptionToText,
} from "../utils/formatters";

interface JobDetailDrawerProps {
  jobId: number | null;
  companyNameById: ReadonlyMap<string, string>;
  companySizeTierById?: ReadonlyMap<string, string>;
  onClose: () => void;
  onStatusChange: (jobId: number, status: JobUserStatus) => Promise<JobDetail | null>;
  onToggleSaved: (jobId: number, nextSaved: boolean) => Promise<JobDetail | null>;
}

export function JobDetailDrawer({
  jobId,
  companyNameById,
  companySizeTierById,
  onClose,
  onStatusChange,
  onToggleSaved,
}: JobDetailDrawerProps) {
  const [job, setJob] = useState<JobDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [updating, setUpdating] = useState(false);

  useEffect(() => {
    if (jobId === null) {
      setJob(null);
      setError(null);
      setLoading(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);

    void getJob({ path: { job_id: jobId } })
      .then((res) => {
        if (cancelled) return;
        if (res.data) {
          setJob(res.data);
        } else {
          setError("Could not load job details.");
        }
      })
      .catch(() => {
        if (!cancelled) {
          setError("Network error while loading job details.");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [jobId]);

  useEffect(() => {
    if (jobId === null) return;
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [jobId, onClose]);

  const plainDescription = useMemo(
    () => (job ? sanitizeDescriptionToText(job.raw_description) : ""),
    [job],
  );

  if (jobId === null) {
    return null;
  }

  async function handleStatusSelect(nextStatus: JobUserStatus) {
    if (!job) return;
    setUpdating(true);
    try {
      const updated = await onStatusChange(job.id, nextStatus);
      if (updated) {
        setJob(updated);
      }
    } finally {
      setUpdating(false);
    }
  }

  async function handleSaveClick() {
    if (!job) return;
    setUpdating(true);
    try {
      const updated = await onToggleSaved(job.id, !job.is_saved);
      if (updated) {
        setJob(updated);
      }
    } finally {
      setUpdating(false);
    }
  }

  return (
    <div
      className="drawer-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <aside
        className="drawer-panel"
        role="dialog"
        aria-modal="true"
        aria-label={job ? job.title : "Job details"}
      >
        <header className="drawer-header">
          <div className="drawer-header__titles">
            {job ? (
              <>
                <span className="drawer-company">
                  {companyNameById.get(job.company_id) ?? job.company_id}
                  {companySizeTierById?.get(job.company_id) && (
                    <> · {companySizeTierById.get(job.company_id)} employees</>
                  )}
                </span>
                <h2>{job.title}</h2>
              </>
            ) : (
              <h2>Job Details</h2>
            )}
          </div>
          <button
            type="button"
            className="btn-ghost"
            onClick={onClose}
            aria-label="Close job details"
          >
            ✕
          </button>
        </header>

        <div className="drawer-body">
          {loading && <p className="muted-state">Loading job details...</p>}
          {error && <p className="error-state">{error}</p>}

          {!loading && !error && job && (
            <>
              <div className="drawer-actions">
                <a
                  href={job.canonical_url}
                  target="_blank"
                  rel="noreferrer"
                  className="button-link primary"
                >
                  Open Original Posting ↗
                </a>
                <button
                  type="button"
                  className={job.is_saved ? "btn-saved" : ""}
                  disabled={updating}
                  onClick={() => void handleSaveClick()}
                >
                  {job.is_saved ? "★ Saved" : "☆ Save"}
                </button>
                <select
                  aria-label="Application status"
                  value={job.status}
                  disabled={updating}
                  onChange={(e) => void handleStatusSelect(e.target.value as JobUserStatus)}
                >
                  {JOB_STATUS_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <dl className="detail-meta-grid">
                <div>
                  <dt>Internship</dt>
                  <dd>
                    {job.is_internship === true ? (
                      <span
                        className="pill pill--intern"
                        title={
                          job.internship_probability != null
                            ? `Calibrated probability: ${Math.round(job.internship_probability * 100)}%`
                            : undefined
                        }
                      >
                        Intern
                        {job.internship_probability != null
                          ? ` (${Math.round(job.internship_probability * 100)}%)`
                          : ""}
                      </span>
                    ) : job.is_internship === false ? (
                      "No"
                    ) : (
                      "—"
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Workplace</dt>
                  <dd>{formatWorkplaceLabel(job.workplace_type) ?? "—"}</dd>
                </div>
                <div>
                  <dt>Pay Range</dt>
                  <dd>{formatPayRange(job) ?? "—"}</dd>
                </div>
                <div>
                  <dt>Location</dt>
                  <dd>{job.location ?? "—"}</dd>
                </div>
                <div>
                  <dt>Country</dt>
                  <dd>
                    {formatCountryLabel(job.country) ? (
                      <span className="pill pill--country">
                        {formatCountryLabel(job.country)}
                      </span>
                    ) : (
                      "—"
                    )}
                  </dd>
                </div>
                <div>
                  <dt>US Citizen / ITAR</dt>
                  <dd>
                    {job.us_citizen_required === true ? (
                      <span className="pill pill--us-citizen">Required</span>
                    ) : job.us_citizen_required === false ? (
                      "Not required"
                    ) : (
                      "—"
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Department</dt>
                  <dd>{job.department ?? "—"}</dd>
                </div>
                <div>
                  <dt>Start Term</dt>
                  <dd>
                    {job.internship_terms && job.internship_terms.length > 0
                      ? job.internship_terms.join(", ")
                      : "—"}
                  </dd>
                </div>
                <div>
                  <dt>Duration</dt>
                  <dd>
                    {job.duration_months && job.duration_months.length > 0
                      ? job.duration_months.map((m) => `${m}m`).join(", ")
                      : "—"}
                  </dd>
                </div>
                <div>
                  <dt>Disciplines</dt>
                  <dd>
                    {job.disciplines && job.disciplines.length > 0
                      ? job.disciplines.map(formatDisciplineLabel).join(", ")
                      : "—"}
                  </dd>
                </div>
                <div>
                  <dt>Listing State</dt>
                  <dd>
                    <span
                      className={`pill pill--${
                        job.is_active === false ? "expired" : job.company_state
                      }`}
                    >
                      {job.is_active === false ? "Expired" : formatEnumLabel(job.company_state)}
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>Posted Date</dt>
                  <dd>{formatDate(job.posted_date)}</dd>
                </div>
                <div>
                  <dt>First Seen</dt>
                  <dd>{formatDateTime(job.first_seen_at)}</dd>
                </div>
                <div>
                  <dt>Last Seen</dt>
                  <dd>{formatDateTime(job.last_seen_at)}</dd>
                </div>
                <div>
                  <dt>Enrichment</dt>
                  <dd>
                    <span className={`pill pill--enrichment-${job.enrichment_status}`}>
                      {formatEnumLabel(job.enrichment_status)}
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>External ID</dt>
                  <dd className="mono">{job.external_job_id ?? "—"}</dd>
                </div>
                <div>
                  <dt>Missed Runs</dt>
                  <dd>{job.missed_runs}</dd>
                </div>
              </dl>

              <section className="description-section">
                <h3>Description</h3>
                {plainDescription ? (
                  <div className="description-text">{plainDescription}</div>
                ) : (
                  <p className="muted-state">No description available for this posting.</p>
                )}
              </section>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
