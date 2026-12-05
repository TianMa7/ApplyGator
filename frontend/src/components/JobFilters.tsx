import { useEffect, useState } from "react";
import type {
  CompanyRead,
  JobUserStatus,
  PositionType,
  WorkType,
} from "../api/generated";
import {
  loadFilterPresets,
  saveFilterPresets,
  type SavedFilterPreset,
} from "../utils/filterPresets";
import {
  DISCIPLINE_OPTIONS,
  DURATION_MONTH_OPTIONS,
  JOB_STATUS_OPTIONS,
  PAY_PERIOD_OPTIONS,
  POSITION_TYPE_OPTIONS,
  SIZE_TIER_OPTIONS,
  TERM_OPTIONS,
  WORKPLACE_TYPE_OPTIONS,
  WORK_TYPE_OPTIONS,
} from "../utils/formatters";

export type ActiveFilterMode = "active" | "all" | "expired";

export interface JobFilterState {
  search: string;
  companyId: string;
  role: string;
  location: string;
  duration: string;
  positionType: PositionType | "";
  workType: WorkType | "";
  status: JobUserStatus | "";
  isSaved: "" | "true" | "false";
  activeMode: ActiveFilterMode;
  internshipsOnly: boolean;
  minInternshipProbability: number;
  terms: string[];
  durationMonths: number[];
  disciplines: string[];
  workplaceTypes: string[];
  sizeTiers: string[];
  payMin: string;
  payPeriod: "" | "hour" | "year";
}

export const DEFAULT_JOB_FILTERS: JobFilterState = {
  search: "",
  companyId: "",
  role: "",
  location: "",
  duration: "",
  positionType: "",
  workType: "",
  status: "",
  isSaved: "",
  activeMode: "active",
  internshipsOnly: false,
  minInternshipProbability: 0.25,
  terms: [],
  durationMonths: [],
  disciplines: [],
  workplaceTypes: [],
  sizeTiers: [],
  payMin: "",
  payPeriod: "",
};

interface JobFiltersProps {
  filters: JobFilterState;
  companies: CompanyRead[];
  onChange: (next: JobFilterState) => void;
  onReset: () => void;
}

function toggleArrayItem<T>(items: T[], value: T): T[] {
  return items.includes(value) ? items.filter((item) => item !== value) : [...items, value];
}

export function JobFilters({ filters, companies, onChange, onReset }: JobFiltersProps) {
  const [presets, setPresets] = useState<SavedFilterPreset[]>(() =>
    loadFilterPresets(DEFAULT_JOB_FILTERS),
  );
  const [savingPreset, setSavingPreset] = useState(false);
  const [presetName, setPresetName] = useState("");

  useEffect(() => {
    saveFilterPresets(presets);
  }, [presets]);

  const hasActiveFilters =
    filters.search !== "" ||
    filters.companyId !== "" ||
    filters.role !== "" ||
    filters.location !== "" ||
    filters.duration !== "" ||
    filters.positionType !== "" ||
    filters.workType !== "" ||
    filters.status !== "" ||
    filters.isSaved !== "" ||
    filters.activeMode !== "active" ||
    filters.internshipsOnly ||
    filters.terms.length > 0 ||
    filters.durationMonths.length > 0 ||
    filters.disciplines.length > 0 ||
    filters.workplaceTypes.length > 0 ||
    filters.sizeTiers.length > 0 ||
    filters.payMin !== "" ||
    filters.payPeriod !== "";

  function update<K extends keyof JobFilterState>(key: K, value: JobFilterState[K]) {
    onChange({ ...filters, [key]: value });
  }

  function handleSavePresetSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = presetName.trim();
    if (!trimmed) {
      return;
    }
    const nextPreset: SavedFilterPreset = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      name: trimmed,
      filters: {
        ...filters,
        terms: [...filters.terms],
        durationMonths: [...filters.durationMonths],
        disciplines: [...filters.disciplines],
        workplaceTypes: [...filters.workplaceTypes],
        sizeTiers: [...filters.sizeTiers],
      },
      createdAt: new Date().toISOString(),
    };
    setPresets((prev) => [...prev, nextPreset]);
    setPresetName("");
    setSavingPreset(false);
  }

  function handleApplyPreset(preset: SavedFilterPreset) {
    onChange({
      ...DEFAULT_JOB_FILTERS,
      ...preset.filters,
      terms: [...preset.filters.terms],
      durationMonths: [...preset.filters.durationMonths],
      disciplines: [...preset.filters.disciplines],
      workplaceTypes: [...preset.filters.workplaceTypes],
      sizeTiers: [...preset.filters.sizeTiers],
    });
  }

  function handleDeletePreset(presetId: string) {
    setPresets((prev) => prev.filter((p) => p.id !== presetId));
  }

  return (
    <section className="filters-panel" aria-label="Job filters">
      {/* Saved Filter Presets Bar */}
      <div className="presets-bar">
        <span className="presets-bar__label">Saved Presets</span>
        <div className="presets-bar__chips">
          {presets.length === 0 && !savingPreset && (
            <span className="presets-bar__empty">No saved presets yet</span>
          )}
          {presets.map((preset) => (
            <span key={preset.id} className="preset-chip">
              <button
                type="button"
                className="preset-chip__apply"
                onClick={() => handleApplyPreset(preset)}
                title={`Apply preset "${preset.name}"`}
              >
                {preset.name}
              </button>
              <button
                type="button"
                className="preset-chip__delete"
                aria-label={`Delete preset ${preset.name}`}
                onClick={() => handleDeletePreset(preset.id)}
              >
                ×
              </button>
            </span>
          ))}
        </div>
        <div className="presets-bar__actions">
          {savingPreset ? (
            <form className="preset-save-form" onSubmit={handleSavePresetSubmit}>
              <input
                type="text"
                className="preset-save-input"
                placeholder="e.g. 2027 Robotics/Mech Co-ops"
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                autoFocus
              />
              <button type="submit" className="btn-sm primary" disabled={!presetName.trim()}>
                Save
              </button>
              <button
                type="button"
                className="btn-sm btn-ghost"
                onClick={() => {
                  setSavingPreset(false);
                  setPresetName("");
                }}
              >
                Cancel
              </button>
            </form>
          ) : (
            <button
              type="button"
              className="btn-sm"
              onClick={() => setSavingPreset(true)}
            >
              + Save Current Filters
            </button>
          )}
        </div>
      </div>

      {/* Primary Text & Dropdown Filters */}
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
                {company.size_tier ? ` (${company.size_tier})` : ""}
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
            placeholder="e.g. San Francisco, Waterloo..."
            value={filters.location}
            onChange={(e) => update("location", e.target.value)}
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
          <span>Work Type (Legacy)</span>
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
      </div>

      {/* v1.2.0 Multi-Facet Controls */}
      <div className="facet-controls">
        <div className="facet-row">
          {/* Status Toggle */}
          <div className="facet-group">
            <span className="facet-label">Status</span>
            <div className="segmented-toggle" role="group" aria-label="Listing active status">
              {(
                [
                  { value: "active", label: "Active only" },
                  { value: "all", label: "Include expired" },
                  { value: "expired", label: "Expired only" },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  className={`segmented-toggle__btn ${
                    filters.activeMode === opt.value ? "segmented-toggle__btn--active" : ""
                  }`}
                  onClick={() => update("activeMode", opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Internship Toggle + Min Probability */}
          <div className="facet-group">
            <span className="facet-label">Internship Filter</span>
            <div className="intern-filter-controls">
              <label className="checkbox-inline">
                <input
                  type="checkbox"
                  checked={filters.internshipsOnly}
                  onChange={(e) => update("internshipsOnly", e.target.checked)}
                />
                <span>Internships only</span>
              </label>
              {filters.internshipsOnly && (
                <label className="prob-input-inline" title="Minimum calibrated internship probability">
                  <span>Min p:</span>
                  <input
                    type="number"
                    min={0}
                    max={1}
                    step={0.05}
                    value={filters.minInternshipProbability}
                    onChange={(e) => {
                      const val = Number.parseFloat(e.target.value);
                      if (!Number.isNaN(val)) {
                        update("minInternshipProbability", Math.min(1, Math.max(0, val)));
                      }
                    }}
                  />
                </label>
              )}
            </div>
          </div>

          {/* Pay Filter */}
          <div className="facet-group">
            <span className="facet-label">Minimum Pay</span>
            <div className="pay-filter-controls">
              <input
                type="number"
                min={0}
                step="any"
                placeholder="Min pay..."
                className="pay-min-input"
                value={filters.payMin}
                onChange={(e) => update("payMin", e.target.value)}
              />
              <select
                aria-label="Pay period"
                value={filters.payPeriod}
                onChange={(e) => update("payPeriod", e.target.value as "" | "hour" | "year")}
              >
                {PAY_PERIOD_OPTIONS.map((opt) => (
                  <option key={opt.value || "any"} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </div>
        </div>

        {/* Multi-Select Chip Rows */}
        <div className="chip-facets-grid">
          <div className="facet-group">
            <span className="facet-label">Start Term</span>
            <div className="chip-group">
              {TERM_OPTIONS.map((term) => {
                const active = filters.terms.includes(term);
                return (
                  <button
                    key={term}
                    type="button"
                    className={`filter-chip ${active ? "filter-chip--active" : ""}`}
                    onClick={() => update("terms", toggleArrayItem(filters.terms, term))}
                  >
                    {term}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="facet-group">
            <span className="facet-label">Durations</span>
            <div className="chip-group">
              {DURATION_MONTH_OPTIONS.map((opt) => {
                const active = filters.durationMonths.includes(opt.value);
                return (
                  <button
                    key={opt.value}
                    type="button"
                    className={`filter-chip ${active ? "filter-chip--active" : ""}`}
                    onClick={() =>
                      update("durationMonths", toggleArrayItem(filters.durationMonths, opt.value))
                    }
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="facet-group">
            <span className="facet-label">Workplace</span>
            <div className="chip-group">
              {WORKPLACE_TYPE_OPTIONS.map((opt) => {
                const active = filters.workplaceTypes.includes(opt.value);
                return (
                  <button
                    key={opt.value}
                    type="button"
                    className={`filter-chip ${active ? "filter-chip--active" : ""}`}
                    onClick={() =>
                      update("workplaceTypes", toggleArrayItem(filters.workplaceTypes, opt.value))
                    }
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="facet-group">
            <span className="facet-label">Company Size</span>
            <div className="chip-group">
              {SIZE_TIER_OPTIONS.map((tier) => {
                const active = filters.sizeTiers.includes(tier);
                return (
                  <button
                    key={tier}
                    type="button"
                    className={`filter-chip ${active ? "filter-chip--active" : ""}`}
                    onClick={() => update("sizeTiers", toggleArrayItem(filters.sizeTiers, tier))}
                  >
                    {tier}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="facet-group facet-group--wide">
            <span className="facet-label">Disciplines</span>
            <div className="chip-group">
              {DISCIPLINE_OPTIONS.map((opt) => {
                const active = filters.disciplines.includes(opt.value);
                return (
                  <button
                    key={opt.value}
                    type="button"
                    className={`filter-chip ${active ? "filter-chip--active" : ""}`}
                    onClick={() =>
                      update("disciplines", toggleArrayItem(filters.disciplines, opt.value))
                    }
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </div>

      {hasActiveFilters && (
        <div className="filters-actions">
          <button type="button" className="btn-ghost btn-sm" onClick={onReset}>
            Clear all
          </button>
        </div>
      )}
    </section>
  );
}
