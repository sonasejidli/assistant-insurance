import type { ReactNode } from "react";
import { ClaimsError, formatAmount, formatTime, type ClaimDetails } from "@/lib/claims-api";
import { claimsText as text } from "@/lib/claims-text";
import { ui } from "@/lib/ui-text";

function errorText(error: unknown): string {
  if (!(error instanceof ClaimsError)) return text.errors.failure;
  if (error.status === 401) return text.errors.session;
  if (error.status === 403) return text.errors.forbidden;
  if (error.status === 404)
    return error.code === "analysis_not_found" ? text.errors.notFound : text.errors.unavailable;
  if (error.status === 409) return text.errors.decided;
  if (error.status === 422) return text.errors.invalid;
  return text.errors.failure;
}

/** The sign-in link opens a new tab, so nothing typed on this page gets lost. */
export function Problem({ error, retry }: { error: unknown; retry?: () => void }) {
  const signedOut = error instanceof ClaimsError && error.status === 401;
  return (
    <div role="alert" className="claim-notice is-problem">
      <p>{errorText(error)}</p>
      {signedOut && (
        <a href="/signin" target="_blank" rel="noreferrer" className="text-link">
          {ui.account.login}
        </a>
      )}
      {retry && (
        <button type="button" className="text-link" onClick={retry}>
          {text.retry}
        </button>
      )}
    </div>
  );
}

/** Pairs without a value are left out. */
export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="claim-facts">
      {items
        .filter(([, value]) => value)
        .map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
    </dl>
  );
}

export function DecisionSummary({ claim }: { claim: ClaimDetails }) {
  if (!claim.decision) return null;
  return (
    <>
      <h2>{text.details.decision}</h2>
      <p className="claim-outcome">{text.decision[claim.decision.outcome]}</p>
      <Facts
        items={[
          [text.details.amount, formatAmount(claim.decision)],
          [text.details.decidedAt, formatTime(claim.decision.decided_at)],
        ]}
      />
    </>
  );
}
