import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ClaimsError,
  formatTime,
  getClaim,
  getSession,
  listClaims,
  type ClaimDetails,
  type ClaimSummary,
  type Session,
} from "@/lib/claims-api";
import { claimsText as text } from "@/lib/claims-text";
import { ClaimForm } from "./claim-form";
import { DecisionSummary, Problem } from "./claim-parts";
import { ClaimReview } from "./claim-review";
import { Brand, PageLink, type Navigate } from "./page-link";

const REFRESH_MS = 5000;
const LIST_LIMIT = 100;

const working = (claim: ClaimSummary) =>
  claim.status === "running" || claim.status === "finalizing";

/** Load something when the component appears, and again while it is still changing. */
function useFresh<T>(load: () => Promise<T>, changing: (value: T) => boolean) {
  const [value, setValue] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [round, setRound] = useState(0);
  const source = useRef({ load, changing });
  useEffect(() => {
    let current = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    source.current
      .load()
      .then((loaded) => {
        if (!current) return;
        setValue(loaded);
        setError(null);
        if (source.current.changing(loaded))
          timer = setTimeout(() => setRound((count) => count + 1), REFRESH_MS);
      })
      .catch((problem) => current && setError(problem));
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [round]);
  return { value, setValue, error, reload: () => setRound((count) => count + 1) };
}

function StatusBadge({ status }: { status: ClaimSummary["status"] }) {
  return <span className={`claim-status is-${status}`}>{text.status[status]}</span>;
}

function ClaimList({ session, navigate }: { session: Session; navigate: Navigate }) {
  const [open, setOpen] = useState(session.reviewer);
  return (
    <>
      <div className="claim-heading">
        <h1>{session.reviewer ? text.list.reviewTitle : text.list.title}</h1>
        {session.reviewer && (
          <div className="claim-filter" role="group" aria-label={text.list.filter}>
            <button type="button" aria-pressed={open} onClick={() => setOpen(true)}>
              {text.list.open}
            </button>
            <button type="button" aria-pressed={!open} onClick={() => setOpen(false)}>
              {text.list.all}
            </button>
          </div>
        )}
      </div>
      <ClaimRows key={String(open)} open={open} session={session} navigate={navigate} />
    </>
  );
}

function ClaimRows({
  open,
  session,
  navigate,
}: {
  open: boolean;
  session: Session;
  navigate: Navigate;
}) {
  const { value, error, reload } = useFresh(
    () => listClaims(LIST_LIMIT, open ? "awaiting_review" : undefined),
    (claims) => claims.some(working),
  );
  if (error) return <Problem error={error} retry={reload} />;
  if (!value) return <p role="status">{text.loading}</p>;
  if (!value.length)
    return (
      <p className="claim-card">
        {open ? text.list.noneOpen : session.reviewer ? text.list.noneAtAll : text.list.empty}
      </p>
    );
  return (
    <>
      <ul className="claim-list">
        {value.map((claim) => (
          <li key={claim.id}>
            <PageLink to={`/claims/${claim.id}`} navigate={navigate}>
              <span>
                <strong>
                  {text.list.submitted}: {formatTime(claim.created_at)}
                </strong>
                {session.reviewer && (
                  <small>
                    {claim.submitted_by === session.email
                      ? text.list.own
                      : `${text.list.by}: ${claim.submitted_by}`}
                  </small>
                )}
              </span>
              <StatusBadge status={claim.status} />
            </PageLink>
          </li>
        ))}
      </ul>
      {value.length >= LIST_LIMIT && <p className="claim-hint">{text.list.truncated}</p>}
    </>
  );
}

/** What the person who submitted the claim sees: the status, the decision and what is still needed. */
function OwnClaim({ claim }: { claim: ClaimDetails }) {
  const copy = text.details;
  const needed = [
    ...(claim.facts?.missing_documents ?? []),
    ...(claim.facts?.missing_information ?? []).map((field) => text.code(field)),
  ];
  return (
    <div className="claim-card">
      {claim.status === "running" && <p>{copy.running}</p>}
      {(claim.status === "awaiting_review" || claim.status === "finalizing") && (
        <p>{copy.waiting}</p>
      )}
      {claim.status === "failed" && <p>{copy.failed}</p>}
      {claim.status === "rejected" && <p>{copy.rejected}</p>}
      <DecisionSummary claim={claim} />
      {claim.decision?.outcome === "request_information" && needed.length > 0 && (
        <>
          <h3>{copy.needed}</h3>
          <ul>
            {[...new Set(needed)].map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function SubmittedTexts({ claim }: { claim: ClaimDetails }) {
  const copy = text.details;
  const { description, policy_text, documents } = claim.submission;
  const texts = [
    { name: copy.description, text: description },
    ...(policy_text ? [{ name: copy.policy, text: policy_text }] : []),
    ...documents,
    ...(claim.facts?.retrieved_documents ?? []).map((item) => ({
      name: `${item.name} (${copy.retrieved})`,
      text: item.text,
    })),
  ];
  return (
    <section className="claim-card">
      <h2>{copy.texts}</h2>
      {texts.map((item, index) => (
        <details key={index} className="claim-text">
          <summary>{item.name}</summary>
          <p>{item.text}</p>
        </details>
      ))}
    </section>
  );
}

function ClaimPage({
  id,
  session,
  navigate,
}: {
  id: string;
  session: Session;
  navigate: Navigate;
}) {
  const { value: claim, setValue, error, reload } = useFresh(() => getClaim(id), working);
  if (!claim) {
    return error ? <Problem error={error} retry={reload} /> : <p role="status">{text.loading}</p>;
  }
  const own = claim.submitted_by === session.email;
  return (
    <>
      <PageLink to="/claims" navigate={navigate} className="text-link">
        ← {text.back}
      </PageLink>
      <div className="claim-heading">
        <div>
          <h1>{text.details.title}</h1>
          <p className="claim-hint">
            {text.list.submitted}: {formatTime(claim.created_at)}
            {!own && ` · ${text.list.by}: ${claim.submitted_by}`}
          </p>
        </div>
        <div role="status">
          <StatusBadge status={claim.status} />
        </div>
      </div>
      {error !== null && <Problem error={error} retry={reload} />}
      {own && session.reviewer && claim.status === "awaiting_review" && (
        <p className="claim-notice">{text.details.ownClaim}</p>
      )}
      {own ? (
        <OwnClaim claim={claim} />
      ) : (
        <ClaimReview claim={claim} onChange={setValue} reload={reload} />
      )}
      <SubmittedTexts claim={claim} />
    </>
  );
}

export function Claims({ path, navigate }: { path: string; navigate: Navigate }) {
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [round, setRound] = useState(0);
  const start = useRef({ path, navigate });
  useEffect(() => {
    let current = true;
    getSession()
      .then((found) => current && setSession(found))
      .catch((problem) => {
        if (!current) return;
        if (problem instanceof ClaimsError && problem.status === 401)
          start.current.navigate(`/signin?next=${start.current.path}`, true);
        else setError(problem);
      });
    return () => {
      current = false;
    };
  }, [round]);

  function retry() {
    setError(null);
    setRound(round + 1);
  }

  const id = /^\/claims\/([0-9a-f]{32})$/.exec(path)?.[1];
  let page: ReactNode;
  if (!session) {
    page = error ? <Problem error={error} retry={retry} /> : <p role="status">{text.loading}</p>;
  } else if (path === "/claims/new") {
    page = <ClaimForm navigate={navigate} />;
  } else if (id) {
    page = <ClaimPage key={id} id={id} session={session} navigate={navigate} />;
  } else if (path === "/claims") {
    page = <ClaimList session={session} navigate={navigate} />;
  } else {
    page = <p role="alert">{text.errors.notFound}</p>;
  }

  return (
    <div className="platform">
      <header className="site-header claims-header">
        <Brand navigate={navigate} />
        <nav>
          {[
            { to: "/claims", label: text.nav },
            { to: "/claims/new", label: text.form.title },
            { to: "/workspace", label: text.chat },
          ].map(({ to, label }) => (
            <PageLink
              key={to}
              to={to}
              navigate={navigate}
              className="text-link"
              current={path === to}
            >
              {label}
            </PageLink>
          ))}
        </nav>
        {session && <span className="claim-hint">{session.email}</span>}
      </header>
      <main className="claims-main">{page}</main>
    </div>
  );
}
