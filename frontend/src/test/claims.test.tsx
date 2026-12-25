import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Platform } from "@/components/platform";
import { formatAmount, parseAmount, type ClaimDetails } from "@/lib/claims-api";
import { claimsText as text } from "@/lib/claims-text";
import { ui } from "@/lib/ui-text";

vi.mock("@/components/live-workspace", () => ({
  LiveWorkspace: () => <div>Test chat</div>,
}));

const ID = "a".repeat(32);
const CLAIMANT = { email: "claimant@example.com", reviewer: false };
const EXPERT = { email: "expert@example.com", reviewer: true };

const CLAIM: ClaimDetails = {
  id: ID,
  status: "awaiting_review",
  submitted_by: CLAIMANT.email,
  created_at: "2026-05-14T08:00:00Z",
  updated_at: "2026-05-14T08:01:00Z",
  error: null,
  submission: {
    description: "Avtomobilimə dəydilər.",
    documents: [{ name: "usta.txt", text: "Təmir 900 AZN." }],
    policy_text: "Kasko müqaviləsi.",
  },
  facts: {
    summary: "Dayanmış avtomobil zədələnib.",
    event_type: "toqquşma",
    event_date: "2026-05-12",
    notification_date: null,
    claimed_amount: "1200.50",
    currency: "AZN",
    missing_documents: ["qaimə"],
    missing_information: [],
    unsupported: [],
    retrieved_documents: [],
  },
  coverage: {
    status: "covered",
    reasons: ["clause_grants_coverage"],
    contract: "submitted",
    terms: {
      start: "2026-01-01",
      end: "2026-12-31",
      limit: "5000",
      deductible: null,
      currency: "AZN",
    },
    clause: "Toqquşma zərəri ödənilir.",
    exclusions: [],
    unsupported: [],
    insurance_type: "voluntary",
  },
  legal: {
    findings: [
      {
        statement: "Sənəd tələb olunur.",
        quote: "zərərin məbləğini təsdiqləyən sənəd",
        sources: [
          {
            document: "a.pdf",
            passage_id: "p",
            law_name: "Sığorta fəaliyyəti haqqında",
            law_number: null,
            article: "17",
            clause: "17.1",
            page: 9,
            in_force: null,
          },
        ],
      },
    ],
    warnings: ["validity_not_verified"],
    excluded_sources: ["Sosial sığorta haqqında"],
  },
  risks: {
    risks: [
      {
        kind: "contract_not_verified",
        severity: "low",
        origin: "rule",
        explanation: "",
        evidence: [],
      },
      {
        kind: "inconsistent_amounts",
        severity: "high",
        origin: "model",
        explanation: "İki məbləğ var.",
        evidence: ["təmir dəyəri 900 AZN"],
      },
    ],
  },
  recommendation: {
    outcome: "request_information",
    reasons: ["missing_documents", "missing_documents", "a_new_code"],
    amount: null,
    currency: null,
  },
  review: null,
  decision: null,
  steps: [],
};
const DECISION = {
  outcome: "request_information",
  decided_at: "2026-05-15T08:00:00Z",
  amount: null,
  currency: null,
} as const;
const DECIDED: ClaimDetails = {
  ...CLAIM,
  status: "completed",
  decision: DECISION,
  review: {
    action: "approve",
    reviewer: EXPERT.email,
    decided_at: DECISION.decided_at,
    comment: "",
    outcome: null,
    amount: null,
    currency: null,
  },
};
/** What the backend sends to the person who submitted the claim. */
const hidden = { risks: null, recommendation: null, review: null };

type Reply = { status?: number; body: unknown };
/** Answer each request with the reply for "METHOD path". A list is used up one by one, and its last reply stays. */
function backend(replies: Record<string, Reply | Reply[]>) {
  const request = vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.replace("/api", "")}`;
    const found = replies[key];
    if (!found) throw new Error(`Unexpected request: ${key}`);
    const reply = Array.isArray(found) ? (found.length > 1 ? found.shift()! : found[0]!) : found;
    return Response.json(reply.body, { status: reply.status ?? 200 });
  });
  vi.stubGlobal("fetch", request);
  return request;
}

function open(path: string) {
  window.history.replaceState(null, "", path);
  render(<Platform />);
}

const sent = (request: ReturnType<typeof backend>) =>
  request.mock.calls
    .filter(([, init]) => init?.method === "POST")
    .map(([url, init]) => [url, JSON.parse(String(init?.body))]);

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("access", () => {
  it.each([
    [200, true],
    [401, true],
    [404, false],
  ])("links to claims only when the backend offers them (%s)", async (status, shown) => {
    const request = backend({ "GET /claims/analyses?limit=1": { status, body: { analyses: [] } } });
    open("/");
    await act(async () => {
      await request.mock.results[0]?.value;
    });
    expect(Boolean(screen.queryByRole("link", { name: text.nav }))).toBe(shown);
  });

  it("asks for a login and returns to the claim", async () => {
    backend({
      "GET /auth/session": [
        { status: 401, body: { detail: "session_required" } },
        { body: CLAIMANT },
      ],
      "POST /auth/login": { body: { email: CLAIMANT.email } },
      [`GET /claims/analyses/${ID}`]: { body: { ...CLAIM, ...hidden } },
    });
    open(`/claims/${ID}`);
    fireEvent.change(await screen.findByLabelText(ui.account.email), {
      target: { value: CLAIMANT.email },
    });
    fireEvent.change(screen.getByLabelText(ui.account.password), {
      target: { value: "a password" },
    });
    fireEvent.click(screen.getByRole("button", { name: ui.account.login }));
    expect(await screen.findByText(text.status.awaiting_review)).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/claims/${ID}`);
  });

  it.each(["https://evil.example", "//evil.example", "/claims/../x", "javascript:alert(1)"])(
    "does not follow %s after signing in",
    async (next) => {
      backend({ "POST /auth/login": { body: { email: CLAIMANT.email } } });
      open(`/signin?next=${next}`);
      fireEvent.change(screen.getByLabelText(ui.account.email), {
        target: { value: CLAIMANT.email },
      });
      fireEvent.change(screen.getByLabelText(ui.account.password), {
        target: { value: "a password" },
      });
      fireEvent.click(screen.getByRole("button", { name: ui.account.login }));
      expect(await screen.findByText("Test chat")).toBeInTheDocument();
      expect(window.location.pathname).toBe("/workspace");
    },
  );

  it("says so when claims are switched off", async () => {
    backend({
      "GET /auth/session": { body: CLAIMANT },
      "GET /claims/analyses?limit=100": { status: 404, body: { detail: "Not Found" } },
    });
    open("/claims");
    expect(await screen.findByRole("alert")).toHaveTextContent(text.errors.unavailable);
  });
});

describe("submitting a claim", () => {
  it("sends the texts once and opens the claim", async () => {
    const request = backend({
      "GET /auth/session": { body: CLAIMANT },
      "POST /claims/analyses": { status: 202, body: { ...CLAIM, status: "running" } },
      [`GET /claims/analyses/${ID}`]: {
        body: { ...CLAIM, ...hidden, status: "running", facts: null },
      },
    });
    open("/claims/new");
    const button = await screen.findByRole("button", { name: text.form.submit });
    expect(screen.getByText(text.form.privacy)).toBeInTheDocument();
    fireEvent.click(button);
    expect(screen.getByRole("alert")).toHaveTextContent(text.form.descriptionMissing);

    fireEvent.change(screen.getByLabelText(text.form.description), {
      target: { value: "Toqquşma" },
    });
    fireEvent.change(screen.getByLabelText(text.form.policy), { target: { value: "Müqavilə" } });
    fireEvent.click(screen.getByRole("button", { name: text.form.add }));
    fireEvent.click(button);
    expect(screen.getByRole("alert")).toHaveTextContent(text.form.documentIncomplete);
    expect(sent(request)).toEqual([]);

    fireEvent.change(screen.getByLabelText(text.form.documentName(1)), {
      target: { value: "usta.txt" },
    });
    fireEvent.change(screen.getByLabelText(text.form.documentText(1)), {
      target: { value: "900 AZN" },
    });
    fireEvent.submit(button.closest("form")!);
    fireEvent.submit(button.closest("form")!);
    expect(await screen.findByText(text.details.running)).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/claims/${ID}`);
    expect(sent(request)).toEqual([
      [
        "/api/claims/analyses",
        {
          description: "Toqquşma",
          documents: [{ name: "usta.txt", text: "900 AZN" }],
          policy_text: "Müqavilə",
          language: "az",
        },
      ],
    ]);
  });

  it("keeps the text when the session has ended or the text is too long", async () => {
    backend({
      "GET /auth/session": { body: CLAIMANT },
      "POST /claims/analyses": { status: 401, body: { detail: "session_required" } },
    });
    open("/claims/new");
    const field = await screen.findByLabelText(text.form.description);
    fireEvent.change(field, { target: { value: "a".repeat(100_001) } });
    fireEvent.click(screen.getByRole("button", { name: text.form.submit }));
    expect(screen.getByRole("alert")).toHaveTextContent(text.form.tooLong);
    fireEvent.change(field, { target: { value: "Toqquşma" } });
    fireEvent.click(screen.getByRole("button", { name: text.form.submit }));
    expect(await screen.findByText(text.errors.session)).toBeInTheDocument();
    expect(field).toHaveValue("Toqquşma");
    expect(screen.getByRole("button", { name: text.form.submit })).toBeEnabled();
  });
});

describe("my claims", () => {
  it("lists them and shows the decision with what is missing", async () => {
    backend({
      "GET /auth/session": { body: CLAIMANT },
      "GET /claims/analyses?limit=100": { body: { analyses: [DECIDED] } },
      [`GET /claims/analyses/${ID}`]: {
        body: {
          ...DECIDED,
          ...hidden,
          coverage: {
            ...DECIDED.coverage,
            reasons: ["contract_not_confirmed"],
            terms: { ...DECIDED.coverage?.terms, property_limit: "40000" },
          },
        },
      },
    });
    open("/claims");
    expect(await screen.findByRole("heading", { name: text.list.title })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text.list.open })).not.toBeInTheDocument();
    fireEvent.click(await screen.findByText(text.status.completed));
    expect(await screen.findByText(text.decision.request_information)).toBeInTheDocument();
    expect(screen.getByText("qaimə")).toBeInTheDocument();
    for (const name of [text.review.title, text.details.risks, text.details.law])
      expect(screen.queryByRole("heading", { name })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text.review.submit })).not.toBeInTheDocument();
    // The reply holds the coverage finding with the terms of the insurer's record. The claimant's page shows none of it.
    for (const kept of [
      "contract_not_confirmed",
      text.code("contract_not_confirmed"),
      text.code("property_limit"),
      "40000",
      "40 000",
    ])
      expect(document.body.textContent).not.toContain(kept);
  });

  it("refreshes while the agents work and then stops", async () => {
    vi.useFakeTimers();
    const request = backend({
      "GET /auth/session": { body: CLAIMANT },
      [`GET /claims/analyses/${ID}`]: [
        { body: { ...CLAIM, ...hidden, status: "running", facts: null } },
        { body: { ...CLAIM, ...hidden } },
      ],
    });
    open(`/claims/${ID}`);
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(screen.getByText(text.details.running)).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(screen.getByText(text.details.waiting)).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(request).toHaveBeenCalledTimes(3);
  });
});

describe("expert review", () => {
  const path = `GET /claims/analyses/${ID}`;
  const decide = `POST /claims/analyses/${ID}/decision`;

  async function review(
    replies: Record<string, Reply | Reply[]> = {},
    claim: ClaimDetails = CLAIM,
  ) {
    const request = backend({
      "GET /auth/session": { body: EXPERT },
      [path]: { body: claim },
      ...replies,
    });
    open(`/claims/${ID}`);
    await screen.findByRole("heading", { name: text.details.title });
    return request;
  }
  const choose = (name: string) => fireEvent.click(screen.getByRole("radio", { name }));
  const confirm = () => fireEvent.click(screen.getByRole("button", { name: text.review.submit }));

  it("lists open cases first", async () => {
    const request = backend({
      "GET /auth/session": { body: EXPERT },
      "GET /claims/analyses?limit=100&status=awaiting_review": { body: { analyses: [CLAIM] } },
      "GET /claims/analyses?limit=100": { body: { analyses: [] } },
    });
    open("/claims");
    expect(await screen.findByText(`${text.list.by}: ${CLAIMANT.email}`)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: text.list.all }));
    expect(await screen.findByText(text.list.noneAtAll)).toBeInTheDocument();
    expect(request).toHaveBeenCalledTimes(3);
  });

  it("shows every finding with its evidence, the gravest risk first", async () => {
    await review();
    // An analysis made before the limit for damage to property existed has no such row, and no empty amount.
    expect(screen.queryByText(text.code("property_limit"))).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("NaN");
    for (const shown of [
      "Dayanmış avtomobil zədələnib.",
      "12.05.2026",
      "1 200,50 AZN",
      "01.01.2026 – 31.12.2026",
      "Toqquşma zərəri ödənilir.",
      "zərərin məbləğini təsdiqləyən sənəd",
      "təmir dəyəri 900 AZN",
      text.code("voluntary"),
      text.details.forceUnknown,
      "Sosial sığorta haqqında",
      "a_new_code",
    ])
      expect(screen.getByText(shown)).toBeInTheDocument();
    const risks = screen.getByRole("heading", { name: text.details.risks }).closest("section")!;
    const [first, second] = within(risks).getAllByRole("listitem");
    expect(first).toHaveTextContent(text.code("inconsistent_amounts"));
    expect(second).toHaveTextContent(text.code("contract_not_verified"));
    expect(screen.getAllByText(text.code("missing_documents"))).toHaveLength(1);
  });

  it("shows the limit for damage to property beside the limit of the contract", async () => {
    await review(
      {},
      {
        ...CLAIM,
        coverage: {
          ...CLAIM.coverage!,
          status: "undetermined",
          reasons: ["event_outside_recorded_period", "contract_differs_from_record"],
          contract: "insurer_system",
          terms: { ...CLAIM.coverage!.terms, property_limit: "40000" },
        },
      },
    );
    const coverage = screen
      .getByRole("heading", { name: text.details.coverage })
      .closest("section")!;
    for (const shown of [
      text.code("event_outside_recorded_period"),
      text.code("contract_differs_from_record"),
      text.code("property_limit"),
      "40 000,00 AZN",
      "5 000,00 AZN",
    ])
      expect(within(coverage).getByText(shown)).toBeInTheDocument();
  });

  it("shows what the model read in the text apart, as unverified", async () => {
    await review(
      {},
      {
        ...CLAIM,
        coverage: {
          ...CLAIM.coverage!,
          contract: "insurer_system",
          terms: { ...CLAIM.coverage!.terms, limit: null },
          unverified: { start: null, end: null, limit: "7000", deductible: "100", currency: "AZN" },
        },
      },
    );
    const coverage = screen
      .getByRole("heading", { name: text.details.coverage })
      .closest("section")!;
    for (const shown of [text.details.unverified, "7 000,00 AZN", "100,00 AZN"])
      expect(within(coverage).getByText(shown)).toBeInTheDocument();
  });

  it("leaves that part out when nothing was read in the text", async () => {
    await review({}, CLAIM);
    expect(screen.queryByText(text.details.unverified)).not.toBeInTheDocument();
  });

  it("names every new reason in words", () => {
    for (const code of [
      "policy_not_found",
      "contract_not_confirmed",
      "contract_differs_from_record",
      "start_differs_from_record",
      "end_differs_from_record",
      "deductible_differs_from_record",
      "event_outside_recorded_period",
      "claim_exceeds_property_limit",
      "claim_exceeds_unverified_limit",
      "event_date_not_confirmed",
      "contract_for_unknown_policy",
      "property_limit",
    ])
      expect(text.code(code)).not.toBe(code);
    // What the claimant reads says nothing of the insurer's system, and the two limits are told apart.
    expect(text.code("contract_not_confirmed")).toBe("Müqavilə hələ təsdiqlənməyib");
    expect(text.code("contract_not_confirmed")).not.toBe(text.code("policy_not_found"));
    expect(text.code("claim_exceeds_property_limit")).not.toBe(text.code("claim_exceeds_limit"));
    // The limit for property is no verdict: the label hands the question to the expert.
    expect(text.code("claim_exceeds_property_limit")).toContain("ekspert");
    // Each differing term has words of its own.
    expect(text.code("start_differs_from_record")).toContain("Başlanğıc");
    expect(text.code("end_differs_from_record")).toContain("Bitmə");
    expect(text.code("deductible_differs_from_record")).toContain("Azadolma");
  });

  it("accepts the recommendation only after it was chosen", async () => {
    const request = await review({
      [decide]: { body: DECIDED },
      [path]: [{ body: CLAIM }, { body: DECIDED }],
    });
    confirm();
    expect(screen.getByRole("alert")).toHaveTextContent(text.review.chooseAction);
    expect(sent(request)).toEqual([]);
    choose(text.action.approve);
    expect(screen.getByText(text.review.result, { exact: false })).toHaveTextContent(
      text.outcome.request_information,
    );
    confirm();
    expect(await screen.findByText(text.decision.request_information)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text.review.submit })).not.toBeInTheDocument();
    expect(sent(request)).toEqual([
      [`/api/claims/analyses/${ID}/decision`, { action: "approve", comment: "" }],
    ]);
  });

  it("sends another decision with its amount and comment", async () => {
    const request = await review({ [decide]: { body: DECIDED } });
    choose(text.action.edit);
    confirm();
    expect(screen.getByRole("alert")).toHaveTextContent(text.review.chooseOutcome);
    fireEvent.change(screen.getByLabelText(text.review.outcome), { target: { value: "approve" } });
    fireEvent.change(screen.getByLabelText(text.review.amount), { target: { value: "1.200,50" } });
    confirm();
    expect(screen.getByRole("alert")).toHaveTextContent(text.review.invalidAmount);
    fireEvent.change(screen.getByLabelText(text.review.amount), { target: { value: "1 100,5" } });
    confirm();
    expect(screen.getByRole("alert")).toHaveTextContent(text.review.commentMissing);
    fireEvent.change(screen.getByLabelText(text.review.comment), {
      target: { value: " Azadolma çıxılıb. " },
    });
    expect(screen.getByText("1 100,50 AZN", { exact: false })).toBeInTheDocument();
    confirm();
    await waitFor(() =>
      expect(sent(request)).toEqual([
        [
          `/api/claims/analyses/${ID}/decision`,
          {
            action: "edit",
            comment: "Azadolma çıxılıb.",
            outcome: "approve",
            amount: "1100.5",
            currency: "AZN",
          },
        ],
      ]),
    );
  });

  it("offers no approval without a recommendation and closes a case with a comment", async () => {
    const request = await review(
      { [decide]: { body: { ...CLAIM, status: "rejected" } } },
      {
        ...CLAIM,
        legal: null,
        recommendation: {
          ...CLAIM.recommendation!,
          outcome: null,
          reasons: ["legal_agent_failed"],
        },
      },
    );
    expect(screen.getByText(text.review.noOutcome)).toBeInTheDocument();
    expect(screen.getByText(text.details.missingPart)).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: text.action.approve })).not.toBeInTheDocument();
    choose(text.action.reject);
    fireEvent.change(screen.getByLabelText(text.review.comment), {
      target: { value: "Səhv müqavilə" },
    });
    confirm();
    await waitFor(() =>
      expect(sent(request)[0]?.[1]).toEqual({ action: "reject", comment: "Səhv müqavilə" }),
    );
  });

  it("shows the decision of someone who was faster", async () => {
    await review({
      [decide]: { status: 409, body: { detail: "not_awaiting_review" } },
      [path]: [{ body: CLAIM }, { body: DECIDED }],
    });
    choose(text.action.approve);
    confirm();
    expect(await screen.findByText(text.decision.request_information)).toBeInTheDocument();
    expect(screen.getByText(EXPERT.email, { selector: "dd" })).toBeInTheDocument();
  });

  it("does not let experts decide on their own claims", async () => {
    await review({}, { ...CLAIM, ...hidden, submitted_by: EXPERT.email });
    expect(screen.getByText(text.details.ownClaim)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: text.review.submit })).not.toBeInTheDocument();
  });
});

describe("amounts", () => {
  it("reads and writes them without guessing", () => {
    for (const [typed, value] of [
      ["1 200,50", "1200.50"],
      ["1200.5", "1200.5"],
      ["900", "900"],
      ["1.200", null],
      ["1,200.50", null],
      ["0", null],
      ["-5", null],
      ["", null],
    ] as const)
      expect(parseAmount(typed), typed).toBe(value);
    expect(formatAmount({ amount: "1234567.5", currency: "AZN" })).toBe("1 234 567,50 AZN");
    expect(formatAmount({ amount: null, currency: "AZN" })).toBe("");
  });
});
