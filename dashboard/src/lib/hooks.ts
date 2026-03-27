import useSWR, { SWRConfiguration } from "swr";
import { fetcher } from "./api";
import type {
  PortfolioOverview,
  PortfolioHistory,
  SystemStatus,
  Thesis,
  Recommendation,
  WatchlistItem,
  Position,
  WorkflowsResponse,
  ResearchMemoryStats,
  PositionResearch,
  TickerReview,
  AgentReflection,
  TrendingOIResponse,
} from "./types";

const REFRESH_MS = 30_000;

// Stop retrying after 3 attempts, back off exponentially
const defaults: SWRConfiguration = {
  errorRetryCount: 3,
  onErrorRetry: (error, _key, _config, revalidate, { retryCount }) => {
    if (error?.message === "Unauthorized") return;
    if (retryCount >= 3) return;
    setTimeout(() => revalidate({ retryCount }), 5000 * 2 ** retryCount);
  },
};

export function usePortfolio(account?: string) {
  const params = new URLSearchParams();
  if (account && account !== "all") params.set("account", account);
  const qs = params.toString();
  return useSWR<PortfolioOverview>(
    `/api/portfolio${qs ? `?${qs}` : ""}`,
    fetcher,
    { ...defaults, refreshInterval: REFRESH_MS }
  );
}

export function usePortfolioHistory(days = 30, account?: string) {
  const params = new URLSearchParams({ days: String(days) });
  if (account && account !== "all") params.set("account", account);
  return useSWR<PortfolioHistory>(
    `/api/portfolio/history?${params}`,
    fetcher,
    { ...defaults, refreshInterval: 60_000 }
  );
}

export function usePositions(status = "open", account?: string) {
  const params = new URLSearchParams({ status });
  if (account && account !== "all") params.set("account", account);
  return useSWR<{ count: number; positions: Position[] }>(
    `/api/positions?${params}`,
    fetcher,
    { ...defaults, refreshInterval: REFRESH_MS }
  );
}

export function useTheses(ticker?: string, account?: string) {
  const params = new URLSearchParams();
  if (ticker) params.set("ticker", ticker);
  if (account && account !== "all") params.set("account", account);
  const url = `/api/theses?${params}`;
  return useSWR<{ count: number; theses: Thesis[] }>(url, fetcher, {
    ...defaults,
    refreshInterval: 60_000,
  });
}

export function useTickerTheses(ticker: string, account?: string) {
  const params = new URLSearchParams();
  if (account && account !== "all") params.set("account", account);
  return useSWR<{ ticker: string; count: number; theses: Thesis[] }>(
    `/api/theses/${ticker}?${params}`,
    fetcher,
    { ...defaults, refreshInterval: 60_000 }
  );
}

export function useReviews(ticker?: string, account?: string) {
  const params = new URLSearchParams();
  if (ticker) params.set("ticker", ticker);
  if (account && account !== "all") params.set("account", account);
  const url = `/api/reviews?${params}`;
  return useSWR<{ count: number; reviews: TickerReview[] }>(url, fetcher, {
    ...defaults,
    refreshInterval: 60_000,
  });
}

export function useTickerReviews(ticker: string, account?: string) {
  const params = new URLSearchParams();
  if (account && account !== "all") params.set("account", account);
  return useSWR<{ ticker: string; count: number; reviews: TickerReview[] }>(
    `/api/reviews/${ticker}?${params}`,
    fetcher,
    { ...defaults, refreshInterval: 60_000 }
  );
}

export function useRecommendations(status = "all", account?: string) {
  const params = new URLSearchParams({ status });
  if (account && account !== "all") params.set("account", account);
  return useSWR<{ count: number; recommendations: Recommendation[] }>(
    `/api/recommendations?${params}`,
    fetcher,
    { ...defaults, refreshInterval: REFRESH_MS }
  );
}

export function useWatchlist() {
  return useSWR<{ count: number; watchlist: WatchlistItem[] }>(
    "/api/watchlist",
    fetcher,
    { ...defaults, refreshInterval: 60_000 }
  );
}

export function useSystemStatus() {
  return useSWR<SystemStatus>("/api/status", fetcher, {
    ...defaults,
    refreshInterval: REFRESH_MS,
  });
}

export function useWorkflows() {
  return useSWR<WorkflowsResponse>("/api/workflows", fetcher, {
    ...defaults,
    refreshInterval: 60_000,
  });
}

export function usePositionResearch(positionId: number | null) {
  return useSWR<PositionResearch>(
    positionId ? `/api/positions/${positionId}/research` : null,
    fetcher,
    { ...defaults, refreshInterval: 60_000 }
  );
}

export function useResearchMemory() {
  return useSWR<ResearchMemoryStats>("/api/research-memory", fetcher, {
    ...defaults,
    refreshInterval: 60_000,
  });
}

export function useTrendingOI(ticker: string, hours = 8) {
  const params = new URLSearchParams({ hours: String(hours) });
  return useSWR<TrendingOIResponse>(
    `/api/trending-oi/${ticker}?${params}`,
    fetcher,
    { ...defaults, refreshInterval: REFRESH_MS }
  );
}

export function useAgentReflections(role?: string) {
  const params = new URLSearchParams();
  if (role) params.set("role", role);
  const qs = params.toString();
  return useSWR<{ count: number; reflections: AgentReflection[] }>(
    `/api/agent-reflections${qs ? `?${qs}` : ""}`,
    fetcher,
    { ...defaults, refreshInterval: 60_000 }
  );
}
