import { useEffect, useState } from "react";
import {
  listJobs,
  triggerRefresh,
  updateJob,
  type JobSummary,
  type JobUserStatus,
  type PositionType,
  type WorkType,
} from "./api/generated";

export function App() {
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [search, setSearch] = useState("");
  const [positionType, setPositionType] = useState<PositionType | "">("");
  const [workType, setWorkType] = useState<WorkType | "">("");
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  async function fetchJobs() {
    const res = await listJobs({
      query: {
        search: search || undefined,
        position_type: positionType || undefined,
        work_type: workType || undefined,
        limit: 50,
        offset: 0,
      },
    });
    if (res.data) {
      setJobs(res.data.items);
      setTotal(res.data.total);
    }
  }

  useEffect(() => {
    void fetchJobs();
  }, [search, positionType, workType]);

  async function handleRefresh() {
    const res = await triggerRefresh();
    if (res.data) {
      setStatusMessage(res.data.message);
    } else if (res.error) {
      setStatusMessage("Refresh already in progress.");
    }
  }

  async function handleStatusChange(jobId: number, status: JobUserStatus) {
    const res = await updateJob({
      path: { job_id: jobId },
      body: { status },
    });
    if (res.data) {
      setJobs((prev) =>
        prev.map((item) => (item.id === jobId ? { ...item, status: res.data!.status } : item))
      );
    }
  }

  async function handleToggleSaved(job: JobSummary) {
    const res = await updateJob({
      path: { job_id: job.id },
      body: { is_saved: !job.is_saved },
    });
    if (res.data) {
      setJobs((prev) =>
        prev.map((item) =>
          item.id === job.id ? { ...item, is_saved: res.data!.is_saved } : item
        )
      );
    }
  }

  return (
    <main className="container">
      <header className="header">
        <div>
          <h1>ApplyGator</h1>
          <p className="job-meta">{total} active jobs tracked</p>
        </div>
        <button className="primary" onClick={() => void handleRefresh()}>
          Refresh Now
        </button>
      </header>

      {statusMessage && <p className="job-meta">{statusMessage}</p>}

      <section className="filters">
        <input
          type="search"
          placeholder="Search title, role, location..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <select
          value={positionType}
          onChange={(e) => setPositionType(e.target.value as PositionType | "")}
        >
          <option value="">All Position Types</option>
          <option value="intern">Intern</option>
          <option value="new_grad">New Grad</option>
          <option value="full_time">Full Time</option>
          <option value="contract">Contract</option>
        </select>
        <select
          value={workType}
          onChange={(e) => setWorkType(e.target.value as WorkType | "")}
        >
          <option value="">All Work Types</option>
          <option value="remote">Remote</option>
          <option value="hybrid">Hybrid</option>
          <option value="onsite">Onsite</option>
        </select>
      </section>

      <section className="job-list">
        {jobs.map((job) => (
          <article key={job.id} className="job-card">
            <div>
              <a href={job.canonical_url} target="_blank" rel="noreferrer">
                <strong>{job.title}</strong>
              </a>
              {job.status === "unseen" && <span className="badge">NEW</span>}
              <div className="job-meta">
                {job.company_id} · {job.location ?? "Location TBD"} ·{" "}
                {job.work_type ?? "unknown"} · {job.position_type ?? "unknown"}
              </div>
            </div>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button onClick={() => void handleToggleSaved(job)}>
                {job.is_saved ? "Saved" : "Save"}
              </button>
              <select
                value={job.status}
                onChange={(e) =>
                  void handleStatusChange(job.id, e.target.value as JobUserStatus)
                }
              >
                <option value="unseen">Unseen</option>
                <option value="viewed">Viewed</option>
                <option value="applied">Applied</option>
                <option value="dismissed">Dismissed</option>
              </select>
            </div>
          </article>
        ))}
      </section>
    </main>
  );
}

export default App;
