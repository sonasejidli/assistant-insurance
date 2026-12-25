import { useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  ClaimsError,
  decideClaim,
  formatAmount,
  formatDay,
  parseAmount,
  type Action,
  type ClaimDetails,
  type Decision,
  type LegalSource,
  type Outcome,
  type Risk,
} from "@/lib/claims-api";
import { claimsText as text } from "@/lib/claims-text";
import { DecisionSummary, Facts, Problem } from "./claim-parts";

const copy = text.details;
const ACTIONS: Action[] = ["approve", "edit", "reject"];
const OUTCOMES: Outcome[] = ["approve", "deny", "request_information"];
const SEVERITIES: Risk["severity"][] = ["high", "medium", "low"];

/** Codes can repeat, for example when no document was sent and the text mentions one. */
const labels = (codes: string[]) => [...new Set(codes)].map((code) => text.code(code));

function Labels({ codes }: { codes: string[] }) {
  if (!codes.length) return null;
  return (
    <ul>
      {labels(codes).map((label) => (
        <li key={label}>{label}</li>
      ))}
    </ul>
  );
}

/** Without children the agent failed or did not run. */
function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="claim-card">
      <h2>{title}</h2>
      {children ?? <p>{copy.missingPart}</p>}
    </section>
  );
}

function Summary({ facts }: { facts: ClaimDetails["facts"] }) {
  return (
    <Section title={copy.summary}>
      {facts && (
        <>
          <p>{facts.summary}</p>
          <Facts
            items={[
              [text.code("event_type"), facts.event_type],
              [text.code("event_date"), facts.event_date && formatDay(facts.event_date)],
              [
                text.code("notification_date"),
                facts.notification_date && formatDay(facts.notification_date),
              ],
              [
                text.code("claimed_amount"),
                formatAmount({ amount: facts.claimed_amount, currency: facts.currency }),
              ],
              [copy.missing, facts.missing_documents.join(", ")],
              [copy.missingInformation, labels(facts.missing_information).join(", ")],
              [copy.unsupported, labels(facts.unsupported).join(", ")],
            ]}
          />
        </>
      )}
    </Section>
  );
}

function RiskItem({ risk }: { risk: Risk }) {
  const found = risk.origin === "model";
  return (
    <li>
      <p>
        <span className={`claim-severity is-${risk.severity}`}>{text.severity[risk.severity]}</span>{" "}
        <strong>{text.code(risk.kind)}</strong>
      </p>
      {risk.explanation && <p>{risk.explanation}</p>}
      {found && risk.evidence.map((quote) => <blockquote key={quote}>{quote}</blockquote>)}
      {!found && risk.evidence.length > 0 && (
        <p>{risk.evidence.map((item) => text.code(formatDay(item))).join(", ")}</p>
      )}
      <small>{found ? copy.foundByModel : copy.foundByRule}</small>
    </li>
  );
}

function Risks({ risks }: { risks: Risk[] | undefined }) {
  return (
    <Section title={copy.risks}>
      {risks && (
        <ul className="claim-risks">
          {risks.length === 0 && <li>{copy.noRisks}</li>}
          {SEVERITIES.flatMap((severity) => risks.filter((risk) => risk.severity === severity)).map(
            (risk, index) => (
              <RiskItem key={index} risk={risk} />
            ),
          )}
        </ul>
      )}
    </Section>
  );
}

function Coverage({ coverage }: { coverage: ClaimDetails["coverage"] }) {
  const terms = coverage?.terms;
  const read = coverage?.unverified;
  return (
    <Section title={copy.coverage}>
      {coverage && terms && (
        <>
          <p className="claim-outcome">{text.code(coverage.status)}</p>
          <Labels codes={coverage.reasons} />
          {coverage.clause && (
            <>
              <h3>{copy.clause}</h3>
              <blockquote>{coverage.clause}</blockquote>
            </>
          )}
          {coverage.exclusions.length > 0 && <h3>{copy.exclusions}</h3>}
          {coverage.exclusions.map((item) => (
            <div key={item.quote}>
              <blockquote>{item.quote}</blockquote>
              <p>{item.explanation}</p>
            </div>
          ))}
          <Facts
            items={[
              [copy.contract, text.code(coverage.contract)],
              [
                text.code("insurance_type"),
                coverage.insurance_type && text.code(coverage.insurance_type),
              ],
              [
                copy.period,
                (terms.start || terms.end) &&
                  `${formatDay(terms.start ?? "?")} – ${formatDay(terms.end ?? "?")}`,
              ],
              [text.code("limit"), formatAmount({ ...terms, amount: terms.limit })],
              [
                text.code("property_limit"),
                formatAmount({ ...terms, amount: terms.property_limit ?? null }),
              ],
              [text.code("deductible"), formatAmount({ ...terms, amount: terms.deductible })],
              [copy.unsupported, labels(coverage.unsupported).join(", ")],
            ]}
          />
          {read && (read.start || read.end || read.limit || read.deductible) && (
            <>
              <h3>{copy.unverified}</h3>
              <Facts
                items={[
                  [
                    copy.period,
                    (read.start || read.end) &&
                      `${formatDay(read.start ?? "?")} – ${formatDay(read.end ?? "?")}`,
                  ],
                  [text.code("limit"), formatAmount({ ...read, amount: read.limit })],
                  [text.code("deductible"), formatAmount({ ...read, amount: read.deductible })],
                ]}
              />
            </>
          )}
        </>
      )}
    </Section>
  );
}

function Source({ source }: { source: LegalSource }) {
  const place = source.clause ?? source.article;
  return (
    <li>
      <strong>
        {source.law_name ?? source.document}
        {source.law_number && ` (${source.law_number})`}
      </strong>
      {place && `, ${copy.article(place)}`}
      {source.page !== null && `, ${copy.page(source.page)}`}
      <small>
        {source.in_force === null
          ? copy.forceUnknown
          : source.in_force
            ? copy.inForce
            : copy.notInForce}
      </small>
    </li>
  );
}

function Law({ legal }: { legal: ClaimDetails["legal"] }) {
  const excluded = legal?.excluded_sources ?? [];
  return (
    <Section title={copy.law}>
      {legal && (
        <>
          {legal.findings.length === 0 && <p>{copy.noLaw}</p>}
          {legal.findings.map((finding, index) => (
            <article key={index} className="claim-finding">
              <p>{finding.statement}</p>
              <blockquote>{finding.quote}</blockquote>
              <ul>
                {finding.sources.map((source, position) => (
                  <Source key={position} source={source} />
                ))}
              </ul>
            </article>
          ))}
          <Labels codes={legal.warnings.filter((code) => code !== "no_legal_sources")} />
          {excluded.length > 0 && (
            <details className="claim-text">
              <summary>{copy.excluded}</summary>
              <ul>
                {excluded.map((name) => (
                  <li key={name}>{name}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </Section>
  );
}

function DecisionForm({
  claim,
  onChange,
  reload,
}: {
  claim: ClaimDetails;
  onChange: (claim: ClaimDetails) => void;
  reload: () => void;
}) {
  const words = text.review;
  const recommended = claim.recommendation;
  // Nothing is chosen in advance, so accepting the recommendation is always a deliberate step.
  const [action, setAction] = useState<Action | null>(null);
  const [outcome, setOutcome] = useState<Outcome | "">("");
  const [amountText, setAmountText] = useState("");
  const [currencyText, setCurrencyText] = useState(claim.facts?.currency ?? "AZN");
  const [comment, setComment] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);

  const paid = action === "edit" && outcome === "approve";
  const amount = parseAmount(amountText);
  const currency = currencyText.trim().toUpperCase();

  function result(): string | null {
    if (action === "reject") return words.closed;
    if (action === "approve" && recommended?.outcome)
      return [text.outcome[recommended.outcome], formatAmount(recommended)]
        .filter(Boolean)
        .join(": ");
    if (action !== "edit" || !outcome) return null;
    return [text.outcome[outcome], paid && formatAmount({ amount, currency })]
      .filter(Boolean)
      .join(": ");
  }

  function problem(): string | null {
    if (!action) return words.chooseAction;
    if (action === "edit" && !outcome) return words.chooseOutcome;
    if (paid && !amount) return words.invalidAmount;
    if (paid && !/^[A-Z]{3}$/.test(currency)) return words.invalidCurrency;
    return action !== "approve" && !comment.trim() ? words.commentMissing : null;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (inFlight.current) return;
    const found = problem();
    setInvalid(found);
    setError(null);
    if (found || !action) return;
    const decision: Decision = {
      action,
      comment: comment.trim(),
      ...(action === "edit" && outcome ? { outcome } : {}),
      ...(paid && amount ? { amount, currency } : {}),
    };
    inFlight.current = true;
    setBusy(true);
    try {
      onChange(await decideClaim(claim.id, decision));
      reload();
    } catch (reason) {
      setError(reason);
      inFlight.current = false;
      setBusy(false);
      // Someone else was faster, so show their decision.
      if (reason instanceof ClaimsError && reason.status === 409) reload();
    }
  }

  const summary = result();
  return (
    <form className="claim-form" onSubmit={submit} noValidate>
      <fieldset className="claim-actions">
        <legend>{words.form}</legend>
        {ACTIONS.filter((item) => item !== "approve" || recommended?.outcome).map((item) => (
          <label key={item}>
            <input
              type="radio"
              name="action"
              value={item}
              checked={action === item}
              onChange={() => setAction(item)}
            />
            {text.action[item]}
          </label>
        ))}
      </fieldset>
      {action === "edit" && (
        <div className="claim-field">
          <label htmlFor="review-outcome">{words.outcome}</label>
          <select
            id="review-outcome"
            value={outcome}
            onChange={(event) => setOutcome(event.target.value as Outcome | "")}
          >
            <option value="">{words.choose}</option>
            {OUTCOMES.map((item) => (
              <option key={item} value={item}>
                {text.outcome[item]}
              </option>
            ))}
          </select>
        </div>
      )}
      {paid && (
        <div className="claim-payment">
          <div className="claim-field">
            <label htmlFor="review-amount">{words.amount}</label>
            <input
              id="review-amount"
              inputMode="decimal"
              value={amountText}
              onChange={(event) => setAmountText(event.target.value)}
            />
          </div>
          <div className="claim-field">
            <label htmlFor="review-currency">{words.currency}</label>
            <input
              id="review-currency"
              maxLength={3}
              value={currencyText}
              onChange={(event) => setCurrencyText(event.target.value)}
            />
          </div>
        </div>
      )}
      <div className="claim-field">
        <label htmlFor="review-comment">{words.comment}</label>
        <p id="review-comment-hint" className="claim-hint">
          {words.commentHint}
        </p>
        <textarea
          id="review-comment"
          rows={3}
          maxLength={2000}
          aria-describedby="review-comment-hint"
          value={comment}
          onChange={(event) => setComment(event.target.value)}
        />
      </div>
      {summary && (
        <p className="claim-result" role="status">
          {words.result}: <strong>{summary}</strong>
        </p>
      )}
      <p className="claim-hint">{words.final}</p>
      {invalid && (
        <p role="alert" className="field-error">
          {invalid}
        </p>
      )}
      {error !== null && <Problem error={error} />}
      <button type="submit" className="product-button primary" disabled={busy}>
        {busy ? words.sending : words.submit}
      </button>
    </form>
  );
}

function Recommended({ recommendation }: { recommendation: ClaimDetails["recommendation"] }) {
  if (!recommendation) return null;
  return (
    <>
      <h2>{text.review.title}</h2>
      <p className="claim-outcome">
        {recommendation.outcome ? text.outcome[recommendation.outcome] : text.review.noOutcome}
      </p>
      {recommendation.amount && <p>{formatAmount(recommendation)}</p>}
      <Labels codes={recommendation.reasons} />
    </>
  );
}

/** What an expert sees: every finding with its evidence, the recommendation and the decision. */
export function ClaimReview({
  claim,
  onChange,
  reload,
}: {
  claim: ClaimDetails;
  onChange: (claim: ClaimDetails) => void;
  reload: () => void;
}) {
  if (claim.status === "running") return <p className="claim-card">{copy.running}</p>;
  if (claim.status === "failed") return <p className="claim-card">{copy.failedForExpert}</p>;
  return (
    <div className="claim-review">
      <div>
        <Summary facts={claim.facts} />
        <Risks risks={claim.risks?.risks} />
        <Coverage coverage={claim.coverage} />
        <Law legal={claim.legal} />
      </div>
      <aside className="claim-card claim-decision">
        {claim.status === "rejected" && <p className="claim-outcome">{copy.rejected}</p>}
        <DecisionSummary claim={claim} />
        {claim.review && (
          <Facts
            items={[
              [text.review.reviewer, claim.review.reviewer],
              [text.review.action, text.action[claim.review.action]],
              [text.review.comment, claim.review.comment],
            ]}
          />
        )}
        <Recommended recommendation={claim.recommendation} />
        {claim.status === "awaiting_review" && (
          <>
            <p className="claim-hint">{text.review.note}</p>
            <DecisionForm claim={claim} onChange={onChange} reload={reload} />
          </>
        )}
      </aside>
    </div>
  );
}
