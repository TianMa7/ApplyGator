import type { JobFilterState } from "../components/JobFilters";

export const FILTER_PRESETS_STORAGE_KEY = "applygator.filterPresets.v1";

export interface SavedFilterPreset {
  id: string;
  name: string;
  filters: JobFilterState;
  createdAt: string;
}

function isStringArray(val: unknown): val is string[] {
  return Array.isArray(val) && val.every((item) => typeof item === "string");
}

function isNumberArray(val: unknown): val is number[] {
  return Array.isArray(val) && val.every((item) => typeof item === "number" && Number.isFinite(item));
}

function sanitizeFilterState(raw: unknown, defaults: JobFilterState): JobFilterState {
  if (!raw || typeof raw !== "object") {
    return { ...defaults };
  }
  const obj = raw as Record<string, unknown>;
  const activeMode =
    obj.activeMode === "active" || obj.activeMode === "all" || obj.activeMode === "expired"
      ? obj.activeMode
      : defaults.activeMode;
  const payPeriod =
    obj.payPeriod === "" || obj.payPeriod === "hour" || obj.payPeriod === "year"
      ? obj.payPeriod
      : defaults.payPeriod;
  const minProb =
    typeof obj.minInternshipProbability === "number" &&
    obj.minInternshipProbability >= 0 &&
    obj.minInternshipProbability <= 1
      ? obj.minInternshipProbability
      : defaults.minInternshipProbability;

  return {
    ...defaults,
    search: typeof obj.search === "string" ? obj.search : defaults.search,
    companyId: typeof obj.companyId === "string" ? obj.companyId : defaults.companyId,
    role: typeof obj.role === "string" ? obj.role : defaults.role,
    location: typeof obj.location === "string" ? obj.location : defaults.location,
    duration: typeof obj.duration === "string" ? obj.duration : defaults.duration,
    positionType:
      typeof obj.positionType === "string"
        ? (obj.positionType as JobFilterState["positionType"])
        : defaults.positionType,
    workType:
      typeof obj.workType === "string"
        ? (obj.workType as JobFilterState["workType"])
        : defaults.workType,
    status:
      typeof obj.status === "string"
        ? (obj.status as JobFilterState["status"])
        : defaults.status,
    isSaved:
      obj.isSaved === "" || obj.isSaved === "true" || obj.isSaved === "false"
        ? obj.isSaved
        : defaults.isSaved,
    activeMode,
    internshipsOnly:
      typeof obj.internshipsOnly === "boolean" ? obj.internshipsOnly : defaults.internshipsOnly,
    minInternshipProbability: minProb,
    terms: isStringArray(obj.terms) ? obj.terms : [...defaults.terms],
    durationMonths: isNumberArray(obj.durationMonths)
      ? obj.durationMonths
      : [...defaults.durationMonths],
    disciplines: isStringArray(obj.disciplines) ? obj.disciplines : [...defaults.disciplines],
    workplaceTypes: isStringArray(obj.workplaceTypes)
      ? obj.workplaceTypes
      : [...defaults.workplaceTypes],
    sizeTiers: isStringArray(obj.sizeTiers) ? obj.sizeTiers : [...defaults.sizeTiers],
    payMin: typeof obj.payMin === "string" ? obj.payMin : defaults.payMin,
    payPeriod,
  };
}

export function loadFilterPresets(defaults: JobFilterState): SavedFilterPreset[] {
  if (typeof window === "undefined" || !window.localStorage) {
    return [];
  }
  try {
    const raw = window.localStorage.getItem(FILTER_PRESETS_STORAGE_KEY);
    if (!raw) {
      return [];
    }
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) {
      return [];
    }
    const presets: SavedFilterPreset[] = [];
    for (const item of parsed) {
      if (!item || typeof item !== "object") {
        continue;
      }
      const record = item as Record<string, unknown>;
      if (typeof record.id !== "string" || typeof record.name !== "string" || !record.name.trim()) {
        continue;
      }
      presets.push({
        id: record.id,
        name: record.name.trim(),
        filters: sanitizeFilterState(record.filters, defaults),
        createdAt: typeof record.createdAt === "string" ? record.createdAt : new Date().toISOString(),
      });
    }
    return presets;
  } catch {
    return [];
  }
}

export function saveFilterPresets(presets: SavedFilterPreset[]): void {
  if (typeof window === "undefined" || !window.localStorage) {
    return;
  }
  try {
    window.localStorage.setItem(FILTER_PRESETS_STORAGE_KEY, JSON.stringify(presets));
  } catch {
    // Ignore storage quota or privacy-mode errors gracefully
  }
}
