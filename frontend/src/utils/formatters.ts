import type {
  EnrichmentStatus,
  FetchRunStatus,
  JobCompanyState,
  JobUserStatus,
  PositionType,
  WorkType,
} from "../api/generated";

export const POSITION_TYPE_OPTIONS: Array<{ value: PositionType; label: string }> = [
  { value: "intern", label: "Intern" },
  { value: "new_grad", label: "New Grad" },
  { value: "full_time", label: "Full Time" },
  { value: "contract", label: "Contract" },
  { value: "part_time", label: "Part Time" },
  { value: "unknown", label: "Unknown" },
];

export const WORK_TYPE_OPTIONS: Array<{ value: WorkType; label: string }> = [
  { value: "remote", label: "Remote" },
  { value: "hybrid", label: "Hybrid" },
  { value: "onsite", label: "Onsite" },
  { value: "unknown", label: "Unknown" },
];

export const JOB_STATUS_OPTIONS: Array<{ value: JobUserStatus; label: string }> = [
  { value: "unseen", label: "Unseen" },
  { value: "viewed", label: "Viewed" },
  { value: "applied", label: "Applied" },
  { value: "dismissed", label: "Dismissed" },
];

export const COMPANY_STATE_OPTIONS: Array<{ value: JobCompanyState; label: string }> = [
  { value: "active", label: "Active" },
  { value: "expired", label: "Expired" },
];

export const TERM_OPTIONS: readonly string[] = [
  "Winter 2027",
  "Summer 2027",
  "Fall 2027",
  "Rolling",
];

export const DURATION_MONTH_OPTIONS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 4, label: "4m" },
  { value: 8, label: "8m" },
  { value: 12, label: "12m" },
  { value: 16, label: "16m" },
];

export const DISCIPLINE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "robotics", label: "Robotics" },
  { value: "mechatronics", label: "Mechatronics" },
  { value: "mechanical", label: "Mechanical" },
  { value: "electrical", label: "Electrical" },
  { value: "firmware", label: "Firmware" },
  { value: "software", label: "Software" },
];

export const WORKPLACE_TYPE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "onsite", label: "On-site" },
  { value: "hybrid", label: "Hybrid" },
  { value: "remote", label: "Remote" },
];

export const SIZE_TIER_OPTIONS: readonly string[] = ["1-50", "51-200", "201-1000", "1000+"];

export const PAY_PERIOD_OPTIONS: ReadonlyArray<{ value: "" | "hour" | "year"; label: string }> = [
  { value: "", label: "Any period" },
  { value: "hour", label: "Hourly (/hr)" },
  { value: "year", label: "Yearly (/yr)" },
];

export function formatWorkplaceLabel(
  workplaceType: string | null | undefined,
  fallbackWorkType?: WorkType | null,
): string | null {
  const raw = (workplaceType ?? fallbackWorkType ?? "").toLowerCase();
  if (!raw || raw === "unknown") {
    return null;
  }
  if (raw === "onsite" || raw === "on-site") {
    return "On-site";
  }
  if (raw === "hybrid") {
    return "Hybrid";
  }
  if (raw === "remote") {
    return "Remote";
  }
  return raw.charAt(0).toUpperCase() + raw.slice(1);
}

export function formatDisciplineLabel(discipline: string): string {
  const match = DISCIPLINE_OPTIONS.find((opt) => opt.value === discipline.toLowerCase());
  if (match) {
    return match.label;
  }
  return discipline.charAt(0).toUpperCase() + discipline.slice(1);
}

function formatMoneyAmount(amount: number, period: string | null | undefined): string {
  if (period === "year" && amount >= 1000) {
    const k = amount / 1000;
    const rounded = Number.isInteger(k) ? String(k) : k.toFixed(1);
    return `$${rounded}k`;
  }
  const formatted = Number.isInteger(amount) ? String(amount) : amount.toFixed(2);
  return `$${formatted}`;
}

export function formatPayRange(job: {
  pay_min?: number | null;
  pay_max?: number | null;
  pay_currency?: string | null;
  pay_period?: string | null;
  pay_raw?: string | null;
}): string | null {
  const { pay_min: min, pay_max: max, pay_currency: currency, pay_period: period, pay_raw: raw } = job;
  if (min != null || max != null) {
    const suffix = period === "hour" ? "/hr" : period === "year" ? "/yr" : "";
    const curr = currency ? ` ${currency.toUpperCase()}` : "";
    if (min != null && max != null && min !== max) {
      return `${formatMoneyAmount(min, period)}–${formatMoneyAmount(max, period)}${suffix}${curr}`;
    }
    const single = min ?? max!;
    return `${formatMoneyAmount(single, period)}${suffix}${curr}`;
  }
  if (raw && raw.trim()) {
    return raw.trim();
  }
  return null;
}

export function formatEnumLabel(
  value:
    | PositionType
    | WorkType
    | JobUserStatus
    | JobCompanyState
    | EnrichmentStatus
    | FetchRunStatus
    | null
    | undefined,
  fallback = "—",
): string {
  if (!value) {
    return fallback;
  }
  return value
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  }).format(date);
}

export function formatDurationMs(startedIso: string, finishedIso: string): string {
  const start = new Date(startedIso).getTime();
  const end = new Date(finishedIso).getTime();
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) {
    return "—";
  }
  const ms = end - start;
  if (ms < 1000) {
    return `${ms}ms`;
  }
  const seconds = ms / 1000;
  if (seconds < 60) {
    return `${seconds.toFixed(1)}s`;
  }
  const mins = Math.floor(seconds / 60);
  const remSec = Math.round(seconds % 60);
  return `${mins}m ${remSec}s`;
}

const BLOCK_TAGS = new Set([
  "ADDRESS",
  "ARTICLE",
  "ASIDE",
  "BLOCKQUOTE",
  "DD",
  "DIV",
  "DL",
  "DT",
  "FIELDSET",
  "FIGCAPTION",
  "FIGURE",
  "FOOTER",
  "H1",
  "H2",
  "H3",
  "H4",
  "H5",
  "H6",
  "HEADER",
  "HR",
  "MAIN",
  "NAV",
  "OL",
  "P",
  "PRE",
  "SECTION",
  "TABLE",
  "TR",
  "UL",
]);

const STRIP_TAGS = new Set([
  "SCRIPT",
  "STYLE",
  "NOSCRIPT",
  "IFRAME",
  "OBJECT",
  "EMBED",
  "SVG",
  "TEMPLATE",
]);

function extractSafeText(node: Node, out: string[]): void {
  if (node.nodeType === Node.TEXT_NODE) {
    const text = node.textContent ?? "";
    if (text) {
      out.push(text);
    }
    return;
  }

  if (node.nodeType !== Node.ELEMENT_NODE) {
    return;
  }

  const el = node as Element;
  const tag = el.tagName.toUpperCase();

  if (STRIP_TAGS.has(tag)) {
    return;
  }

  if (tag === "BR") {
    out.push("\n");
    return;
  }

  if (tag === "LI") {
    out.push("\n• ");
    for (const child of Array.from(el.childNodes)) {
      extractSafeText(child, out);
    }
    out.push("\n");
    return;
  }

  const isBlock = BLOCK_TAGS.has(tag);
  if (isBlock) {
    out.push("\n");
  }

  for (const child of Array.from(el.childNodes)) {
    extractSafeText(child, out);
  }

  if (isBlock) {
    out.push("\n");
  }
}

/**
 * Safely convert potentially HTML-formatted ATS raw descriptions into clean plain text.
 * Uses DOMParser (inert document, no script execution) and never outputs raw HTML.
 */
export function sanitizeDescriptionToText(raw: string): string {
  if (!raw || !raw.trim()) {
    return "";
  }

  const looksLikeHtml = /<[a-z][\s\S]*>/i.test(raw) || /&(?:amp|lt|gt|quot|nbsp|#\d+);/i.test(raw);
  if (!looksLikeHtml) {
    return raw.replace(/\r\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  }

  if (typeof DOMParser === "undefined") {
    return raw
      .replace(/<[^>]+>/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  const doc = new DOMParser().parseFromString(raw, "text/html");
  const chunks: string[] = [];
  extractSafeText(doc.body, chunks);

  return chunks
    .join("")
    .replace(/\u00a0/g, " ")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n[ \t]+/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}
