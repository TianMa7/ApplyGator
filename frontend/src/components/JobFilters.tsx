import type {
  CompanyRead,
  JobCompanyState,
  JobUserStatus,
  PositionType,
  WorkType,
} from "../api/generated";
import {
  COMPANY_STATE_OPTIONS,
  JOB_STATUS_OPTIONS,
  POSITION_TYPE_OPTIONS,
  WORK_TYPE_OPTIONS,
} from "../utils/formatters";

export interface JobFilterState {
  search: string;
  companyId: string;
  role: string;
  location: string;
  duration: string;
  positionType: PositionType | "";
  workType: WorkType | "";
  companyState: JobCompanyState;
  status: JobUserStatus | "";
  isSaved: "" | "true" | "false";
}

export const DEFAULT_JOB_FILTERS: JobFilterState = {
  search: "",
  companyId: "",
  role: "",
  location: "",
  duration: "",
  positionType: "",
  workType: "",
  companyState: "active",
  status: "",
  isSaved: "",
};

interface JobFiltersProps {
  filters: JobFilterState;
  companies: CompanyRead[];
  onChange: (next: JobFilterState) => void;
  onReset: () => void;
}

export function JobFilters({ filters, companies, onChange, onReset }: JobFiltersProps) {
  const hasActiveFilters =
    filters.search !== "" ||
    filters.companyId !== "" ||
    filters.role !== "" ||
    filters.location !== "" ||
    filters.duration !== "" ||
    filters.positionType !== "" ||
    filters.workType !== "" ||
    filters.companyState !== "active" ||
    filters.status !== "" ||
    filters.isSaved !== "";

  function update<K extends keyof JobFilterState>(key: K, value: JobFilterState[K]) {
    onChange({ ...filters, [key]: value });
  }

  return (
    <section className="filters-panel" aria-label="Job filters">
      <div className="filters-grid">
        <label className="filter-field filter-field--wide">
          <span>Search</span>
          <input
            type="search"
            placeholder="Title, role, or location..."
            value={filters.search}
            onChange={(e) => update("search", e.target.value)}
          />
        </label>

        <label className="filter-field">
          <span>Company</span>
          <select
            value={filters.companyId}
            onChange={(e) => update("companyId", e.target.value)}
          >
            <option value="">All Companies</option>
            {companies.map((company) => (
              <option key={company.id} value={company.id}>
                {company.name}
              </option>
            ))}
          </select>
        </label>

        <label className="filter-field">
          <span>Role</span>
          <input
            type="text"
            placeholder="e.g. Backend, ML..."
            value={filters.role}
            onChange={(e) => update("role", e.target.value)}
          />
        </label>

        <label className="filter-field">
          <span>Location</span>
          <input
            type="text"
            placeholder="e.g. San Francisco, NYC..."
            value={filters.location}
            onChange={(e) => update("location", e.target.value)}
          />
        </label>

        <label className="filter-field">
          <span>Duration</span>
          <input
            type="text"
            placeholder="e.g. Summer 2026, 12 weeks..."
            value={filters.duration}
            onChange={(e) => update("duration", e.target.value)}
          />
        </label>

        <label className="filter-field">
          <span>Position Type</span>
          <select
            value={filters.positionType}
            onChange={(e) => update("positionType", e.target.value as PositionType | "")}
          >
            <option value="">All Position Types</option>
            {POSITION_TYPE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        <label className="filter-field">
          <span>Work Type</span>
          <select
            value={filters.workType}
            onChange={(e) => update("workType", e.target.value as WorkType | "")}
          >
            <option value="">All Work Types</option>
            {WORK_TYPE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        <label className="filter-field">
          <span>User Status</span>
          <select
            value={filters.status}
            onChange={(e) => update("status", e.target.value as JobUserStatus | "")}
          >
            <option value="">All Statuses</option>
            {JOB_STATUS_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        <label className="filter-field">
          <span>Saved</span>
          <select
            value={filters.isSaved}
            onChange={(e) => update("isSaved", e.target.value as "" | "true" | "false")}
          >
            <option value="">All Jobs</option>
            <option value="true">Saved Only</option>
            <option value="false">Unsaved Only</option>
          </select>
        </label>

        <label className="filter-field">
          <span>Listing State</span>
          <select
            value={filters.companyState}
            onChange={(e) => update("companyState", e.target.value as JobCompanyState)}
          >
            {COMPANY_STATE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {hasActiveFilters && (
        <div className="filters-actions">
          <button type="button" className="btn-ghost btn-sm" onClick={onReset}>
            Reset Filters
          </button>
        </div>
      )}
    </section>
  );
}
