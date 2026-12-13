import type {
  AuthUser,
  CaseDetail,
  CaseSummary,
  NotificationRecord,
  PRDVersionRecord,
  TicketRecord,
  TokenResponse,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_URL || "http://localhost:8000").replace(/\/$/, "");
const TOKEN_KEY = "closeloop_token";
const USER_KEY = "closeloop_user";

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function getStoredUser(): AuthUser | null {
  const raw = localStorage.getItem(USER_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as AuthUser;
  } catch {
    return null;
  }
}

export function saveAuth(resp: TokenResponse): void {
  localStorage.setItem(TOKEN_KEY, resp.access_token);
  localStorage.setItem(USER_KEY, JSON.stringify(resp.user));
}

export function clearAuth(): void {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init.headers as Record<string, string>) || {}),
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const errBody = (await resp.json()) as { detail?: string };
      if (errBody?.detail) detail = errBody.detail;
    } catch {
      // ignore parse failure
    }
    if (resp.status === 401 && path !== "/auth/login") {
      clearAuth();
    }
    throw new ApiError(detail, resp.status);
  }
  return (await resp.json()) as T;
}

export const api = {
  login: (username: string, password: string) =>
    request<TokenResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),

  me: () => request<AuthUser>("/auth/me"),

  listCases: () => request<CaseSummary[]>("/cases"),

  createCase: (message: string, title?: string, demoWrongFirstPatch = false) =>
    request<CaseDetail>("/cases", {
      method: "POST",
      body: JSON.stringify({
        message,
        title: title?.trim() || undefined,
        demo_wrong_first_patch: demoWrongFirstPatch,
      }),
    }),

  getCase: (caseId: string) => request<CaseDetail>(`/cases/${caseId}`),

  addMessage: (caseId: string, message: string, demoWrongFirstPatch = false) =>
    request<CaseDetail>(`/cases/${caseId}/messages`, {
      method: "POST",
      body: JSON.stringify({ message, demo_wrong_first_patch: demoWrongFirstPatch }),
    }),

  generatePrd: (caseId: string, additionalContext?: string) =>
    request<PRDVersionRecord>(`/cases/${caseId}/prd`, {
      method: "POST",
      body: JSON.stringify({ additional_context: additionalContext?.trim() || undefined }),
    }),

  submitStakeholderFeedback: (caseId: string, statement: string, topic?: string) =>
    request<{ conflict_detected: boolean; conflict: unknown; prd_version: PRDVersionRecord }>(
      `/cases/${caseId}/prd/feedback`,
      {
        method: "POST",
        body: JSON.stringify({ statement, topic: topic?.trim() || undefined }),
      }
    ),

  resolveConflict: (
    caseId: string,
    conflictId: number,
    chosenOption: string,
    decision: string,
    reason: string
  ) =>
    request<{ conflict: unknown; prd_version: PRDVersionRecord }>(
      `/cases/${caseId}/prd/conflicts/${conflictId}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({ chosen_option: chosenOption, decision, reason }),
      }
    ),

  approvePrd: (caseId: string, version: number, notes?: string) =>
    request<{ approval: unknown; tickets: TicketRecord[]; idempotent_replay: boolean }>(
      `/cases/${caseId}/prd/approve`,
      {
        method: "POST",
        body: JSON.stringify({ version, notes: notes?.trim() || undefined }),
      }
    ),

  updateTicket: (ticketId: string, status: string, blockerReason?: string) =>
    request<TicketRecord>(`/tickets/${ticketId}`, {
      method: "PATCH",
      body: JSON.stringify({
        status,
        blocker_reason: status === "blocked" ? blockerReason : undefined,
      }),
    }),

  runFollowups: () =>
    request<{
      cases_scanned: number;
      notifications_created: number;
      notifications: NotificationRecord[];
    }>("/follow-ups/run", { method: "POST" }),

  listNotifications: () => request<NotificationRecord[]>("/notifications"),

  confirmCase: (caseId: string, notes?: string) =>
    request<CaseDetail>(`/cases/${caseId}/confirm`, {
      method: "POST",
      body: JSON.stringify({ notes: notes?.trim() || undefined }),
    }),

  reopenCase: (caseId: string, reason: string) =>
    request<CaseDetail>(`/cases/${caseId}/reopen`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
};
