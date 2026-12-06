import { useCallback, useEffect, useRef, useState } from "react";
import { triggerRefresh, type FetchRunStatus } from "../api/generated";

export interface CompanyProgressItem {
  companyId: string;
  status: FetchRunStatus;
  jobsFound: number;
  newJobs: number;
}

export interface RefreshProgressState {
  isRefreshing: boolean;
  isTriggering: boolean;
  streamConnected: boolean;
  companies: string[];
  currentCompanyId: string | null;
  completedCompanies: CompanyProgressItem[];
  enrichedCount: number | null;
  lastRunCount: number | null;
  notice: string | null;
  noticeTone: "info" | "warning" | "success" | "error";
}

function isFetchRunStatus(value: unknown): value is FetchRunStatus {
  return value === "success" || value === "failed" || value === "anomaly_detected";
}

export function useRefreshStream(onRunFinished?: () => void) {
  const onRunFinishedRef = useRef(onRunFinished);
  onRunFinishedRef.current = onRunFinished;

  const [state, setState] = useState<RefreshProgressState>({
    isRefreshing: false,
    isTriggering: false,
    streamConnected: false,
    companies: [],
    currentCompanyId: null,
    completedCompanies: [],
    enrichedCount: null,
    lastRunCount: null,
    notice: null,
    noticeTone: "info",
  });

  useEffect(() => {
    const source = new EventSource("/api/v1/refresh/events");

    source.onopen = () => {
      setState((prev) => ({ ...prev, streamConnected: true }));
    };

    source.onerror = () => {
      setState((prev) => ({ ...prev, streamConnected: false }));
    };

    source.onmessage = (event) => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(event.data);
      } catch {
        return;
      }

      if (!parsed || typeof parsed !== "object") {
        return;
      }

      const payload = parsed as Record<string, unknown>;
      const type = payload.type;

      if (type === "run_started") {
        const companies = Array.isArray(payload.companies)
          ? payload.companies.filter((c): c is string => typeof c === "string")
          : [];
        setState((prev) => ({
          ...prev,
          isRefreshing: true,
          companies,
          currentCompanyId: null,
          completedCompanies: [],
          enrichedCount: null,
          lastRunCount: null,
          notice:
            companies.length > 0
              ? `Refreshing ${companies.length} ${companies.length === 1 ? "company" : "companies"}...`
              : "Refresh started...",
          noticeTone: "info",
        }));
        return;
      }

      if (type === "company_started" && typeof payload.company_id === "string") {
        const companyId = payload.company_id;
        setState((prev) => ({
          ...prev,
          isRefreshing: true,
          currentCompanyId: companyId,
          notice: `Fetching ${companyId}...`,
          noticeTone: "info",
        }));
        return;
      }

      if (type === "company_finished" && typeof payload.company_id === "string") {
        const companyId = payload.company_id;
        const status: FetchRunStatus = isFetchRunStatus(payload.status)
          ? payload.status
          : "failed";
        const jobsFound = typeof payload.jobs_found === "number" ? payload.jobs_found : 0;
        const newJobs = typeof payload.new_jobs === "number" ? payload.new_jobs : 0;

        setState((prev) => {
          const filtered = prev.completedCompanies.filter((item) => item.companyId !== companyId);
          return {
            ...prev,
            isRefreshing: true,
            currentCompanyId: prev.currentCompanyId === companyId ? null : prev.currentCompanyId,
            completedCompanies: [...filtered, { companyId, status, jobsFound, newJobs }],
          };
        });
        return;
      }

      if (type === "enrichment_finished") {
        const enrichedCount =
          typeof payload.enriched_count === "number" ? payload.enriched_count : 0;
        setState((prev) => ({
          ...prev,
          enrichedCount,
          notice: `Enriched ${enrichedCount} ${enrichedCount === 1 ? "job" : "jobs"}...`,
          noticeTone: "info",
        }));
        return;
      }

      if (type === "run_finished") {
        const runs = typeof payload.runs === "number" ? payload.runs : 0;
        const errorMessage =
          typeof payload.error === "string" && payload.error.trim()
            ? payload.error.trim()
            : null;
        setState((prev) => {
          if (errorMessage !== null) {
            return {
              ...prev,
              isRefreshing: false,
              currentCompanyId: null,
              lastRunCount: runs,
              notice: `Refresh failed: ${errorMessage}`,
              noticeTone: "error",
            };
          }

          const failedCount = prev.completedCompanies.filter(
            (item) => item.status === "failed",
          ).length;
          const anomalyCount = prev.completedCompanies.filter(
            (item) => item.status === "anomaly_detected",
          ).length;
          const totalNew = prev.completedCompanies.reduce((sum, item) => sum + item.newJobs, 0);

          let summary = `Refresh complete: ${runs} ${runs === 1 ? "company" : "companies"} checked, ${totalNew} new ${totalNew === 1 ? "job" : "jobs"}.`;
          if (prev.enrichedCount !== null && prev.enrichedCount > 0) {
            summary += ` ${prev.enrichedCount} enriched.`;
          }
          if (failedCount > 0 || anomalyCount > 0) {
            const parts: string[] = [];
            if (failedCount > 0) parts.push(`${failedCount} failed`);
            if (anomalyCount > 0) parts.push(`${anomalyCount} anomaly`);
            summary += ` Issues: ${parts.join(", ")}.`;
          }

          return {
            ...prev,
            isRefreshing: false,
            currentCompanyId: null,
            lastRunCount: runs,
            notice: summary,
            noticeTone: failedCount > 0 || anomalyCount > 0 ? "warning" : "success",
          };
        });
        onRunFinishedRef.current?.();
      }
    };

    return () => {
      source.close();
    };
  }, []);

  const startRefresh = useCallback(async (companyId?: string) => {
    setState((prev) => ({ ...prev, isTriggering: true }));
    try {
      const res = await triggerRefresh(
        companyId ? { query: { company_id: companyId } } : undefined,
      );
      if (res.data) {
        setState((prev) => ({
          ...prev,
          isTriggering: false,
          isRefreshing: true,
          notice:
            res.data.message ||
            (companyId ? `Refresh started for ${companyId}.` : "Refresh started."),
          noticeTone: "info",
        }));
        return;
      }

      if (res.response?.status === 409) {
        setState((prev) => ({
          ...prev,
          isTriggering: false,
          isRefreshing: true,
          notice: "A refresh run is already in progress. Streaming live progress...",
          noticeTone: "warning",
        }));
        return;
      }

      if (res.response?.status === 404) {
        setState((prev) => ({
          ...prev,
          isTriggering: false,
          notice: companyId
            ? `Company '${companyId}' was not found in configuration.`
            : "Requested company was not found.",
          noticeTone: "error",
        }));
        return;
      }

      setState((prev) => ({
        ...prev,
        isTriggering: false,
        notice: "Failed to trigger refresh. Please check backend logs.",
        noticeTone: "error",
      }));
    } catch {
      setState((prev) => ({
        ...prev,
        isTriggering: false,
        notice: "Network error while triggering refresh.",
        noticeTone: "error",
      }));
    }
  }, []);

  const dismissNotice = useCallback(() => {
    setState((prev) => ({ ...prev, notice: null }));
  }, []);

  return {
    ...state,
    startRefresh,
    dismissNotice,
  };
}
