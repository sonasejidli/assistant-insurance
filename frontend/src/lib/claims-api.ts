export type Status =
  "running" | "awaiting_review" | "finalizing" | "completed" | "rejected" | "failed";
export type Outcome = "approve" | "deny" | "request_information";
export type Action = "approve" | "edit" | "reject";

export interface Session {
  email: string;
  reviewer: boolean;
}

export interface ClaimDocument {
  name: string;
  text: string;
}

export interface NewClaim {
  description: string;
  policy_text?: string;
  documents: ClaimDocument[];
  language: "az";
}

/** The background work on a claim: first the agents, and after the decision the step that makes it final. */
export interface Job {
  status: "pending" | "running" | "succeeded" | "failed";
  attempts: number;
}

export interface ClaimSummary {
  id: string;
  status: Status;
  submitted_by: string;
  created_at: string;
  updated_at: string;
  job?: Job;
}

export interface LegalSource {
  document: string;
  passage_id: string | null;
  law_name: string | null;
  law_number: string | null;
  article: string | null;
  clause: string | null;
  page: number | null;
  in_force: boolean | null;
}

export interface Risk {
  kind: string;
  severity: "low" | "medium" | "high";
  origin: "rule" | "model";
  explanation: string;
  evidence: string[];
}

interface Payment {
  amount: string | null;
  currency: string | null;
}

/** Submitters get null for risks, recommendation and review. Each finding is null until its agent is done. */
export interface ClaimDetails extends ClaimSummary {
  error: string | null;
  submission: { description: string; documents: ClaimDocument[]; policy_text: string | null };
  facts: {
    summary: string;
    event_type: string | null;
    event_date: string | null;
    notification_date: string | null;
    claimed_amount: string | null;
    currency: string | null;
    missing_documents: string[];
    missing_information: string[];
    unsupported: string[];
    retrieved_documents: ClaimDocument[];
  } | null;
  coverage: {
    status: string;
    reasons: string[];
    contract: string;
    terms: {
      start: string | null;
      end: string | null;
      limit: string | null;
      deductible: string | null;
      currency: string | null;
      /** From the insurer's system, for damage to property only. Absent in analyses made before it existed. */
      property_limit?: string | null;
    };
    clause: string | null;
    exclusions: { quote: string; explanation: string }[];
    unsupported: string[];
    insurance_type?: string | null;
    /** What the model read in the text of the contract. Nothing checks it and no rule uses it. */
    unverified?: {
      start: string | null;
      end: string | null;
      limit: string | null;
      deductible: string | null;
      currency: string | null;
    };
  } | null;
  legal: {
    findings: { statement: string; quote: string; sources: LegalSource[] }[];
    warnings: string[];
    excluded_sources?: string[];
  } | null;
  risks: { risks: Risk[] } | null;
  recommendation: (Payment & { outcome: Outcome | null; reasons: string[] }) | null;
  review:
    | (Payment & {
        action: Action;
        reviewer: string;
        decided_at: string;
        comment: string;
        outcome: Outcome | null;
      })
    | null;
  decision: (Payment & { outcome: Outcome; decided_at: string }) | null;
  steps: { agent: string; status: "completed" | "failed" }[];
}

export interface Decision {
  action: Action;
  comment: string;
  outcome?: Outcome;
  amount?: string;
  currency?: string;
}

export class ClaimsError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | null,
  ) {
    super(code ?? `status ${status}`);
  }
}

async function request<T>(path: string, body?: unknown): Promise<T> {
  const init: RequestInit =
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        };
  const response = await fetch(`/api${path}`, init);
  if (!response.ok) {
    const problem = await response.json().catch(() => null);
    throw new ClaimsError(
      response.status,
      typeof problem?.detail === "string" ? problem.detail : null,
    );
  }
  return response.json();
}

export const getSession = () => request<Session>("/auth/session");
export const getClaim = (id: string) => request<ClaimDetails>(`/claims/analyses/${id}`);
export const submitClaim = (claim: NewClaim) => request<ClaimSummary>("/claims/analyses", claim);
export const decideClaim = (id: string, decision: Decision) =>
  request<ClaimDetails>(`/claims/analyses/${id}/decision`, decision);

export async function listClaims(limit: number, status?: Status): Promise<ClaimSummary[]> {
  const filter = status ? `&status=${status}` : "";
  return (await request<{ analyses: ClaimSummary[] }>(`/claims/analyses?limit=${limit}${filter}`))
    .analyses;
}

/** The backend offers claims only with AGENTS_ENABLED. Without a login it then answers 401 instead of 404. */
export async function claimsEnabled(): Promise<boolean> {
  try {
    const { ok, status } = await fetch("/api/claims/analyses?limit=1");
    return ok || status === 401;
  } catch {
    return false;
  }
}

/** Read "1 200,50" or "1200.50". Return null when the number is not a clear positive amount. */
export function parseAmount(text: string): string | null {
  const value = text.replace(/\s/g, "").replace(",", ".");
  return /^\d{1,13}(\.\d{1,2})?$/.test(value) && Number(value) > 0 ? value : null;
}

export function formatAmount({ amount, currency }: Payment): string {
  if (amount === null) return "";
  const [whole = "", cents = ""] = Number(amount).toFixed(2).split(".");
  return `${whole.replace(/\B(?=(\d{3})+$)/g, " ")},${cents} ${currency ?? ""}`.trim();
}

export function formatDay(value: string): string {
  const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  return day ? `${day[3]}.${day[2]}.${day[1]}` : value;
}

export function formatTime(value: string): string {
  const time = new Date(value);
  const two = (part: number) => String(part).padStart(2, "0");
  return (
    `${two(time.getDate())}.${two(time.getMonth() + 1)}.${time.getFullYear()} ` +
    `${two(time.getHours())}:${two(time.getMinutes())}`
  );
}
