import { useRef, useState, type FormEvent, type ReactNode } from "react";
import { Plus, Trash2 } from "lucide-react";
import { submitClaim } from "@/lib/claims-api";
import { claimsText } from "@/lib/claims-text";
import { Problem } from "./claim-parts";
import type { Navigate } from "./page-link";

// The limits of the backend. Checking them here keeps a long text from being refused without an explanation.
const MAX_TEXT = 100_000;
const MAX_TOTAL = 150_000;
const MAX_DOCUMENTS = 20;

const copy = claimsText.form;

function Field({
  id,
  label,
  hint,
  children,
}: {
  id: string;
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div className="claim-field">
      <label htmlFor={id}>{label}</label>
      {hint && (
        <p id={`${id}-hint`} className="claim-hint">
          {hint}
        </p>
      )}
      {children}
    </div>
  );
}

export function ClaimForm({ navigate }: { navigate: Navigate }) {
  const [description, setDescription] = useState("");
  const [policy, setPolicy] = useState("");
  const [documents, setDocuments] = useState<{ key: number; name: string; text: string }[]>([]);
  const nextKey = useRef(0);
  const [invalid, setInvalid] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);

  function change(key: number, fields: { name?: string; text?: string }) {
    setDocuments((all) => all.map((item) => (item.key === key ? { ...item, ...fields } : item)));
  }

  function problem(): string | null {
    if (!description.trim()) return copy.descriptionMissing;
    if (documents.some((item) => !item.name.trim() || !item.text.trim()))
      return copy.documentIncomplete;
    const texts = [description, policy, ...documents.map((item) => item.text)];
    const total = texts.reduce((sum, item) => sum + item.length, 0);
    return total > MAX_TOTAL || texts.some((item) => item.length > MAX_TEXT) ? copy.tooLong : null;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (inFlight.current) return;
    const found = problem();
    setInvalid(found);
    setError(null);
    if (found) return;
    inFlight.current = true;
    setBusy(true);
    try {
      const claim = await submitClaim({
        description,
        documents: documents.map((item) => ({ name: item.name, text: item.text })),
        ...(policy.trim() ? { policy_text: policy } : {}),
        language: "az",
      });
      navigate(`/claims/${claim.id}`, true);
    } catch (reason) {
      setError(reason);
      inFlight.current = false;
      setBusy(false);
    }
  }

  return (
    <form className="claim-form" onSubmit={submit} noValidate>
      <h1>{copy.title}</h1>
      <p>{copy.intro}</p>
      <p className="claim-notice">{copy.privacy}</p>
      <Field id="claim-description" label={copy.description} hint={copy.descriptionHint}>
        <textarea
          id="claim-description"
          rows={6}
          required
          aria-describedby="claim-description-hint"
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </Field>
      <Field id="claim-policy" label={copy.policy} hint={copy.policyHint}>
        <textarea
          id="claim-policy"
          rows={8}
          aria-describedby="claim-policy-hint"
          value={policy}
          onChange={(event) => setPolicy(event.target.value)}
        />
      </Field>
      <fieldset className="claim-documents">
        <legend>{copy.documents}</legend>
        <p className="claim-hint">{copy.documentsHint}</p>
        {documents.map((item, index) => (
          <div className="claim-document" key={item.key}>
            <Field id={`document-name-${item.key}`} label={copy.documentName(index + 1)}>
              <input
                id={`document-name-${item.key}`}
                maxLength={200}
                value={item.name}
                onChange={(event) => change(item.key, { name: event.target.value })}
              />
            </Field>
            <Field id={`document-text-${item.key}`} label={copy.documentText(index + 1)}>
              <textarea
                id={`document-text-${item.key}`}
                rows={5}
                value={item.text}
                onChange={(event) => change(item.key, { text: event.target.value })}
              />
            </Field>
            <button
              type="button"
              className="text-link"
              onClick={() => setDocuments((all) => all.filter((other) => other.key !== item.key))}
            >
              <Trash2 size={16} aria-hidden="true" /> {copy.remove(index + 1)}
            </button>
          </div>
        ))}
        {documents.length < MAX_DOCUMENTS && (
          <button
            type="button"
            className="product-button secondary"
            onClick={() =>
              setDocuments((all) => [...all, { key: nextKey.current++, name: "", text: "" }])
            }
          >
            <Plus size={18} aria-hidden="true" /> {copy.add}
          </button>
        )}
      </fieldset>
      {invalid && (
        <p role="alert" className="field-error">
          {invalid}
        </p>
      )}
      {error !== null && <Problem error={error} />}
      <button type="submit" className="product-button primary" disabled={busy}>
        {busy ? copy.sending : copy.submit}
      </button>
    </form>
  );
}
